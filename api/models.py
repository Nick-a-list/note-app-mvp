from datetime import datetime, timezone
from sqlalchemy import Boolean, Column, DateTime, ForeignKey, Integer, JSON, LargeBinary, String, Text, UniqueConstraint
from sqlalchemy.orm import relationship

try:
    from .database import Base
except ImportError:
    from database import Base


def utc_now():
    return datetime.now(timezone.utc)


class User(Base):
    __tablename__ = "users"

    id = Column(Integer, primary_key=True, index=True)
    username = Column(String(30), nullable=False, unique=True, index=True)  # stored lowercase
    password_hash = Column(String(255), nullable=False)
    created_at = Column(DateTime(timezone=True), default=utc_now, nullable=False)
    last_seen_at = Column(DateTime(timezone=True), nullable=True)  # powers "active users" metrics
    # Goes up by one whenever the password changes. Every login cookie carries the number it was issued with,
    # so changing the password signs out all other devices (they still hold the old encryption key).
    session_epoch = Column(Integer, default=0, nullable=False, server_default="0")


class LoginThrottle(Base):
    """Counts failed log-ins so guessing a password gets slower and then stops. Kept in the database because
    the app runs as short-lived serverless functions that can't remember anything between requests."""
    __tablename__ = "login_throttle"

    key = Column(String(120), primary_key=True)          # e.g. "pair:<ip>:<username>"
    fails = Column(Integer, default=0, nullable=False)
    window_start = Column(DateTime(timezone=True), nullable=False)
    locked_until = Column(DateTime(timezone=True), nullable=True)


class Folder(Base):
    __tablename__ = "folders"
    __table_args__ = (UniqueConstraint("user_id", "name", name="uq_folder_user_name"),)

    id = Column(Integer, primary_key=True, index=True)
    user_id = Column(Integer, ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True)
    name = Column(String(100), nullable=False)
    folder_type = Column(String(30), default="regular", nullable=False)  # "regular", "todo", "quick"
    wallpaper = Column(String(255), default="default-paper", nullable=False)
    # Place in the sidebar list (lowest first). Ties fall back to creation order, so older accounts keep their current order.
    position = Column(Integer, default=0, nullable=False, server_default="0")
    created_at = Column(DateTime(timezone=True), default=utc_now)

    notes = relationship("Note", back_populates="folder", cascade="all, delete-orphan")


class Note(Base):
    __tablename__ = "notes"

    id = Column(Integer, primary_key=True, index=True)
    user_id = Column(Integer, ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True)
    folder_id = Column(Integer, ForeignKey("folders.id", ondelete="CASCADE"), nullable=False)
    # Holds the encrypted title (the browser encrypts it), which is longer than the plain text, so no 200-character cap.
    title = Column(Text, nullable=False, default="Untitled Note")

    # Stores plaintext or client-side AES-GCM encrypted ciphertext
    content = Column(Text, default="", nullable=False)
    note_type = Column(String(30), default="regular", nullable=False)  # "regular" or "todo"

    # Todo list items and configurable rule constraint (defaults to max 10 items)
    todo_items = Column(JSON, default=list, nullable=False)
    max_items_rule = Column(Integer, default=10, nullable=False)

    # Client-side encryption metadata (key stays strictly on client)
    is_encrypted = Column(Boolean, default=False, nullable=False)
    encryption_iv = Column(String(128), nullable=True)
    encryption_salt = Column(String(128), nullable=True)

    # Organization: Bookmarks, Global priority, and Most Used counter
    is_bookmarked = Column(Boolean, default=False, nullable=False)
    bookmark_color = Column(String(30), nullable=True)  # e.g., "red", "yellow", "blue", "green"
    is_global = Column(Boolean, default=False, nullable=False)
    view_count = Column(Integer, default=0, nullable=False)
    last_opened_at = Column(DateTime(timezone=True), nullable=True)   # when the note was last opened; NULL if never

    # Wallpaper for just this note: a preset name or "custom:<id>". NULL means "use the wallpaper of whatever folder it is viewed in".
    wallpaper = Column(String(64), nullable=True)

    # Paper format (page size, font, spacing) as a small JSON string; NULL means a normal note.
    layout = Column(String(200), nullable=True)

    # Set when the note is moved to Recently Deleted. NULL means a normal note. Removed for good after 30 days.
    deleted_at = Column(DateTime(timezone=True), nullable=True)

    created_at = Column(DateTime(timezone=True), default=utc_now)
    updated_at = Column(DateTime(timezone=True), default=utc_now, onupdate=utc_now)

    folder = relationship("Folder", back_populates="notes")


class Wallpaper(Base):
    """An image a user uploaded to use as a wallpaper. The browser shrinks it to a JPEG before uploading."""
    __tablename__ = "wallpapers"

    id = Column(Integer, primary_key=True, index=True)
    user_id = Column(Integer, ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True)
    name = Column(String(60), nullable=False)
    data = Column(LargeBinary, nullable=False)
    created_at = Column(DateTime(timezone=True), default=utc_now)


class ViewWallpaper(Base):
    """Wallpaper for a built-in view (All Notes, Quick Notes, ...), which has no folder row of its own."""
    __tablename__ = "view_wallpapers"

    user_id = Column(Integer, ForeignKey("users.id", ondelete="CASCADE"), primary_key=True)
    view_key = Column(String(20), primary_key=True)
    wallpaper = Column(String(64), nullable=False)
