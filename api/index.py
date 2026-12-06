import logging
import sys
from contextlib import asynccontextmanager
import math
from datetime import timedelta, timezone
from pathlib import Path
from typing import List, Optional
from urllib.parse import parse_qs, urlencode

from fastapi import Body, Depends, FastAPI, HTTPException, Query, Request, Response, status
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse
from sqlalchemy import case, desc, func, inspect, or_, text
from sqlalchemy.orm.attributes import flag_modified
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

# Ensure the api/ directory is on sys.path for Vercel serverless execution
CURRENT_DIR = Path(__file__).resolve().parent
BASE_DIR = CURRENT_DIR.parent
if str(CURRENT_DIR) not in sys.path:
    sys.path.insert(0, str(CURRENT_DIR))

try:
    from . import auth, models, schemas
    from .database import SessionLocal, engine, get_db, is_serverless
except ImportError:
    import auth
    import models
    import schemas
    from database import SessionLocal, engine, get_db, is_serverless

logger = logging.getLogger("uvicorn.error")


# ==================== STARTUP / SCHEMA ====================

def migrate_legacy_schema(bind) -> None:
    """One-time upgrade from the pre-accounts schema.

    The old `folders` table has no `user_id` column. Its rows were never owned by anyone, so they
    can't be assigned to an account. We drop the two old tables so create_all() can rebuild them
    with ownership. This only triggers when `folders` exists WITHOUT `user_id`, so it never runs
    again once the new schema is in place.
    """
    insp = inspect(bind)
    if not insp.has_table("folders"):
        return
    if "user_id" in {c["name"] for c in insp.get_columns("folders")}:
        return
    logger.warning("Legacy (pre-accounts) schema detected: dropping old notes/folders tables.")
    models.Note.__table__.drop(bind, checkfirst=True)
    models.Folder.__table__.drop(bind, checkfirst=True)


def _run_ddl(bind, statement: str) -> None:
    """Run one schema change. If another server instance already made it a moment ago, that is fine."""
    try:
        with bind.begin() as conn:
            conn.execute(text(statement))
    except Exception:
        logger.exception("Schema change skipped (probably already applied): %s", statement)


def upgrade_columns(bind) -> None:
    """Additive upgrades for databases created by an earlier version. Never deletes or rewrites data."""
    insp = inspect(bind)
    if insp.has_table("users") and "session_epoch" not in {c["name"] for c in insp.get_columns("users")}:
        _run_ddl(bind, "ALTER TABLE users ADD COLUMN session_epoch INTEGER NOT NULL DEFAULT 0")
    if insp.has_table("folders") and "position" not in {c["name"] for c in insp.get_columns("folders")}:
        _run_ddl(bind, "ALTER TABLE folders ADD COLUMN position INTEGER NOT NULL DEFAULT 0")
    if not insp.has_table("notes"):
        return
    columns = {c["name"]: c for c in insp.get_columns("notes")}
    if "wallpaper" not in columns:
        _run_ddl(bind, "ALTER TABLE notes ADD COLUMN wallpaper VARCHAR(64)")
    if "layout" not in columns:
        _run_ddl(bind, "ALTER TABLE notes ADD COLUMN layout VARCHAR(200)")
    if "last_opened_at" not in columns:
        _run_ddl(bind, "ALTER TABLE notes ADD COLUMN last_opened_at " + ("TIMESTAMP WITH TIME ZONE" if bind.dialect.name == "postgresql" else "DATETIME"))
    if "deleted_at" not in columns:
        _run_ddl(bind, "ALTER TABLE notes ADD COLUMN deleted_at " + ("TIMESTAMP WITH TIME ZONE" if bind.dialect.name == "postgresql" else "DATETIME"))
    # Titles are now stored encrypted, which makes them longer than the old 200-character limit (Postgres enforces it).
    title_length = getattr(columns["title"]["type"], "length", None)
    if bind.dialect.name == "postgresql" and title_length is not None:
        _run_ddl(bind, "ALTER TABLE notes ALTER COLUMN title TYPE TEXT")


def init_schema(bind) -> None:
    migrate_legacy_schema(bind)
    models.Base.metadata.create_all(bind=bind)
    upgrade_columns(bind)


def init_db_safe():
    """Create tables without crashing serverless cold start."""
    try:
        init_schema(engine)
    except Exception:
        logger.exception("Database init failed")


init_db_safe()


def seed_default_folders(db: Session, user_id: int):
    """Give a brand-new account its built-in folders."""
    defaults = [
        {"name": "Quick Notes", "folder_type": "quick", "wallpaper": "warm-grid"},
        {"name": "General Notes", "folder_type": "regular", "wallpaper": "default-paper"},
        {"name": "Daily Todos", "folder_type": "todo", "wallpaper": "minimal-dots"},
    ]
    existing = {name for (name,) in db.query(models.Folder.name).filter(models.Folder.user_id == user_id)}
    for folder_data in defaults:
        if folder_data["name"] not in existing:
            db.add(models.Folder(user_id=user_id, **folder_data))
    db.commit()


@asynccontextmanager
async def lifespan(app: FastAPI):
    init_db_safe()
    yield


app = FastAPI(
    title="Secure & Aesthetic Notes MVP API",
    version="1.1.0",
    lifespan=lifespan,
)

# No CORS middleware on purpose: the frontend is served from the same origin as the API, so it isn't
# needed, and "allow all origins" combined with login cookies would be unsafe.


@app.middleware("http")
async def restore_vercel_original_path(request: Request, call_next):
    """Restore the original browser URL path when Vercel rewrites to /api/index."""
    if request.scope.get("path") in ("/api/index", "/api/index.py"):
        raw_qs = request.scope.get("query_string", b"").decode("utf-8")
        params = parse_qs(raw_qs, keep_blank_values=True)
        if "__path" in params:
            real_path = params.pop("__path")[0]
            if not real_path.startswith("/"):
                real_path = "/" + real_path
            request.scope["path"] = real_path
            request.scope["raw_path"] = real_path.encode("utf-8")
            request.scope["query_string"] = urlencode(params, doseq=True).encode("utf-8")
    return await call_next(request)


def _page(name: str):
    page = BASE_DIR / "static" / name
    if page.exists():
        return FileResponse(page)
    return HTMLResponse("<h1>Page not found</h1>", status_code=404)


@app.get("/", include_in_schema=False)
@app.get("/api/index", include_in_schema=False)
@app.get("/api/index.py", include_in_schema=False)
def serve_frontend():
    return _page("index.html")


@app.get("/admin", include_in_schema=False)
def serve_admin():
    return _page("admin.html")


# The home-screen app: its manifest and icons. Only these exact names are served.
ICON_FILES = {
    "apple-touch-icon.png": "apple-touch-icon.png",
    "favicon-32.png": "favicon-32.png",
    "icon-192.png": "icon-192.png",
    "icon-512.png": "icon-512.png",
    "icon-maskable-512.png": "icon-maskable-512.png",
}
WEB_MANIFEST = {
    "id": "/",
    "name": "Notes",
    "short_name": "Notes",
    "description": "A personal, encrypted note-taking app.",
    "start_url": "/",
    "scope": "/",
    "display": "standalone",
    "orientation": "any",
    "background_color": "#1c1917",
    "theme_color": "#1c1917",
    "icons": [
        {"src": "/icons/icon-192.png", "sizes": "192x192", "type": "image/png", "purpose": "any"},
        {"src": "/icons/icon-512.png", "sizes": "512x512", "type": "image/png", "purpose": "any"},
        {"src": "/icons/icon-maskable-512.png", "sizes": "512x512", "type": "image/png", "purpose": "maskable"},
    ],
}


@app.get("/manifest.webmanifest", include_in_schema=False)
def serve_manifest():
    return JSONResponse(WEB_MANIFEST, media_type="application/manifest+json", headers={"Cache-Control": "public, max-age=3600"})


@app.get("/icons/{name}", include_in_schema=False)
def serve_icon(name: str):
    file = ICON_FILES.get(name)
    path = BASE_DIR / "static" / "icons" / file if file else None
    if not path or not path.exists():
        return HTMLResponse("Not found", status_code=404)
    return FileResponse(path, media_type="image/png", headers={"Cache-Control": "public, max-age=86400"})


@app.get("/favicon.ico", include_in_schema=False)
def serve_favicon():
    return serve_icon("favicon-32.png")


@app.get("/api/health")
def health_check():
    return {"status": "ok"}


# ==================== AUTH ENDPOINTS ====================

def _aware(dt):
    """SQLite returns naive datetimes; treat them as UTC so comparisons work everywhere."""
    if dt is None:
        return None
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


# ---------- Slowing down password guessing ----------
# Failed log-ins are counted three ways: per person-and-account (strict), per network address, and per account
# across all addresses (loose, so one attacker can't lock the real owner out, but a spread-out guessing run still stops).
LOGIN_WINDOW = timedelta(minutes=15)   # failures older than this are forgotten
LOGIN_LOCK = timedelta(minutes=15)     # how long someone is shut out after too many
LOGIN_LIMITS = {"pair": 10, "ip": 40, "user": 30}   # the browser tries two logins per attempt for old accounts, so 10 = about 5 tries


def client_ip(request: Request) -> str:
    if is_serverless:   # behind Vercel's proxy the real address is the first entry of this header
        forwarded = request.headers.get("x-forwarded-for")
        if forwarded:
            return forwarded.split(",")[0].strip()[:64]
    return request.client.host if request.client else "unknown"


def throttle_keys(request: Request, username: str) -> list:
    ip, name = client_ip(request), username.strip().lower()[:40]
    return [(f"pair:{ip}:{name}", LOGIN_LIMITS["pair"]), (f"ip:{ip}", LOGIN_LIMITS["ip"]), (f"user:{name}", LOGIN_LIMITS["user"])]


def throttle_check(db: Session, keys: list) -> None:
    """Refuse (before doing any expensive password work) if any counter for this attempt is locked."""
    now, wait = models.utc_now(), 0.0
    for key, _ in keys:
        row = db.get(models.LoginThrottle, key)
        locked = _aware(row.locked_until) if row else None
        if locked and locked > now:
            wait = max(wait, (locked - now).total_seconds())
    if wait:
        minutes = max(1, math.ceil(wait / 60))
        raise HTTPException(
            status_code=429,
            detail=f"Too many failed attempts. Please try again in {minutes} minute{'s' if minutes != 1 else ''}.",
            headers={"Retry-After": str(math.ceil(wait))},
        )


def throttle_fail(db: Session, keys: list) -> None:
    now = models.utc_now()
    try:
        db.query(models.LoginThrottle).filter(models.LoginThrottle.window_start < now - timedelta(days=1)).delete(synchronize_session=False)
        for key, limit in keys:
            row = db.get(models.LoginThrottle, key)
            if row is None:
                row = models.LoginThrottle(key=key, fails=0, window_start=now)
                db.add(row)
            else:
                locked = _aware(row.locked_until)
                if (locked and locked <= now) or _aware(row.window_start) + LOGIN_WINDOW < now:
                    row.fails, row.window_start, row.locked_until = 0, now, None   # a fresh start
            row.fails += 1
            if row.fails >= limit:
                row.locked_until = now + LOGIN_LOCK
        db.commit()
    except IntegrityError:   # two failures for a new key at the same instant: one count is lost, harmless
        db.rollback()


def throttle_clear(db: Session, key: str) -> None:
    row = db.get(models.LoginThrottle, key)
    if row:
        db.delete(row)
        db.commit()


@app.post("/api/auth/register", response_model=schemas.UserResponse, status_code=status.HTTP_201_CREATED)
def register(body: schemas.RegisterRequest, response: Response, db: Session = Depends(get_db)):
    username = body.username.lower()
    if db.query(models.User).filter(models.User.username == username).first():
        raise HTTPException(status_code=409, detail="That username is already taken.")

    user = models.User(
        username=username,
        password_hash=auth.hash_password(body.password),
        last_seen_at=models.utc_now(),
    )
    db.add(user)
    try:
        db.commit()
    except IntegrityError:  # two people grabbed the same name at the same moment
        db.rollback()
        raise HTTPException(status_code=409, detail="That username is already taken.")
    db.refresh(user)

    seed_default_folders(db, user.id)
    auth.set_session_cookie(response, user.id, user.session_epoch)
    return user


@app.post("/api/auth/login", response_model=schemas.UserResponse)
def login(body: schemas.LoginRequest, request: Request, response: Response, db: Session = Depends(get_db)):
    keys = throttle_keys(request, body.username)
    throttle_check(db, keys)
    user = db.query(models.User).filter(models.User.username == body.username.strip().lower()).first()
    # Always run one password check so a wrong username and a wrong password take the same time.
    password_ok = auth.verify_password(body.password, user.password_hash if user else auth.dummy_hash())
    if not user or not password_ok:
        throttle_fail(db, keys)
        raise HTTPException(status_code=401, detail="Incorrect username or password.")

    throttle_clear(db, keys[0][0])
    user.last_seen_at = models.utc_now()
    db.commit()
    db.refresh(user)
    auth.set_session_cookie(response, user.id, user.session_epoch)
    return user


@app.post("/api/auth/logout", status_code=status.HTTP_204_NO_CONTENT)
def logout(response: Response):
    auth.clear_session_cookie(response)
    return None


@app.post("/api/auth/upgrade", status_code=status.HTTP_204_NO_CONTENT)
def upgrade_login(
    body: schemas.UpgradeRequest,
    request: Request,
    user_id: int = Depends(auth.get_current_user_id),
    db: Session = Depends(get_db),
):
    """Accounts made before notes were encrypted automatically log in with the plain password.
    The browser now logs in with a secret derived from the password (so the server never sees the
    password that protects the notes). This swaps an old account over, once, after proving the old password."""
    user = db.query(models.User).filter(models.User.id == user_id).first()
    keys = throttle_keys(request, user.username if user else "")
    throttle_check(db, keys)
    if not user or not auth.verify_password(body.old_password, user.password_hash):
        throttle_fail(db, keys)
        raise HTTPException(status_code=401, detail="Incorrect password.")
    user.password_hash = auth.hash_password(body.new_password)
    db.commit()
    return None


@app.post("/api/auth/change-password", status_code=status.HTTP_204_NO_CONTENT)
def change_password(
    body: schemas.ChangePasswordRequest,
    request: Request,
    response: Response,
    user_id: int = Depends(auth.get_current_user_id),
    db: Session = Depends(get_db),
):
    """Changes the password. Because the notes are encrypted with a key made from the password, the browser sends
    every note again, re-encrypted with the key from the new password. Everything is applied in one transaction:
    either the new password and all re-encrypted notes are saved together, or nothing changes. Any other device
    that is logged in is signed out, because it still holds the old key."""
    user = db.query(models.User).filter(models.User.id == user_id).first()
    if not user:
        raise HTTPException(status_code=401, detail="Account not found.")
    keys = throttle_keys(request, user.username)
    throttle_check(db, keys)
    if not auth.verify_password(body.current_password, user.password_hash):
        throttle_fail(db, keys)
        raise HTTPException(status_code=401, detail="Current password is incorrect.")
    throttle_clear(db, keys[0][0])
    if body.new_password == body.current_password:
        raise HTTPException(status_code=400, detail="Choose a password that is different from the current one.")

    stale = HTTPException(status_code=409, detail="Your notes changed while the password was being updated. Nothing was changed. Please try again.")
    existing = {n.id: n for n in db.query(models.Note).filter(models.Note.user_id == user_id).all()}   # trashed notes too
    sent = {}
    for item in body.notes:
        if item.id in sent:
            raise HTTPException(status_code=422, detail="Each note can only be sent once.")
        sent[item.id] = item
    if set(sent) != set(existing):
        raise stale
    for note_id, item in sent.items():
        if _aware(existing[note_id].updated_at) != _aware(item.base_updated_at):
            raise stale

    for note_id, item in sent.items():
        n = existing[note_id]
        if item.title is not None:
            n.title = item.title
        if item.content is not None:
            n.content = item.content
        if item.todo_items is not None:
            n.todo_items = item.todo_items
        flag_modified(n, "updated_at")   # re-encrypting isn't an edit: keep the list order
    user.password_hash = auth.hash_password(body.new_password)
    user.session_epoch = (user.session_epoch or 0) + 1
    db.commit()
    auth.set_session_cookie(response, user.id, user.session_epoch)
    return None


RECENTLY_DELETED_DAYS = 30


def purge_expired_deleted(db: Session, user_id: int) -> None:
    """Notes stay in Recently Deleted for 30 days, then go for good. There is no scheduler on this host,
    so this runs whenever the person opens the app or looks at Recently Deleted."""
    cutoff = models.utc_now() - timedelta(days=RECENTLY_DELETED_DAYS)
    removed = (
        db.query(models.Note)
        .filter(models.Note.user_id == user_id, models.Note.deleted_at.isnot(None), models.Note.deleted_at < cutoff)
        .delete(synchronize_session=False)
    )
    if removed:
        db.commit()


@app.get("/api/auth/me", response_model=schemas.UserResponse)
def me(user_id: int = Depends(auth.get_current_user_id), db: Session = Depends(get_db)):
    user = db.query(models.User).filter(models.User.id == user_id).first()
    if not user:
        raise HTTPException(status_code=401, detail="Account not found.")
    # Called on every page load, so this doubles as the "last seen" heartbeat (at most one write per hour).
    now = models.utc_now()
    seen = _aware(user.last_seen_at)
    if seen is None or now - seen > timedelta(hours=1):
        user.last_seen_at = now
        db.commit()
        db.refresh(user)
    purge_expired_deleted(db, user_id)
    return user


# ==================== OWNER-ONLY METRICS ====================

@app.get("/api/admin/stats")
def admin_stats(_: None = Depends(auth.require_admin), db: Session = Depends(get_db)):
    now = models.utc_now()
    week_ago = now - timedelta(days=7)
    since = now - timedelta(days=29)

    total_users = db.query(func.count(models.User.id)).scalar() or 0
    new_users_7d = db.query(func.count(models.User.id)).filter(models.User.created_at >= week_ago).scalar() or 0
    active_users_7d = db.query(func.count(models.User.id)).filter(models.User.last_seen_at >= week_ago).scalar() or 0
    total_notes = db.query(func.count(models.Note.id)).filter(models.Note.deleted_at.is_(None)).scalar() or 0

    day = func.date(models.User.created_at)
    rows = (
        db.query(day, func.count(models.User.id))
        .filter(models.User.created_at >= since)
        .group_by(day)
        .all()
    )
    by_day = {str(d): c for d, c in rows}
    signups_by_day = []
    for i in range(30):
        d = (now - timedelta(days=29 - i)).date().isoformat()
        signups_by_day.append({"date": d, "count": by_day.get(d, 0)})

    return {
        "total_users": total_users,
        "new_users_7d": new_users_7d,
        "active_users_7d": active_users_7d,
        "total_notes": total_notes,
        "signups_by_day": signups_by_day,
        "generated_at": now.isoformat(),
    }


# ==================== WALLPAPERS ====================

VIEW_KEYS = ("all", "quick", "bookmarks", "todos", "most_used", "deleted")
MAX_WALLPAPERS_PER_USER = 12
MAX_NOTES_PER_USER = 2000   # everything an account holds, Recently Deleted included
MAX_WALLPAPER_BYTES = 1_500_000


def _require_own_wallpaper(db: Session, value: Optional[str], user_id: int) -> None:
    """A custom wallpaper can only be used by the person who uploaded it."""
    if value and value.startswith("custom:"):
        found = (
            db.query(models.Wallpaper.id)
            .filter(models.Wallpaper.id == int(value[7:]), models.Wallpaper.user_id == user_id)
            .first()
        )
        if not found:
            raise HTTPException(status_code=404, detail="Wallpaper not found.")


@app.get("/api/wallpapers", response_model=List[schemas.WallpaperResponse])
def list_wallpapers(user_id: int = Depends(auth.get_current_user_id), db: Session = Depends(get_db)):
    rows = (  # the image bytes are deliberately not loaded for a list
        db.query(models.Wallpaper.id, models.Wallpaper.name, models.Wallpaper.created_at)
        .filter(models.Wallpaper.user_id == user_id)
        .order_by(models.Wallpaper.id.asc())
        .all()
    )
    return [schemas.WallpaperResponse(id=r.id, name=r.name, created_at=r.created_at) for r in rows]


@app.post("/api/wallpapers", response_model=schemas.WallpaperResponse, status_code=status.HTTP_201_CREATED)
def upload_wallpaper(
    data: bytes = Body(..., media_type="image/jpeg"),
    name: str = Query("My wallpaper", max_length=60),
    user_id: int = Depends(auth.get_current_user_id),
    db: Session = Depends(get_db),
):
    if not data:
        raise HTTPException(status_code=400, detail="No image received.")
    if len(data) > MAX_WALLPAPER_BYTES:
        raise HTTPException(status_code=413, detail="That image is too large even after shrinking. Try a smaller one.")
    if not data.startswith(b"\xff\xd8\xff"):  # the browser always converts to JPEG before uploading
        raise HTTPException(status_code=415, detail="Please upload a JPEG image.")
    count = db.query(func.count(models.Wallpaper.id)).filter(models.Wallpaper.user_id == user_id).scalar() or 0
    if count >= MAX_WALLPAPERS_PER_USER:
        raise HTTPException(status_code=409, detail=f"You can keep up to {MAX_WALLPAPERS_PER_USER} wallpapers. Delete one first.")
    clean_name = "".join(ch for ch in name if ch.isprintable()).strip()[:60] or "My wallpaper"
    wallpaper = models.Wallpaper(user_id=user_id, name=clean_name, data=data)
    db.add(wallpaper)
    db.commit()
    db.refresh(wallpaper)
    return schemas.WallpaperResponse(id=wallpaper.id, name=wallpaper.name, created_at=wallpaper.created_at)


@app.get("/api/wallpapers/{wallpaper_id}")
def get_wallpaper_image(
    wallpaper_id: int,
    user_id: int = Depends(auth.get_current_user_id),
    db: Session = Depends(get_db),
):
    wallpaper = (
        db.query(models.Wallpaper)
        .filter(models.Wallpaper.id == wallpaper_id, models.Wallpaper.user_id == user_id)
        .first()
    )
    if not wallpaper:
        raise HTTPException(status_code=404, detail="Wallpaper not found.")
    return Response(
        content=bytes(wallpaper.data),
        media_type="image/jpeg",
        headers={"Cache-Control": "private, max-age=3600", "X-Content-Type-Options": "nosniff"},
    )


@app.delete("/api/wallpapers/{wallpaper_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_wallpaper(
    wallpaper_id: int,
    user_id: int = Depends(auth.get_current_user_id),
    db: Session = Depends(get_db),
):
    wallpaper = (
        db.query(models.Wallpaper)
        .filter(models.Wallpaper.id == wallpaper_id, models.Wallpaper.user_id == user_id)
        .first()
    )
    if not wallpaper:
        raise HTTPException(status_code=404, detail="Wallpaper not found.")
    ref = f"custom:{wallpaper_id}"
    # Anything using it falls back to the default instead of pointing at an image that no longer exists.
    db.query(models.Folder).filter(models.Folder.user_id == user_id, models.Folder.wallpaper == ref).update(
        {"wallpaper": "default-paper"}, synchronize_session=False
    )
    db.query(models.Note).filter(models.Note.user_id == user_id, models.Note.wallpaper == ref).update(
        {"wallpaper": None, "updated_at": models.Note.updated_at}, synchronize_session=False  # keep the note's place in the list
    )
    db.query(models.ViewWallpaper).filter(
        models.ViewWallpaper.user_id == user_id, models.ViewWallpaper.wallpaper == ref
    ).delete(synchronize_session=False)
    db.delete(wallpaper)
    db.commit()
    return None


@app.get("/api/view-wallpapers")
def list_view_wallpapers(user_id: int = Depends(auth.get_current_user_id), db: Session = Depends(get_db)):
    rows = db.query(models.ViewWallpaper).filter(models.ViewWallpaper.user_id == user_id).all()
    return {r.view_key: r.wallpaper for r in rows}


@app.put("/api/view-wallpapers/{view_key}")
def set_view_wallpaper(
    view_key: str,
    body: schemas.ViewWallpaperSet,
    user_id: int = Depends(auth.get_current_user_id),
    db: Session = Depends(get_db),
):
    if view_key not in VIEW_KEYS:
        raise HTTPException(status_code=404, detail="Unknown view.")
    _require_own_wallpaper(db, body.wallpaper, user_id)
    row = db.get(models.ViewWallpaper, (user_id, view_key))
    if row:
        row.wallpaper = body.wallpaper
    else:
        db.add(models.ViewWallpaper(user_id=user_id, view_key=view_key, wallpaper=body.wallpaper))
    db.commit()
    return {"view_key": view_key, "wallpaper": body.wallpaper}


# ==================== FOLDER ENDPOINTS ====================

def _get_owned_folder(db: Session, folder_id: int, user_id: int) -> models.Folder:
    folder = (
        db.query(models.Folder)
        .filter(models.Folder.id == folder_id, models.Folder.user_id == user_id)
        .first()
    )
    if not folder:
        raise HTTPException(status_code=404, detail="Folder not found.")
    return folder


def _get_owned_note(db: Session, note_id: int, user_id: int) -> models.Note:
    note = (
        db.query(models.Note)
        .filter(models.Note.id == note_id, models.Note.user_id == user_id)
        .first()
    )
    if not note:
        raise HTTPException(status_code=404, detail="Note not found.")
    return note


@app.get("/api/folders", response_model=List[schemas.FolderResponse])
def list_folders(user_id: int = Depends(auth.get_current_user_id), db: Session = Depends(get_db)):
    folders = (
        db.query(models.Folder)
        .filter(models.Folder.user_id == user_id)
        .order_by(models.Folder.position.asc(), models.Folder.id.asc())
        .all()
    )
    counts = dict(
        db.query(models.Note.folder_id, func.count(models.Note.id))
        .filter(models.Note.user_id == user_id, models.Note.deleted_at.is_(None))
        .group_by(models.Note.folder_id)
        .all()
    )
    for f in folders:
        f.note_count = counts.get(f.id, 0)
    return folders


@app.put("/api/folders/order", response_model=List[schemas.FolderResponse])
def reorder_folders(
    body: schemas.FolderOrder,
    user_id: int = Depends(auth.get_current_user_id),
    db: Session = Depends(get_db),
):
    """Save the sidebar order after dragging folders around. Send every folder id, in the order you want."""
    folders = db.query(models.Folder).filter(models.Folder.user_id == user_id).all()
    mine = {f.id: f for f in folders}
    if len(set(body.ids)) != len(body.ids) or set(body.ids) != set(mine):
        raise HTTPException(status_code=400, detail="Send each of your folders exactly once.")
    for index, folder_id in enumerate(body.ids):
        mine[folder_id].position = index
    db.commit()
    return sorted(folders, key=lambda f: (f.position, f.id))


@app.post("/api/folders", response_model=schemas.FolderResponse, status_code=status.HTTP_201_CREATED)
def create_folder(
    folder_in: schemas.FolderCreate,
    user_id: int = Depends(auth.get_current_user_id),
    db: Session = Depends(get_db),
):
    existing = (
        db.query(models.Folder)
        .filter(models.Folder.user_id == user_id, models.Folder.name == folder_in.name)
        .first()
    )
    if existing:
        raise HTTPException(status_code=400, detail="A folder with this name already exists.")
    _require_own_wallpaper(db, folder_in.wallpaper, user_id)
    last = db.query(func.max(models.Folder.position)).filter(models.Folder.user_id == user_id).scalar()
    folder = models.Folder(user_id=user_id, position=(last or 0) + 1, **folder_in.model_dump())
    db.add(folder)
    db.commit()
    db.refresh(folder)
    return folder


@app.patch("/api/folders/{folder_id}", response_model=schemas.FolderResponse)
def update_folder(
    folder_id: int,
    folder_in: schemas.FolderUpdate,
    user_id: int = Depends(auth.get_current_user_id),
    db: Session = Depends(get_db),
):
    folder = _get_owned_folder(db, folder_id, user_id)

    update_data = folder_in.model_dump(exclude_unset=True)
    _require_own_wallpaper(db, update_data.get("wallpaper"), user_id)
    for key, value in update_data.items():
        setattr(folder, key, value)

    db.commit()
    db.refresh(folder)
    return folder


@app.delete("/api/folders/{folder_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_folder(
    folder_id: int,
    user_id: int = Depends(auth.get_current_user_id),
    db: Session = Depends(get_db),
):
    """Deleting a folder sends its notes to Recently Deleted, where they can be recovered.
    They are moved to another folder first, because every note has to live in a folder."""
    folder = _get_owned_folder(db, folder_id, user_id)
    if folder.folder_type == "quick":
        raise HTTPException(status_code=400, detail="The Quick Notes folder cannot be deleted.")
    others = (
        db.query(models.Folder)
        .filter(models.Folder.user_id == user_id, models.Folder.id != folder_id)
        .order_by(models.Folder.position.asc(), models.Folder.id.asc())
        .all()
    )
    if not others:
        raise HTTPException(status_code=400, detail="You need at least one folder.")
    target = next((f for f in others if f.folder_type != "quick"), others[0])
    db.query(models.Note).filter(models.Note.folder_id == folder_id).update(
        {
            "folder_id": target.id,
            "deleted_at": case((models.Note.deleted_at.is_(None), models.utc_now()), else_=models.Note.deleted_at),
            "updated_at": models.Note.updated_at,  # not an edit
        },
        synchronize_session=False,
    )
    db.expire_all()
    db.delete(db.get(models.Folder, folder_id))
    db.commit()
    return None


# ==================== NOTE ENDPOINTS ====================

@app.get("/api/notes", response_model=List[schemas.NoteResponse])
def list_notes(
    folder_id: Optional[int] = Query(None, description="Filter by specific folder ID"),
    smart_folder: Optional[str] = Query(
        None,
        pattern="^(all|quick|bookmarks|most_used|todos|deleted)$",
        description="Built-in smart views: all, quick, bookmarks, most_used (top 20), todos, deleted (Recently Deleted)",
    ),
    search: Optional[str] = Query(None, description="Search notes by title or plaintext content"),
    bookmark_color: Optional[str] = Query(None, description="Filter by bookmark color"),
    user_id: int = Depends(auth.get_current_user_id),
    db: Session = Depends(get_db),
):
    query = db.query(models.Note).filter(models.Note.user_id == user_id)

    if smart_folder == "deleted":
        purge_expired_deleted(db, user_id)
        return query.filter(models.Note.deleted_at.isnot(None)).order_by(desc(models.Note.deleted_at)).all()
    query = query.filter(models.Note.deleted_at.is_(None))  # every other view only shows normal notes

    if smart_folder == "bookmarks":
        query = query.filter(models.Note.is_bookmarked.is_(True))
    elif smart_folder == "todos":
        query = query.filter(models.Note.note_type == "todo")
    elif smart_folder == "quick":
        quick_folder = (
            db.query(models.Folder)
            .filter(models.Folder.user_id == user_id, models.Folder.folder_type == "quick")
            .first()
        )
        if quick_folder:
            query = query.filter(
                or_(models.Note.folder_id == quick_folder.id, models.Note.is_global.is_(True))
            )
    elif smart_folder == "most_used":
        return (
            query.order_by(desc(models.Note.view_count), desc(models.Note.updated_at))
            .limit(20)
            .all()
        )
    elif folder_id is not None:
        query = query.filter(
            or_(models.Note.folder_id == folder_id, models.Note.is_global.is_(True))
        )

    if bookmark_color:
        query = query.filter(
            models.Note.is_bookmarked.is_(True),
            models.Note.bookmark_color == bookmark_color,
        )

    if search:
        pattern = f"%{search}%"
        query = query.filter(
            or_(
                models.Note.title.ilike(pattern),
                (models.Note.is_encrypted.is_(False) & models.Note.content.ilike(pattern)),
            )
        )

    return query.order_by(
        desc(models.Note.is_global),
        desc(models.Note.is_bookmarked),
        desc(models.Note.updated_at),
    ).all()


@app.get("/api/notes/{note_id}", response_model=schemas.NoteResponse)
def get_note(
    note_id: int,
    user_id: int = Depends(auth.get_current_user_id),
    db: Session = Depends(get_db),
):
    note = _get_owned_note(db, note_id, user_id)
    if note.deleted_at is None:
        note.view_count += 1
        note.last_opened_at = models.utc_now()
        flag_modified(note, "updated_at")   # looking at a note isn't an edit, so it must not move up the list
        db.commit()
        db.refresh(note)
    return note


@app.post("/api/notes", response_model=schemas.NoteResponse, status_code=status.HTTP_201_CREATED)
def create_note(
    note_in: schemas.NoteCreate,
    user_id: int = Depends(auth.get_current_user_id),
    db: Session = Depends(get_db),
):
    folder = (
        db.query(models.Folder)
        .filter(models.Folder.id == note_in.folder_id, models.Folder.user_id == user_id)
        .first()
    )
    if not folder:
        raise HTTPException(status_code=404, detail="Target folder does not exist.")

    _require_own_wallpaper(db, note_in.wallpaper, user_id)
    if db.query(func.count(models.Note.id)).filter(models.Note.user_id == user_id).scalar() >= MAX_NOTES_PER_USER:
        raise HTTPException(
            status_code=409,
            detail=f"You have reached the limit of {MAX_NOTES_PER_USER:,} notes (Recently Deleted counts too). Delete some notes permanently to make room.",
        )
    note = models.Note(user_id=user_id, **note_in.model_dump())
    db.add(note)
    db.commit()
    db.refresh(note)
    return note


@app.put("/api/notes/{note_id}", response_model=schemas.NoteResponse)
def update_note(
    note_id: int,
    note_in: schemas.NoteUpdate,
    touch: bool = Query(True, description="False = do not count this as an edit (keeps the note's place in the list)"),
    user_id: int = Depends(auth.get_current_user_id),
    db: Session = Depends(get_db),
):
    note = _get_owned_note(db, note_id, user_id)
    if note.deleted_at is not None:
        raise HTTPException(status_code=409, detail="This note is in Recently Deleted. Recover it to edit it.")

    update_data = note_in.model_dump(exclude_unset=True)
    _require_own_wallpaper(db, update_data.get("wallpaper"), user_id)

    # Moving a note into another folder is only allowed if that folder is also yours.
    if update_data.get("folder_id") is not None:
        _get_owned_folder(db, update_data["folder_id"], user_id)

    new_type = update_data.get("note_type", note.note_type)
    new_todos = update_data.get("todo_items", note.todo_items) or []
    new_max = update_data.get("max_items_rule", note.max_items_rule)

    if new_type == "todo" and len(new_todos) > new_max:
        raise HTTPException(
            status_code=422,
            detail=f"Todo list cannot exceed the rule limit of {new_max} items.",
        )

    for key, value in update_data.items():
        setattr(note, key, value)
    if not touch:
        # Naming the column in the UPDATE stops it from being set to "now" automatically.
        flag_modified(note, "updated_at")

    db.commit()
    db.refresh(note)
    return note


@app.delete("/api/notes/{note_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_note(
    note_id: int,
    permanent: bool = Query(False, description="Remove for good. Only allowed for notes already in Recently Deleted."),
    user_id: int = Depends(auth.get_current_user_id),
    db: Session = Depends(get_db),
):
    note = _get_owned_note(db, note_id, user_id)
    if permanent:
        if note.deleted_at is None:
            raise HTTPException(status_code=409, detail="Move the note to Recently Deleted first.")
        db.delete(note)
    elif note.deleted_at is None:
        note.deleted_at = models.utc_now()
        flag_modified(note, "updated_at")  # deleting is not an edit
    db.commit()
    return None


@app.post("/api/notes/bulk")
def bulk_notes(
    body: schemas.NoteBulk,
    user_id: int = Depends(auth.get_current_user_id),
    db: Session = Depends(get_db),
):
    """Apply one action to several notes in a single request: move, bookmark, global, delete, recover, purge.
    All of the notes must be yours. None of these count as an edit, so the list order is not shuffled."""
    ids = set(body.ids)
    notes = db.query(models.Note).filter(models.Note.user_id == user_id, models.Note.id.in_(ids)).all()
    if len(notes) != len(ids):
        raise HTTPException(status_code=404, detail="Some of those notes were not found.")
    action = body.action
    now = models.utc_now()

    if action in ("move", "bookmark", "unbookmark", "global", "unglobal"):
        if any(n.deleted_at is not None for n in notes):
            raise HTTPException(status_code=409, detail="Notes in Recently Deleted cannot be changed. Recover them first.")
    if action == "move":
        if body.folder_id is None:
            raise HTTPException(status_code=422, detail="Choose a folder to move the notes to.")
        _get_owned_folder(db, body.folder_id, user_id)
    if action == "purge" and any(n.deleted_at is None for n in notes):
        raise HTTPException(status_code=409, detail="Only notes in Recently Deleted can be deleted permanently.")

    changed = 0
    for n in notes:
        if action == "purge":
            db.delete(n)
            changed += 1
            continue
        if action == "delete":
            if n.deleted_at is not None:
                continue
            n.deleted_at = now
        elif action == "recover":
            if n.deleted_at is None:
                continue
            n.deleted_at = None
        elif action == "move":
            n.folder_id = body.folder_id
        elif action in ("bookmark", "unbookmark"):
            n.is_bookmarked = action == "bookmark"
        elif action in ("global", "unglobal"):
            n.is_global = action == "global"
        flag_modified(n, "updated_at")
        changed += 1
    db.commit()
    return {"count": changed}


# ==================== TAP-TO-DISAPPEAR TODO ENDPOINTS ====================

@app.post("/api/notes/{note_id}/todos", response_model=schemas.NoteResponse)
def add_todo_item(
    note_id: int,
    item: schemas.TodoItemAdd,
    user_id: int = Depends(auth.get_current_user_id),
    db: Session = Depends(get_db),
):
    note = _get_owned_note(db, note_id, user_id)
    if note.deleted_at is not None:
        raise HTTPException(status_code=409, detail="This note is in Recently Deleted. Recover it to edit it.")
    if note.note_type != "todo":
        raise HTTPException(status_code=400, detail="This note is not a todo list note.")

    current_items = list(note.todo_items or [])
    if len(current_items) >= note.max_items_rule:
        raise HTTPException(
            status_code=422,
            detail=f"Rule constraint reached: maximum of {note.max_items_rule} todo items allowed.",
        )

    current_items.append(item.text)
    note.todo_items = current_items
    db.commit()
    db.refresh(note)
    return note


@app.delete("/api/notes/{note_id}/todos/{item_index}", response_model=schemas.NoteResponse)
def complete_and_disappear_todo_item(
    note_id: int,
    item_index: int,
    user_id: int = Depends(auth.get_current_user_id),
    db: Session = Depends(get_db),
):
    """Makes a todo item disappear immediately when tapped."""
    note = _get_owned_note(db, note_id, user_id)
    if note.deleted_at is not None:
        raise HTTPException(status_code=409, detail="This note is in Recently Deleted. Recover it to edit it.")
    if note.note_type != "todo":
        raise HTTPException(status_code=400, detail="This note is not a todo list note.")

    current_items = list(note.todo_items or [])
    if item_index < 0 or item_index >= len(current_items):
        raise HTTPException(status_code=404, detail="Todo item index out of range.")

    current_items.pop(item_index)
    note.todo_items = current_items
    db.commit()
    db.refresh(note)
    return note
