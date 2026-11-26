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
