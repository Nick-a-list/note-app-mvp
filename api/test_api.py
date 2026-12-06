import json
from datetime import timedelta
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, inspect, text
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from . import auth
from .database import Base, get_db
from .index import app, init_schema

# In-memory SQLite database for fast isolated CI testing
SQLALCHEMY_DATABASE_URL = "sqlite://"
engine = create_engine(
    SQLALCHEMY_DATABASE_URL,
    connect_args={"check_same_thread": False},
    poolclass=StaticPool,
)
TestingSessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=engine)


def override_get_db():
    db = TestingSessionLocal()
    try:
        yield db
    finally:
        db.close()


app.dependency_overrides[get_db] = override_get_db


@pytest.fixture(autouse=True)
def setup_db(monkeypatch):
    # Real hashing uses 600k iterations; use a tiny count so the test suite stays fast.
    monkeypatch.setattr(auth, "PBKDF2_ITERATIONS", 1000)
    Base.metadata.create_all(bind=engine)
    yield
    Base.metadata.drop_all(bind=engine)


def make_user(username="alice", password="password123"):
    """Return a fresh client that is registered and logged in as `username`."""
    c = TestClient(app)
    res = c.post("/api/auth/register", json={"username": username, "password": password})
    assert res.status_code == 201, res.text
    return c


@pytest.fixture
def client():
    return make_user("alice")


# ---------- Accounts ----------

def test_register_logs_in_and_seeds_default_folders(client):
    me = client.get("/api/auth/me")
    assert me.status_code == 200
    assert me.json()["username"] == "alice"
    assert "password" not in me.text

    folders = client.get("/api/folders").json()
    assert [f["name"] for f in folders] == ["Quick Notes", "General Notes", "Daily Todos"]


def test_requests_without_login_are_rejected():
    anon = TestClient(app)
    assert anon.get("/api/folders").status_code == 401
    assert anon.get("/api/notes").status_code == 401
    assert anon.post("/api/notes", json={"folder_id": 1}).status_code == 401
    assert anon.get("/api/auth/me").status_code == 401
    assert anon.get("/api/health").status_code == 200  # public


def test_duplicate_usernames_are_rejected_case_insensitively(client):
    other = TestClient(app)
    res = other.post("/api/auth/register", json={"username": "ALICE", "password": "password123"})
    assert res.status_code == 409


def test_registration_validation():
    c = TestClient(app)
    assert c.post("/api/auth/register", json={"username": "ab", "password": "password123"}).status_code == 422
    assert c.post("/api/auth/register", json={"username": "bad name!", "password": "password123"}).status_code == 422
    assert c.post("/api/auth/register", json={"username": "bobby", "password": "short"}).status_code == 422


def test_login_logout_flow(client):
    fresh = TestClient(app)
    assert fresh.post("/api/auth/login", json={"username": "alice", "password": "wrong-password"}).status_code == 401
    assert fresh.post("/api/auth/login", json={"username": "nobody", "password": "password123"}).status_code == 401

    ok = fresh.post("/api/auth/login", json={"username": "Alice", "password": "password123"})
    assert ok.status_code == 200
    assert fresh.get("/api/folders").status_code == 200

    assert fresh.post("/api/auth/logout").status_code == 204
    assert fresh.get("/api/folders").status_code == 401


def test_tampered_session_cookie_is_rejected():
    c = TestClient(app)
    c.cookies.set("session", "not-a-real-token")
    assert c.get("/api/folders").status_code == 401


def test_users_cannot_see_or_change_each_others_data(client):
    # Alice makes a folder and a note
    alice_folder = client.get("/api/folders").json()[0]["id"]
    note = client.post("/api/notes", json={"folder_id": alice_folder, "title": "Alice secret"}).json()

    bob = make_user("bobby")
    assert bob.get("/api/notes").json() == []                             # list is empty
    assert bob.get(f"/api/notes/{note['id']}").status_code == 404         # can't read
    assert bob.put(f"/api/notes/{note['id']}", json={"title": "hacked"}).status_code == 404
    assert bob.delete(f"/api/notes/{note['id']}").status_code == 404
    assert bob.post(f"/api/notes/{note['id']}/todos", json={"text": "x"}).status_code == 404
    assert bob.patch(f"/api/folders/{alice_folder}", json={"name": "mine now"}).status_code == 404
    assert bob.delete(f"/api/folders/{alice_folder}").status_code == 404

    # Bob can't drop a note into Alice's folder, or move his own note there
    assert bob.post("/api/notes", json={"folder_id": alice_folder, "title": "intruder"}).status_code == 404
    bob_folder = bob.get("/api/folders").json()[0]["id"]
    bob_note = bob.post("/api/notes", json={"folder_id": bob_folder, "title": "Bob note"}).json()
    assert bob.put(f"/api/notes/{bob_note['id']}", json={"folder_id": alice_folder}).status_code == 404

    # Alice's data is untouched
    assert client.get(f"/api/notes/{note['id']}").json()["title"] == "Alice secret"
    assert len(client.get("/api/notes").json()) == 1


def test_folder_names_are_unique_per_user_not_globally(client):
    assert client.post("/api/folders", json={"name": "Ideas"}).status_code == 201
    assert client.post("/api/folders", json={"name": "Ideas"}).status_code == 400
    bob = make_user("bobby")
    assert bob.post("/api/folders", json={"name": "Ideas"}).status_code == 201


# ---------- Original feature tests (now logged in) ----------

def test_default_folders_and_wallpaper_update(client):
    res = client.get("/api/folders")
    assert res.status_code == 200
    folders = res.json()
    assert len(folders) >= 3

    # Update wallpaper for a specific folder
    folder_id = folders[0]["id"]
    patch_res = client.patch(f"/api/folders/{folder_id}", json={"wallpaper": "pastel-clouds"})
    assert patch_res.status_code == 200
    assert patch_res.json()["wallpaper"] == "pastel-clouds"


def test_encrypted_note_persistence(client):
    folders = client.get("/api/folders").json()
    folder_id = folders[0]["id"]

    payload = {
        "folder_id": folder_id,
        "title": "Secret Journal",
        "content": "U2FsdGVkX1+ciphertext_only_server_cannot_read",
        "is_encrypted": True,
        "encryption_iv": "a1b2c3d4e5f6",
        "encryption_salt": "998877665544",
    }
    res = client.post("/api/notes", json=payload)
    assert res.status_code == 201
    data = res.json()
    assert data["is_encrypted"] is True
    assert data["content"] == "U2FsdGVkX1+ciphertext_only_server_cannot_read"


def test_todo_max_10_constraint_and_tap_to_disappear(client):
    folders = client.get("/api/folders").json()
    folder_id = folders[0]["id"]

    # Creating a todo note with 10 items succeeds
    ten_items = [f"Task {i}" for i in range(1, 11)]
    res = client.post(
        "/api/notes",
        json={
            "folder_id": folder_id,
            "title": "Capped Todo List",
            "note_type": "todo",
            "todo_items": ten_items,
            "max_items_rule": 10,
        },
    )
    assert res.status_code == 201
    note_id = res.json()["id"]

    # Attempting to add an 11th item is rejected by the rule constraint
    overflow_res = client.post(f"/api/notes/{note_id}/todos", json={"text": "Task 11"})
    assert overflow_res.status_code == 422

    # Tapping an item makes it disappear immediately
    tap_res = client.delete(f"/api/notes/{note_id}/todos/0")
    assert tap_res.status_code == 200
    assert len(tap_res.json()["todo_items"]) == 9
    assert "Task 1" not in tap_res.json()["todo_items"]


def test_bookmarks_pin_to_top_and_filter_by_color(client):
    folders = client.get("/api/folders").json()
    folder_id = folders[0]["id"]

    # Regular note created first
    client.post("/api/notes", json={"folder_id": folder_id, "title": "Normal Note"})
    # Bookmarked note created second
    client.post(
        "/api/notes",
        json={
            "folder_id": folder_id,
            "title": "Pinned Note",
            "is_bookmarked": True,
            "bookmark_color": "red",
        },
    )

    notes = client.get(f"/api/notes?folder_id={folder_id}").json()
    assert notes[0]["title"] == "Pinned Note"

    red_bookmarks = client.get("/api/notes?bookmark_color=red").json()
    assert len(red_bookmarks) == 1
    assert red_bookmarks[0]["title"] == "Pinned Note"


# ---------- Owner-only metrics ----------

def test_admin_stats_disabled_until_token_is_configured(monkeypatch, client):
    monkeypatch.delenv("ADMIN_TOKEN", raising=False)
    assert client.get("/api/admin/stats", headers={"X-Admin-Token": "anything"}).status_code == 404


def test_admin_stats_requires_the_right_token_and_counts_users(monkeypatch, client):
    monkeypatch.setenv("ADMIN_TOKEN", "super-secret-admin-token")
    make_user("bobby")
    make_user("carol")

    anon = TestClient(app)
    assert anon.get("/api/admin/stats").status_code == 401
    assert anon.get("/api/admin/stats", headers={"X-Admin-Token": "wrong"}).status_code == 401
    # A logged-in normal user is NOT an admin
    assert client.get("/api/admin/stats").status_code == 401

    res = anon.get("/api/admin/stats", headers={"X-Admin-Token": "super-secret-admin-token"})
    assert res.status_code == 200
    stats = res.json()
    assert stats["total_users"] == 3
    assert stats["new_users_7d"] == 3
    assert stats["active_users_7d"] == 3
    assert len(stats["signups_by_day"]) == 30
    assert stats["signups_by_day"][-1]["count"] == 3  # all three signed up today
    assert "password" not in res.text and "alice" not in res.text  # aggregate numbers only, no usernames


# ---------- Upgrading the old (pre-accounts) database ----------

def test_legacy_schema_is_upgraded_in_place():
    legacy = create_engine("sqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False})
    with legacy.begin() as conn:
        conn.execute(text("CREATE TABLE folders (id INTEGER PRIMARY KEY, name VARCHAR(100) UNIQUE, folder_type VARCHAR(30), wallpaper VARCHAR(255), created_at DATETIME)"))
        conn.execute(text("CREATE TABLE notes (id INTEGER PRIMARY KEY, folder_id INTEGER, title VARCHAR(200))"))
        conn.execute(text("INSERT INTO folders (name, folder_type, wallpaper) VALUES ('Old', 'regular', 'x')"))

    init_schema(legacy)

    insp = inspect(legacy)
    assert insp.has_table("users")
    assert "user_id" in {c["name"] for c in insp.get_columns("folders")}
    assert "user_id" in {c["name"] for c in insp.get_columns("notes")}

    # Running it again on the new schema must not wipe anything
    with legacy.begin() as conn:
        conn.execute(text("INSERT INTO users (username, password_hash, created_at) VALUES ('u', 'h', CURRENT_TIMESTAMP)"))
        conn.execute(text("INSERT INTO folders (user_id, name, folder_type, wallpaper) VALUES (1, 'Keep', 'regular', 'x')"))
    init_schema(legacy)
    with legacy.begin() as conn:
        assert conn.execute(text("SELECT COUNT(*) FROM folders")).scalar() == 1


# ---------- Account login upgrade (old plain-password accounts -> browser-derived secret) ----------

def test_old_account_can_be_upgraded_once_with_the_old_password(client):
    secret = "a" * 64  # what the browser sends now: a value derived from the password
    assert client.post("/api/auth/upgrade", json={"old_password": "wrong-password", "new_password": secret}).status_code == 401
    assert client.post("/api/auth/upgrade", json={"old_password": "password123", "new_password": secret}).status_code == 204

    fresh = TestClient(app)
    assert fresh.post("/api/auth/login", json={"username": "alice", "password": "password123"}).status_code == 401  # old way is closed
    assert fresh.post("/api/auth/login", json={"username": "alice", "password": secret}).status_code == 200


def test_upgrade_requires_login():
    assert TestClient(app).post("/api/auth/upgrade", json={"old_password": "x", "new_password": "b" * 64}).status_code == 401


# ---------- Encrypted values are longer than plain text ----------

def test_long_encrypted_titles_and_todo_items_are_accepted(client):
    folder_id = client.get("/api/folders").json()[0]["id"]
    sealed_title = "e1." + "A" * 16 + "." + "B" * 1500
    note = client.post("/api/notes", json={"folder_id": folder_id, "title": sealed_title, "is_encrypted": True}).json()
    assert note["title"] == sealed_title

    todo = client.post("/api/notes", json={"folder_id": folder_id, "note_type": "todo"}).json()
    sealed_item = "e1." + "A" * 16 + "." + "C" * 1500
    res = client.post(f"/api/notes/{todo['id']}/todos", json={"text": sealed_item})
    assert res.status_code == 200 and res.json()["todo_items"] == [sealed_item]


# ---------- Wallpapers ----------

FAKE_JPEG = b"\xff\xd8\xff\xe0" + b"jpegdata" * 50


def upload(c, data=FAKE_JPEG, name="Space"):
    return c.post(f"/api/wallpapers?name={name}", content=data, headers={"Content-Type": "image/jpeg"})


def test_upload_list_and_fetch_wallpaper(client):
    res = upload(client)
    assert res.status_code == 201
    wid = res.json()["id"]
    assert res.json()["name"] == "Space"

    listing = client.get("/api/wallpapers").json()
    assert [w["id"] for w in listing] == [wid]
    assert "data" not in listing[0]  # a list never carries the image bytes

    img = client.get(f"/api/wallpapers/{wid}")
    assert img.status_code == 200
    assert img.content == FAKE_JPEG
    assert img.headers["content-type"] == "image/jpeg"
    assert "private" in img.headers["cache-control"]


def test_wallpaper_upload_rules(client):
    assert upload(client, data=b"").status_code in (400, 422)
    assert upload(client, data=b"GIF89a-not-a-jpeg").status_code == 415
    assert upload(client, data=b"\xff\xd8\xff" + b"0" * 1_600_000).status_code == 413
    for i in range(12):
        assert upload(client, name=f"w{i}").status_code == 201
    assert upload(client, name="one too many").status_code == 409


def test_wallpapers_are_private_to_their_owner(client):
    wid = upload(client).json()["id"]
    bob = make_user("bobby")
    assert bob.get("/api/wallpapers").json() == []
    assert bob.get(f"/api/wallpapers/{wid}").status_code == 404
    assert bob.delete(f"/api/wallpapers/{wid}").status_code == 404
    assert TestClient(app).get(f"/api/wallpapers/{wid}").status_code == 401
    assert TestClient(app).post("/api/wallpapers", content=FAKE_JPEG, headers={"Content-Type": "image/jpeg"}).status_code == 401

    # and nobody can point their own folders, notes or views at somebody else's image
    folder = bob.get("/api/folders").json()[0]["id"]
    assert bob.patch(f"/api/folders/{folder}", json={"wallpaper": f"custom:{wid}"}).status_code == 404
    note = bob.post("/api/notes", json={"folder_id": folder}).json()
    assert bob.put(f"/api/notes/{note['id']}", json={"wallpaper": f"custom:{wid}"}).status_code == 404
    assert bob.post("/api/notes", json={"folder_id": folder, "wallpaper": f"custom:{wid}"}).status_code == 404
    assert bob.put("/api/view-wallpapers/all", json={"wallpaper": f"custom:{wid}"}).status_code == 404


def test_folder_wallpaper_and_note_override_and_reset_to_default(client):
    wid = upload(client).json()["id"]
    folder = client.get("/api/folders").json()[0]["id"]
    assert client.patch(f"/api/folders/{folder}", json={"wallpaper": f"custom:{wid}"}).json()["wallpaper"] == f"custom:{wid}"
    assert client.patch(f"/api/folders/{folder}", json={"wallpaper": "night-sky"}).json()["wallpaper"] == "night-sky"
    assert client.patch(f"/api/folders/{folder}", json={"wallpaper": "../../etc/passwd"}).status_code == 422
    assert client.patch(f"/api/folders/{folder}", json={"wallpaper": "custom:abc"}).status_code == 422

    note = client.post("/api/notes", json={"folder_id": folder}).json()
    assert note["wallpaper"] is None                                   # starts on "default": follows the folder
    set_ = client.put(f"/api/notes/{note['id']}", json={"wallpaper": "warm-grid"}).json()
    assert set_["wallpaper"] == "warm-grid"
    assert client.put(f"/api/notes/{note['id']}", json={"title": "edited"}).json()["wallpaper"] == "warm-grid"  # other edits keep it
    back = client.put(f"/api/notes/{note['id']}", json={"wallpaper": None}).json()
    assert back["wallpaper"] is None                                   # switching to default clears it
    assert client.put(f"/api/notes/{note['id']}", json={"wallpaper": "nope"}).status_code == 422


def test_view_wallpapers(client):
    assert client.get("/api/view-wallpapers").json() == {}
    assert client.put("/api/view-wallpapers/all", json={"wallpaper": "night-sky"}).json() == {"view_key": "all", "wallpaper": "night-sky"}
    assert client.put("/api/view-wallpapers/all", json={"wallpaper": "warm-grid"}).status_code == 200  # replaces, no duplicate
    assert client.get("/api/view-wallpapers").json() == {"all": "warm-grid"}
    assert client.put("/api/view-wallpapers/nonsense", json={"wallpaper": "warm-grid"}).status_code == 404
    assert client.put("/api/view-wallpapers/all", json={"wallpaper": "bad value"}).status_code == 422
    bob = make_user("bobby")
    assert bob.get("/api/view-wallpapers").json() == {}  # per person
    assert TestClient(app).get("/api/view-wallpapers").status_code == 401


def test_deleting_a_wallpaper_resets_everything_that_used_it(client):
    wid = upload(client).json()["id"]
    ref = f"custom:{wid}"
    folder = client.get("/api/folders").json()[0]["id"]
    client.patch(f"/api/folders/{folder}", json={"wallpaper": ref})
    note = client.post("/api/notes", json={"folder_id": folder, "wallpaper": ref}).json()
    other = client.post("/api/notes", json={"folder_id": folder, "wallpaper": "night-sky"}).json()
    client.put("/api/view-wallpapers/todos", json={"wallpaper": ref})
    before = client.get(f"/api/notes/{note['id']}").json()["updated_at"]

    assert client.delete(f"/api/wallpapers/{wid}").status_code == 204
    assert client.get(f"/api/wallpapers/{wid}").status_code == 404
    assert client.get("/api/wallpapers").json() == []
    assert client.get("/api/folders").json()[0]["wallpaper"] == "default-paper"
    assert client.get("/api/view-wallpapers").json() == {}
    assert client.get(f"/api/notes/{note['id']}").json()["wallpaper"] is None
    assert client.get(f"/api/notes/{other['id']}").json()["wallpaper"] == "night-sky"  # unrelated ones untouched


# ---------- Upgrading a database made by the previous version ----------

def test_existing_notes_table_gets_the_wallpaper_column_without_losing_data():
    old = create_engine("sqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False})
    with old.begin() as conn:
        conn.execute(text("CREATE TABLE users (id INTEGER PRIMARY KEY, username VARCHAR(30) UNIQUE, password_hash VARCHAR(255), created_at DATETIME, last_seen_at DATETIME)"))
        conn.execute(text("CREATE TABLE folders (id INTEGER PRIMARY KEY, user_id INTEGER, name VARCHAR(100), folder_type VARCHAR(30), wallpaper VARCHAR(255), created_at DATETIME)"))
        conn.execute(text("CREATE TABLE notes (id INTEGER PRIMARY KEY, user_id INTEGER, folder_id INTEGER, title VARCHAR(200), content TEXT, note_type VARCHAR(30), todo_items JSON, max_items_rule INTEGER, is_encrypted BOOLEAN, encryption_iv VARCHAR(128), encryption_salt VARCHAR(128), is_bookmarked BOOLEAN, bookmark_color VARCHAR(30), is_global BOOLEAN, view_count INTEGER, created_at DATETIME, updated_at DATETIME)"))
        conn.execute(text("INSERT INTO notes (id, user_id, folder_id, title, content) VALUES (7, 1, 1, 'Keep me', 'precious')"))

    init_schema(old)

    insp = inspect(old)
    assert "wallpaper" in {c["name"] for c in insp.get_columns("notes")}
    assert "position" in {c["name"] for c in insp.get_columns("folders")}
    assert insp.has_table("wallpapers") and insp.has_table("view_wallpapers")
    with old.begin() as conn:
        assert conn.execute(text("SELECT title, content, wallpaper FROM notes WHERE id = 7")).one() == ("Keep me", "precious", None)
    init_schema(old)  # safe to run again


# ---------- Changes that should not count as an edit ----------

def test_touch_false_keeps_the_notes_place_in_the_list(client):
    folder = client.get("/api/folders").json()[0]["id"]
    a = client.post("/api/notes", json={"folder_id": folder, "title": "first"}).json()
    b = client.post("/api/notes", json={"folder_id": folder, "title": "second"}).json()
    assert [n["id"] for n in client.get("/api/notes").json()][:2] == [b["id"], a["id"]]

    quiet = client.put(f"/api/notes/{a['id']}?touch=false", json={"wallpaper": "night-sky", "title": "first (sealed)"})
    assert quiet.status_code == 200
    assert quiet.json()["updated_at"] == a["updated_at"]                       # timestamp untouched
    assert [n["id"] for n in client.get("/api/notes").json()][:2] == [b["id"], a["id"]]   # still second in the list

    client.put(f"/api/notes/{a['id']}", json={"title": "really edited"})       # a normal edit still moves it up
    assert client.get("/api/notes").json()[0]["id"] == a["id"]


# ---------- Folder order (drag and drop) ----------

def test_folders_can_be_reordered_and_new_folders_go_last(client):
    ids = [f["id"] for f in client.get("/api/folders").json()]
    assert len(ids) >= 3
    new = client.post("/api/folders", json={"name": "Zeta"}).json()
    assert [f["id"] for f in client.get("/api/folders").json()] == ids + [new["id"]]   # created last, shown last

    wanted = [new["id"]] + ids[::-1]
    res = client.put("/api/folders/order", json={"ids": wanted})
    assert res.status_code == 200 and [f["id"] for f in res.json()] == wanted
    assert [f["id"] for f in client.get("/api/folders").json()] == wanted            # it stuck

    later = client.post("/api/folders", json={"name": "Omega"}).json()
    assert [f["id"] for f in client.get("/api/folders").json()] == wanted + [later["id"]]


def test_folder_order_rules(client):
    ids = [f["id"] for f in client.get("/api/folders").json()]
    assert client.put("/api/folders/order", json={"ids": ids[:-1]}).status_code == 400          # must list all of them
    assert client.put("/api/folders/order", json={"ids": ids + ids[:1]}).status_code == 400     # no repeats
    assert client.put("/api/folders/order", json={"ids": ids + [999999]}).status_code == 400    # no unknown ids
    assert client.put("/api/folders/order", json={"ids": []}).status_code == 422
    bob = make_user("bobby")
    assert bob.put("/api/folders/order", json={"ids": ids}).status_code == 400                  # cannot touch someone else's
    assert [f["id"] for f in client.get("/api/folders").json()] == ids                          # nothing changed
    assert TestClient(app).put("/api/folders/order", json={"ids": ids}).status_code == 401


# ---------- Recently Deleted ----------

def folders_of(c):
    return c.get("/api/folders").json()


def mknote(c, folder_id, title="n", **extra):
    res = c.post("/api/notes", json={"folder_id": folder_id, "title": title, **extra})
    assert res.status_code == 201, res.text
    return res.json()


def ids_in(c, query=""):
    return [n["id"] for n in c.get("/api/notes" + query).json()]


def test_deleting_moves_a_note_to_recently_deleted_and_it_can_be_recovered(client):
    folder = folders_of(client)[0]["id"]
    keep, gone = mknote(client, folder, "keep"), mknote(client, folder, "gone", content="body")
    before = client.get(f"/api/notes/{gone['id']}").json()["updated_at"]

    assert client.delete(f"/api/notes/{gone['id']}").status_code == 204
    assert client.delete(f"/api/notes/{gone['id']}").status_code == 204          # pressing twice is harmless
    assert gone["id"] not in ids_in(client)
    for view in ("all", "quick", "bookmarks", "todos", "most_used"):
        assert gone["id"] not in ids_in(client, f"?smart_folder={view}")
    assert gone["id"] not in ids_in(client, f"?folder_id={folder}")
    assert ids_in(client, "?smart_folder=deleted") == [gone["id"]]
    kept = client.get(f"/api/notes/{gone['id']}").json()
    assert kept["deleted_at"] is not None and kept["content"] == "body" and kept["updated_at"] == before

    res = client.post("/api/notes/bulk", json={"ids": [gone["id"]], "action": "recover"})
    assert res.json() == {"count": 1}
    assert gone["id"] in ids_in(client) and ids_in(client, "?smart_folder=deleted") == []
    assert client.get(f"/api/notes/{gone['id']}").json()["folder_id"] == folder      # back where it came from
    assert keep["id"] in ids_in(client)


def test_notes_in_recently_deleted_are_read_only(client):
    folder = folders_of(client)[0]["id"]
    note = mknote(client, folder, "t")
    todo = mknote(client, folder, "todo", note_type="todo", todo_items=["a"], max_items_rule=5)
    client.post("/api/notes/bulk", json={"ids": [note["id"], todo["id"]], "action": "delete"})
    assert client.put(f"/api/notes/{note['id']}", json={"title": "edit"}).status_code == 409
    assert client.put(f"/api/notes/{note['id']}", json={"wallpaper": "night-sky"}).status_code == 409
    assert client.post(f"/api/notes/{todo['id']}/todos", json={"text": "b"}).status_code == 409
    assert client.delete(f"/api/notes/{todo['id']}/todos/0").status_code == 409
    for action in ("move", "bookmark", "global"):
        res = client.post("/api/notes/bulk", json={"ids": [note["id"]], "action": action, "folder_id": folder})
        assert res.status_code == 409
    assert client.get(f"/api/notes/{note['id']}").json()["title"] == "t"
    assert client.get(f"/api/notes/{note['id']}").json()["view_count"] == 0          # looking at the trash is not a "use"


def test_permanent_delete_only_from_recently_deleted(client):
    folder = folders_of(client)[0]["id"]
    n = mknote(client, folder)
    assert client.delete(f"/api/notes/{n['id']}?permanent=true").status_code == 409     # not in the trash yet
    assert client.post("/api/notes/bulk", json={"ids": [n["id"]], "action": "purge"}).status_code == 409
    client.delete(f"/api/notes/{n['id']}")
    assert client.delete(f"/api/notes/{n['id']}?permanent=true").status_code == 204
    assert client.get(f"/api/notes/{n['id']}").status_code == 404
    a, b = mknote(client, folder), mknote(client, folder)
    client.post("/api/notes/bulk", json={"ids": [a["id"], b["id"]], "action": "delete"})
    assert client.post("/api/notes/bulk", json={"ids": [a["id"], b["id"]], "action": "purge"}).json() == {"count": 2}
    assert ids_in(client, "?smart_folder=deleted") == []


def test_bulk_actions(client):
    f1, f2 = [f["id"] for f in folders_of(client)[:2]]
    a, b, c = (mknote(client, f1, t) for t in "abc")
    ids = [a["id"], b["id"]]
    order_before = ids_in(client)

    assert client.post("/api/notes/bulk", json={"ids": ids, "action": "bookmark"}).json() == {"count": 2}
    got = {n["id"]: n for n in client.get("/api/notes").json()}
    assert got[a["id"]]["is_bookmarked"] and got[b["id"]]["is_bookmarked"] and not got[c["id"]]["is_bookmarked"]
    assert got[a["id"]]["updated_at"] == a["updated_at"]                               # not counted as an edit
    assert client.post("/api/notes/bulk", json={"ids": ids, "action": "unbookmark"}).status_code == 200
    assert ids_in(client) == order_before                                               # order back to what it was

    client.post("/api/notes/bulk", json={"ids": [c["id"]], "action": "global"})
    assert ids_in(client)[0] == c["id"]                                                 # globals sit on top
    assert c["id"] in ids_in(client, f"?folder_id={f2}")                                # and show up in every folder
    client.post("/api/notes/bulk", json={"ids": [c["id"]], "action": "unglobal"})
    assert c["id"] not in ids_in(client, f"?folder_id={f2}")

    assert client.post("/api/notes/bulk", json={"ids": ids, "action": "move", "folder_id": f2}).json() == {"count": 2}
    assert set(ids_in(client, f"?folder_id={f2}")) == set(ids) and ids_in(client, f"?folder_id={f1}") == [c["id"]]
    assert client.post("/api/notes/bulk", json={"ids": ids, "action": "delete"}).json() == {"count": 2}
    assert client.post("/api/notes/bulk", json={"ids": ids, "action": "delete"}).json() == {"count": 0}   # already deleted
    assert client.post("/api/notes/bulk", json={"ids": [c["id"]], "action": "recover"}).json() == {"count": 0}  # not deleted


def test_bulk_rules_and_privacy(client):
    folder = folders_of(client)[0]["id"]
    mine = mknote(client, folder)
    bob = make_user("bobby")
    bobs_folder = folders_of(bob)[0]["id"]
    theirs = mknote(bob, bobs_folder, "private")

    assert client.post("/api/notes/bulk", json={"ids": [mine["id"], theirs["id"]], "action": "delete"}).status_code == 404
    assert client.post("/api/notes/bulk", json={"ids": [theirs["id"]], "action": "bookmark"}).status_code == 404
    assert client.post("/api/notes/bulk", json={"ids": [mine["id"]], "action": "move", "folder_id": bobs_folder}).status_code == 404
    assert client.post("/api/notes/bulk", json={"ids": [mine["id"]], "action": "move"}).status_code == 422
    assert client.post("/api/notes/bulk", json={"ids": [mine["id"]], "action": "explode"}).status_code == 422
    assert client.post("/api/notes/bulk", json={"ids": [], "action": "delete"}).status_code == 422
    assert bob.get(f"/api/notes/{theirs['id']}").json()["deleted_at"] is None            # nothing leaked through
    assert mine["id"] in ids_in(client)
    assert TestClient(app).post("/api/notes/bulk", json={"ids": [mine["id"]], "action": "delete"}).status_code == 401


def test_deleted_notes_are_not_counted_in_metrics(monkeypatch, client):
    monkeypatch.setenv("ADMIN_TOKEN", "secret")
    folder = folders_of(client)[0]["id"]
    n = mknote(client, folder)
    mknote(client, folder)
    stats = lambda: TestClient(app).get("/api/admin/stats", headers={"X-Admin-Token": "secret"}).json()["total_notes"]
    assert stats() == 2
    client.delete(f"/api/notes/{n['id']}")
    assert stats() == 1


def test_notes_are_removed_for_good_after_30_days(client):
    from datetime import timedelta
    from . import models
    folder = folders_of(client)[0]["id"]
    old, recent, live = mknote(client, folder, "old"), mknote(client, folder, "recent"), mknote(client, folder, "live")
    client.post("/api/notes/bulk", json={"ids": [old["id"], recent["id"]], "action": "delete"})
    with TestingSessionLocal() as db:
        db.get(models.Note, old["id"]).deleted_at = models.utc_now() - timedelta(days=31)
        db.get(models.Note, recent["id"]).deleted_at = models.utc_now() - timedelta(days=29)
        db.commit()
    assert ids_in(client, "?smart_folder=deleted") == [recent["id"]]                 # cleaned up when the trash is opened
    assert client.get(f"/api/notes/{old['id']}").status_code == 404
    assert live["id"] in ids_in(client)

    with TestingSessionLocal() as db:
        db.get(models.Note, recent["id"]).deleted_at = models.utc_now() - timedelta(days=45)
        db.commit()
    client.get("/api/auth/me")                                                          # ...and whenever the app is opened
    assert client.get(f"/api/notes/{recent['id']}").status_code == 404


# ---------- Deleting folders ----------

def test_deleting_a_folder_sends_its_notes_to_recently_deleted(client):
    fs = folders_of(client)
    quick = [f for f in fs if f["folder_type"] == "quick"][0]
    target = [f for f in fs if f["folder_type"] != "quick"][0]
    doomed = client.post("/api/folders", json={"name": "Doomed"}).json()
    a, b = mknote(client, doomed["id"], "a"), mknote(client, doomed["id"], "b", is_global=True)
    already = mknote(client, doomed["id"], "already gone")
    client.delete(f"/api/notes/{already['id']}")
    survivor = mknote(client, target["id"], "survivor")
    assert next(f for f in folders_of(client) if f["id"] == doomed["id"])["note_count"] == 2   # trashed notes are not counted

    assert client.delete(f"/api/folders/{doomed['id']}").status_code == 204
    assert doomed["id"] not in [f["id"] for f in folders_of(client)]
    assert set(ids_in(client, "?smart_folder=deleted")) == {a["id"], b["id"], already["id"]}   # recoverable, not lost
    assert set(ids_in(client)) == {survivor["id"]}
    client.post("/api/notes/bulk", json={"ids": [a["id"]], "action": "recover"})
    assert a["id"] in ids_in(client) and client.get(f"/api/notes/{a['id']}").json()["folder_id"] != doomed["id"]
    assert quick["id"] in [f["id"] for f in folders_of(client)]


def test_folder_delete_rules(client):
    fs = folders_of(client)
    quick = [f for f in fs if f["folder_type"] == "quick"][0]
    assert client.delete(f"/api/folders/{quick['id']}").status_code == 400                     # Quick Notes is protected
    for f in [f for f in fs if f["folder_type"] != "quick"][:-1]:
        assert client.delete(f"/api/folders/{f['id']}").status_code == 204
    last = [f for f in folders_of(client) if f["folder_type"] != "quick"][0]
    assert client.delete(f"/api/folders/{last['id']}").status_code == 204                      # only Quick Notes left...
    assert [f["folder_type"] for f in folders_of(client)] == ["quick"]
    assert client.delete(f"/api/folders/{quick['id']}").status_code == 400


def test_existing_database_gets_deleted_at_and_keeps_notes():
    old = create_engine("sqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False})
    with old.begin() as conn:
        conn.execute(text("CREATE TABLE users (id INTEGER PRIMARY KEY, username VARCHAR(30) UNIQUE, password_hash VARCHAR(255), created_at DATETIME, last_seen_at DATETIME)"))
        conn.execute(text("CREATE TABLE folders (id INTEGER PRIMARY KEY, user_id INTEGER, name VARCHAR(100), folder_type VARCHAR(30), wallpaper VARCHAR(255), created_at DATETIME)"))
        conn.execute(text("CREATE TABLE notes (id INTEGER PRIMARY KEY, user_id INTEGER, folder_id INTEGER, title VARCHAR(200), content TEXT, note_type VARCHAR(30), todo_items JSON, max_items_rule INTEGER, is_encrypted BOOLEAN, encryption_iv VARCHAR(128), encryption_salt VARCHAR(128), is_bookmarked BOOLEAN, bookmark_color VARCHAR(30), is_global BOOLEAN, view_count INTEGER, created_at DATETIME, updated_at DATETIME, wallpaper VARCHAR(64))"))
        conn.execute(text("INSERT INTO notes (id, user_id, folder_id, title) VALUES (1, 1, 1, 'Keep me')"))
    init_schema(old)
    insp = inspect(old)
    assert "deleted_at" in {c["name"] for c in insp.get_columns("notes")}
    with old.begin() as conn:
        assert conn.execute(text("SELECT title, deleted_at FROM notes")).one() == ("Keep me", None)


# ---------- Password guessing is slowed down, and changing the password ----------

def test_repeated_wrong_passwords_lock_the_login_for_a_while(client):
    c = TestClient(app)
    for _ in range(10):
        assert c.post("/api/auth/login", json={"username": "alice", "password": "wrong"}).status_code == 401
    locked = c.post("/api/auth/login", json={"username": "alice", "password": "password123"})
    assert locked.status_code == 429          # even the right password is refused while locked
    assert "Too many failed attempts" in locked.json()["detail"]
    assert int(locked.headers["Retry-After"]) > 0


def test_lockout_does_not_reveal_whether_the_username_exists():
    c = TestClient(app)
    codes = [c.post("/api/auth/login", json={"username": "nobody", "password": "x"}).status_code for _ in range(11)]
    assert codes[:10] == [401] * 10 and codes[10] == 429


def test_a_successful_login_resets_the_counter(client):
    c = TestClient(app)
    for _ in range(9):
        c.post("/api/auth/login", json={"username": "alice", "password": "wrong"})
    assert c.post("/api/auth/login", json={"username": "alice", "password": "password123"}).status_code == 200
    for _ in range(9):
        assert c.post("/api/auth/login", json={"username": "alice", "password": "wrong"}).status_code == 401


def test_lockout_ends_after_the_wait(client):
    from . import index
    c = TestClient(app)
    for _ in range(10):
        c.post("/api/auth/login", json={"username": "alice", "password": "wrong"})
    assert c.post("/api/auth/login", json={"username": "alice", "password": "password123"}).status_code == 429
    db = TestingSessionLocal()
    from .models import LoginThrottle, utc_now
    for row in db.query(LoginThrottle).all():
        row.locked_until = utc_now() - timedelta(seconds=1)
    db.commit(); db.close()
    assert c.post("/api/auth/login", json={"username": "alice", "password": "password123"}).status_code == 200


def test_one_address_cannot_lock_everyone_out_of_a_single_account():
    make_user("bob")
    attacker = TestClient(app)
    for _ in range(10):
        attacker.post("/api/auth/login", json={"username": "bob", "password": "wrong"})
    assert attacker.post("/api/auth/login", json={"username": "bob", "password": "password123"}).status_code == 429
    # a different address (simulated with the forwarded header on a "serverless" app) still gets in
    from . import index
    index.is_serverless = True
    try:
        other = TestClient(app)
        ok = other.post("/api/auth/login", json={"username": "bob", "password": "password123"}, headers={"x-forwarded-for": "203.0.113.9"})
        assert ok.status_code == 200
    finally:
        index.is_serverless = False


def _note(client, folder_id, title, content="body", **extra):
    r = client.post("/api/notes", json={"folder_id": folder_id, "title": title, "content": content, **extra})
    assert r.status_code == 201, r.text
    return r.json()


def _change(client, notes, current="password123", new="newpassword456"):
    return client.post("/api/auth/change-password", json={"current_password": current, "new_password": new, "notes": notes})


def test_change_password_swaps_login_and_reencrypted_notes_together(client):
    fid = client.get("/api/folders").json()[0]["id"]
    a, b = _note(client, fid, "A", "alpha"), _note(client, fid, "B", "beta")
    client.delete(f"/api/notes/{b['id']}")   # a trashed note must be included as well
    before = {n["id"]: n["updated_at"] for n in (client.get(f"/api/notes/{a['id']}").json(), client.get("/api/notes?smart_folder=deleted").json()[0])}
    res = _change(client, [
        {"id": a["id"], "base_updated_at": before[a["id"]], "title": "A2", "content": "alpha2", "todo_items": []},
        {"id": b["id"], "base_updated_at": before[b["id"]], "title": "B2", "content": "beta2"},
    ])
    assert res.status_code == 204, res.text
    assert client.get("/api/auth/me").status_code == 200   # this session carries on
    after = client.get(f"/api/notes/{a['id']}").json()
    assert (after["title"], after["content"]) == ("A2", "alpha2")
    assert after["updated_at"] == before[a["id"]]           # not counted as an edit
    assert client.get("/api/notes?smart_folder=deleted").json()[0]["title"] == "B2"
    fresh = TestClient(app)
    assert fresh.post("/api/auth/login", json={"username": "alice", "password": "password123"}).status_code == 401
    assert fresh.post("/api/auth/login", json={"username": "alice", "password": "newpassword456"}).status_code == 200


def test_change_password_signs_out_other_devices(client):
    other = TestClient(app)
    assert other.post("/api/auth/login", json={"username": "alice", "password": "password123"}).status_code == 200
    assert other.get("/api/folders").status_code == 200
    assert _change(client, []).status_code == 204
    assert other.get("/api/folders").status_code == 401     # its encryption key is out of date
    assert other.get("/api/auth/me").status_code == 401
    assert client.get("/api/folders").status_code == 200


def test_change_password_rules(client):
    fid = client.get("/api/folders").json()[0]["id"]
    n = _note(client, fid, "A")
    ts = client.get(f"/api/notes/{n['id']}").json()["updated_at"]
    item = {"id": n["id"], "base_updated_at": ts, "title": "X"}
    assert _change(client, [item], current="wrong-secret").status_code == 401
    assert _change(client, [item], new="password123").status_code == 400                    # same password
    assert _change(client, [item], new="short").status_code == 422
    assert _change(client, []).status_code == 409                                           # a note was left out
    assert _change(client, [item, {"id": 99999, "base_updated_at": ts}]).status_code == 409   # someone else's / unknown note
    assert _change(client, [item, item]).status_code == 422                                 # duplicate
    client.put(f"/api/notes/{n['id']}", json={"content": "edited elsewhere"})
    assert _change(client, [item]).status_code == 409                                       # note changed since it was read
    # nothing changed through all of that: old password still works, note untouched
    assert client.get(f"/api/notes/{n['id']}").json()["title"] == "A"
    assert TestClient(app).post("/api/auth/login", json={"username": "alice", "password": "password123"}).status_code == 200


def test_change_password_cannot_touch_another_accounts_notes(client):
    bob = make_user("bob")
    bfid = bob.get("/api/folders").json()[0]["id"]
    bn = _note(bob, bfid, "Bob secret")
    ts = bob.get(f"/api/notes/{bn['id']}").json()["updated_at"]
    assert _change(client, [{"id": bn["id"], "base_updated_at": ts, "title": "hacked"}]).status_code == 409
    assert bob.get(f"/api/notes/{bn['id']}").json()["title"] == "Bob secret"


def test_wrong_current_password_when_changing_counts_towards_the_lockout(client):
    for _ in range(10):
        assert _change(client, [], current="wrong-secret").status_code == 401
    assert _change(client, []).status_code == 429


def test_existing_database_gets_session_epoch_and_old_cookies_keep_working():
    old = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    with old.begin() as conn:
        conn.execute(text("CREATE TABLE users (id INTEGER PRIMARY KEY, username VARCHAR(30) NOT NULL, password_hash VARCHAR(255) NOT NULL, created_at DATETIME, last_seen_at DATETIME)"))
        conn.execute(text("INSERT INTO users (id, username, password_hash) VALUES (1, 'old', 'x')"))
    init_schema(old)
    cols = {c["name"] for c in inspect(old).get_columns("users")}
    assert "session_epoch" in cols and inspect(old).has_table("login_throttle")
    with old.begin() as conn:
        assert conn.execute(text("SELECT session_epoch FROM users WHERE id = 1")).scalar() == 0


def test_opening_a_note_does_not_count_as_an_edit(client):
    fid = client.get("/api/folders").json()[0]["id"]
    n = _note(client, fid, "A")
    first = client.get(f"/api/notes/{n['id']}").json()
    second = client.get(f"/api/notes/{n['id']}").json()
    assert second["view_count"] == first["view_count"] + 1
    assert second["updated_at"] == first["updated_at"] == n["updated_at"]


def test_an_account_cannot_hold_more_than_the_note_limit(client, monkeypatch):
    from . import index
    monkeypatch.setattr(index, "MAX_NOTES_PER_USER", 3)
    fid = client.get("/api/folders").json()[0]["id"]
    ids = [_note(client, fid, f"n{i}")["id"] for i in range(3)]
    over = client.post("/api/notes", json={"folder_id": fid, "title": "one too many", "content": "x"})
    assert over.status_code == 409 and "limit of 3 notes" in over.json()["detail"]
    # notes in Recently Deleted still count...
    client.post("/api/notes/bulk", json={"ids": ids[:1], "action": "delete"})
    assert client.post("/api/notes", json={"folder_id": fid, "title": "still full", "content": "x"}).status_code == 409
    # ...until they are deleted for good
    client.post("/api/notes/bulk", json={"ids": ids[:1], "action": "purge"})
    assert client.post("/api/notes", json={"folder_id": fid, "title": "fits now", "content": "x"}).status_code == 201


def test_the_note_limit_is_per_account(client, monkeypatch):
    from . import index
    monkeypatch.setattr(index, "MAX_NOTES_PER_USER", 1)
    fid = client.get("/api/folders").json()[0]["id"]
    _note(client, fid, "alice's only note")
    bob = make_user("bob")
    bfid = bob.get("/api/folders").json()[0]["id"]
    assert bob.post("/api/notes", json={"folder_id": bfid, "title": "bob's", "content": "x"}).status_code == 201


def test_todo_limit_can_be_changed_but_not_below_the_items_already_there(client):
    fid = client.get("/api/folders").json()[0]["id"]
    n = client.post("/api/notes", json={"folder_id": fid, "title": "T", "note_type": "todo", "todo_items": ["a", "b", "c"], "max_items_rule": 10}).json()
    assert client.put(f"/api/notes/{n['id']}", json={"max_items_rule": 25}).json()["max_items_rule"] == 25
    assert client.put(f"/api/notes/{n['id']}", json={"max_items_rule": 2}).status_code == 422
    assert client.put(f"/api/notes/{n['id']}", json={"max_items_rule": 51}).status_code == 422
    assert client.put(f"/api/notes/{n['id']}", json={"max_items_rule": 3}).status_code == 200


def test_opening_a_note_records_when_without_counting_as_an_edit(client):
    fid = client.get("/api/folders").json()[0]["id"]
    n = _note(client, fid, "Opened")
    assert n["last_opened_at"] is None
    before = client.get("/api/notes?smart_folder=all").json()[0]
    first = client.get(f"/api/notes/{n['id']}").json()
    assert first["last_opened_at"] is not None and first["view_count"] == 1
    assert first["updated_at"] == before["updated_at"]
    second = client.get(f"/api/notes/{n['id']}").json()
    assert second["last_opened_at"] >= first["last_opened_at"] and second["view_count"] == 2
    assert client.get("/api/notes?smart_folder=all").json()[0]["last_opened_at"] == second["last_opened_at"]


def test_opening_a_deleted_note_is_not_recorded(client):
    fid = client.get("/api/folders").json()[0]["id"]
    n = _note(client, fid, "Gone")
    client.post("/api/notes/bulk", json={"ids": [n["id"]], "action": "delete"})
    assert client.get(f"/api/notes/{n['id']}").json()["last_opened_at"] is None


def test_the_last_opened_column_is_added_to_an_older_database():
    old = create_engine("sqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False})
    init_schema(old)
    with old.begin() as conn:
        conn.execute(text("ALTER TABLE notes DROP COLUMN last_opened_at"))
    assert "last_opened_at" not in {c["name"] for c in inspect(old).get_columns("notes")}
    init_schema(old)
    assert "last_opened_at" in {c["name"] for c in inspect(old).get_columns("notes")}


def test_paper_layout_is_saved_validated_and_can_be_cleared(client):
    fid = client.get("/api/folders").json()[0]["id"]
    n = _note(client, fid, "Essay")
    assert n["layout"] is None
    good = '{"paper": true, "font": "times", "size": 12, "spacing": 2, "page": "letter"}'
    saved = client.put(f"/api/notes/{n['id']}", json={"layout": good}).json()
    assert json.loads(saved["layout"]) == {"paper": True, "font": "times", "size": 12, "spacing": 2, "page": "letter"}
    assert client.get(f"/api/notes/{n['id']}").json()["layout"] == saved["layout"]
    for bad in ['not json', '[1]', '{"paper": "yes"}', '{"font": "comic"}', '{"size": 99}', '{"size": 12.5}', '{"spacing": 3}', '{"page": "legal"}', '{"color": "red"}', '{"spacing": true}']:
        assert client.put(f"/api/notes/{n['id']}", json={"layout": bad}).status_code == 422, bad
    assert client.get(f"/api/notes/{n['id']}").json()["layout"] == saved["layout"]   # refused changes left it alone
    cleared = client.put(f"/api/notes/{n['id']}", json={"layout": None}).json()
    assert cleared["layout"] is None


def test_layout_can_be_set_when_a_note_is_made_and_toggling_it_is_quiet(client):
    fid = client.get("/api/folders").json()[0]["id"]
    made = client.post("/api/notes", json={"folder_id": fid, "title": "P", "content": "x", "layout": '{"paper":true,"page":"a4"}'}).json()
    assert json.loads(made["layout"]) == {"paper": True, "page": "a4"}
    before = client.get("/api/notes?smart_folder=all").json()[0]["updated_at"]
    after = client.put(f"/api/notes/{made['id']}?touch=false", json={"layout": '{"paper":false}'}).json()["updated_at"]
    assert after == before
    assert client.post("/api/notes", json={"folder_id": fid, "title": "bad", "layout": '{"size": 1}'}).status_code == 422


def test_the_layout_column_is_added_to_an_older_database():
    old = create_engine("sqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False})
    init_schema(old)
    with old.begin() as conn:
        conn.execute(text("ALTER TABLE notes DROP COLUMN layout"))
    assert "layout" not in {c["name"] for c in inspect(old).get_columns("notes")}
    init_schema(old)
    assert "layout" in {c["name"] for c in inspect(old).get_columns("notes")}


def test_the_home_screen_manifest_and_icons_are_served(client):
    r = client.get("/manifest.webmanifest")
    assert r.status_code == 200
    assert r.headers["content-type"].startswith("application/manifest+json")
    m = r.json()
    assert m["display"] == "standalone" and m["start_url"] == "/" and m["short_name"] == "Notes"
    assert {i["purpose"] for i in m["icons"]} == {"any", "maskable"}
    for icon in m["icons"]:
        got = client.get(icon["src"])
        assert got.status_code == 200 and got.headers["content-type"] == "image/png"
        assert got.content[:8] == b"\x89PNG\r\n\x1a\n"
    assert client.get("/icons/apple-touch-icon.png").status_code == 200
    assert client.get("/favicon.ico").status_code == 200


def test_only_the_listed_icons_can_be_fetched(client):
    for name in ["../index.html", "..%2Findex.html", "secret.png", "icon-512.png/../../x"]:
        assert client.get("/icons/" + name).status_code in (404, 307, 308)
    assert client.get("/icons/index.html").status_code == 404


def test_the_page_links_the_manifest_and_icon(client):
    html = client.get("/").text
    assert 'rel="manifest"' in html and "apple-touch-icon" in html and "viewport-fit=cover" in html
    assert 'name="apple-mobile-web-app-capable"' in html


def test_the_manifest_and_icons_also_work_through_the_vercel_rewrite(client):
    assert client.get("/api/index?__path=/manifest.webmanifest").json()["short_name"] == "Notes"
    r = client.get("/api/index?__path=/icons/icon-192.png")
    assert r.status_code == 200 and r.content[:4] == b"\x89PNG"
