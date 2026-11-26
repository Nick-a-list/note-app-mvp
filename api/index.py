import logging
import sys
from contextlib import asynccontextmanager
from datetime import timedelta, timezone
from pathlib import Path
from typing import List, Optional
from urllib.parse import parse_qs, urlencode

from fastapi import Depends, FastAPI, HTTPException, Query, Request, Response, status
from fastapi.responses import FileResponse, HTMLResponse
from sqlalchemy import desc, func, inspect, or_
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

# Ensure the api/ directory is on sys.path for Vercel serverless execution
CURRENT_DIR = Path(__file__).resolve().parent
BASE_DIR = CURRENT_DIR.parent
if str(CURRENT_DIR) not in sys.path:
    sys.path.insert(0, str(CURRENT_DIR))

try:
    from . import auth, models, schemas
    from .database import SessionLocal, engine, get_db
except ImportError:
    import auth
    import models
    import schemas
    from database import SessionLocal, engine, get_db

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


def init_schema(bind) -> None:
    migrate_legacy_schema(bind)
    models.Base.metadata.create_all(bind=bind)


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


@app.get("/api/health")
def health_check():
    return {"status": "ok"}


# ==================== AUTH ENDPOINTS ====================

def _aware(dt):
    """SQLite returns naive datetimes; treat them as UTC so comparisons work everywhere."""
    if dt is None:
        return None
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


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
    auth.set_session_cookie(response, user.id)
    return user


@app.post("/api/auth/login", response_model=schemas.UserResponse)
def login(body: schemas.LoginRequest, response: Response, db: Session = Depends(get_db)):
    user = db.query(models.User).filter(models.User.username == body.username.strip().lower()).first()
    # Always run one password check so a wrong username and a wrong password take the same time.
    password_ok = auth.verify_password(body.password, user.password_hash if user else auth.dummy_hash())
    if not user or not password_ok:
        raise HTTPException(status_code=401, detail="Incorrect username or password.")

    user.last_seen_at = models.utc_now()
    db.commit()
    db.refresh(user)
    auth.set_session_cookie(response, user.id)
    return user


@app.post("/api/auth/logout", status_code=status.HTTP_204_NO_CONTENT)
def logout(response: Response):
    auth.clear_session_cookie(response)
    return None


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
    total_notes = db.query(func.count(models.Note.id)).scalar() or 0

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
    return (
        db.query(models.Folder)
        .filter(models.Folder.user_id == user_id)
        .order_by(models.Folder.id.asc())
        .all()
    )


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
    folder = models.Folder(user_id=user_id, **folder_in.model_dump())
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
    folder = _get_owned_folder(db, folder_id, user_id)
    db.delete(folder)
    db.commit()
    return None


# ==================== NOTE ENDPOINTS ====================

@app.get("/api/notes", response_model=List[schemas.NoteResponse])
def list_notes(
    folder_id: Optional[int] = Query(None, description="Filter by specific folder ID"),
    smart_folder: Optional[str] = Query(
        None,
        pattern="^(all|quick|bookmarks|most_used|todos)$",
        description="Built-in smart views: all, quick, bookmarks, most_used (top 20), todos",
    ),
    search: Optional[str] = Query(None, description="Search notes by title or plaintext content"),
    bookmark_color: Optional[str] = Query(None, description="Filter by bookmark color"),
    user_id: int = Depends(auth.get_current_user_id),
    db: Session = Depends(get_db),
):
    query = db.query(models.Note).filter(models.Note.user_id == user_id)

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
    note.view_count += 1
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

    note = models.Note(user_id=user_id, **note_in.model_dump())
    db.add(note)
    db.commit()
    db.refresh(note)
    return note


@app.put("/api/notes/{note_id}", response_model=schemas.NoteResponse)
def update_note(
    note_id: int,
    note_in: schemas.NoteUpdate,
    user_id: int = Depends(auth.get_current_user_id),
    db: Session = Depends(get_db),
):
    note = _get_owned_note(db, note_id, user_id)

    update_data = note_in.model_dump(exclude_unset=True)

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

    db.commit()
    db.refresh(note)
    return note


@app.delete("/api/notes/{note_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_note(
    note_id: int,
    user_id: int = Depends(auth.get_current_user_id),
    db: Session = Depends(get_db),
):
    note = _get_owned_note(db, note_id, user_id)
    db.delete(note)
    db.commit()
    return None


# ==================== TAP-TO-DISAPPEAR TODO ENDPOINTS ====================

@app.post("/api/notes/{note_id}/todos", response_model=schemas.NoteResponse)
def add_todo_item(
    note_id: int,
    item: schemas.TodoItemAdd,
    user_id: int = Depends(auth.get_current_user_id),
    db: Session = Depends(get_db),
):
    note = _get_owned_note(db, note_id, user_id)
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
