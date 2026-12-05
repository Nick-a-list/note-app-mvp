import json
from datetime import datetime
from typing import List, Optional
from pydantic import BaseModel, Field, field_validator, model_validator

# A wallpaper is one of the built-in presets, or one of the user's uploads written as custom:<id>.
WALLPAPER_PATTERN = r"^(default-paper|warm-grid|minimal-dots|pastel-clouds|lavender-dream|night-sky|custom:[0-9]{1,9})$"


# Paper format settings for a note, kept as a small JSON string: {"paper": true, "font": "times", "size": 12, "spacing": 2, "page": "letter"}
LAYOUT_RULES = {
    "paper": lambda v: isinstance(v, bool),
    "font": lambda v: v in ("times", "arial"),
    "size": lambda v: isinstance(v, int) and not isinstance(v, bool) and 8 <= v <= 18,
    "spacing": lambda v: v in (1, 1.5, 2) and not isinstance(v, bool),
    "page": lambda v: v in ("letter", "a4"),
}


def clean_layout(value: Optional[str]) -> Optional[str]:
    """Accept only known settings with known values; empty means 'no layout' (a normal note)."""
    if value is None or value == "":
        return None
    try:
        data = json.loads(value)
    except ValueError:
        raise ValueError("layout must be JSON")
    if not isinstance(data, dict):
        raise ValueError("layout must be an object")
    for key, val in data.items():
        if key not in LAYOUT_RULES or not LAYOUT_RULES[key](val):
            raise ValueError(f"layout setting {key!r} is not allowed")
    return json.dumps(data, sort_keys=True, separators=(",", ":")) if data else None


# --- Auth Schemas ---
class RegisterRequest(BaseModel):
    username: str = Field(..., min_length=3, max_length=30, pattern=r"^[A-Za-z0-9_]+$")
    password: str = Field(..., min_length=8, max_length=128)


class LoginRequest(BaseModel):
    username: str = Field(..., min_length=1, max_length=30)
    password: str = Field(..., min_length=1, max_length=128)


class UpgradeRequest(BaseModel):
    """Used once per old account: swap the plain-password login for the new browser-derived login secret."""
    old_password: str = Field(..., min_length=1, max_length=128)
    new_password: str = Field(..., min_length=8, max_length=128)


class ReencryptedNote(BaseModel):
    """One note, re-encrypted in the browser with the key made from the new password."""
    id: int
    base_updated_at: datetime   # the version the browser started from; refused if the note has changed since
    title: Optional[str] = Field(None, max_length=3000)
    content: Optional[str] = None
    todo_items: Optional[List[str]] = None


class ChangePasswordRequest(BaseModel):
    current_password: str = Field(..., min_length=1, max_length=128)   # login secrets made in the browser
    new_password: str = Field(..., min_length=8, max_length=128)
    notes: List[ReencryptedNote] = Field(..., max_length=20000)        # every note the account has, trashed ones too


class UserResponse(BaseModel):
    id: int
    username: str
    created_at: datetime

    model_config = {"from_attributes": True}


# --- Folder Schemas ---
class FolderBase(BaseModel):
    name: str = Field(..., min_length=1, max_length=100)
    folder_type: str = Field(default="regular", pattern="^(regular|todo|quick)$")
    wallpaper: str = Field(default="default-paper", max_length=255)


class FolderCreate(FolderBase):
    wallpaper: str = Field(default="default-paper", pattern=WALLPAPER_PATTERN)


class FolderOrder(BaseModel):
    ids: List[int] = Field(..., min_length=1, max_length=500)  # folder ids, in the order they should appear


class FolderUpdate(BaseModel):
    name: Optional[str] = Field(None, min_length=1, max_length=100)
    wallpaper: Optional[str] = Field(None, pattern=WALLPAPER_PATTERN)


class FolderResponse(FolderBase):
    id: int
    position: int = 0
    note_count: int = 0  # live notes whose home is this folder (only filled in by the folder list)
    created_at: datetime

    model_config = {"from_attributes": True}


# --- Note Schemas ---
class NoteBase(BaseModel):
    folder_id: int
    title: str = Field(default="Untitled Note", max_length=3000)
    content: str = Field(default="")
    note_type: str = Field(default="regular", pattern="^(regular|todo)$")
    wallpaper: Optional[str] = Field(None, max_length=64)
    layout: Optional[str] = Field(None, max_length=200)
    todo_items: List[str] = Field(default_factory=list)
    max_items_rule: int = Field(default=10, ge=1, le=50)
    is_encrypted: bool = False
    encryption_iv: Optional[str] = None
    encryption_salt: Optional[str] = None
    is_bookmarked: bool = False
    bookmark_color: Optional[str] = None
    is_global: bool = False

    @model_validator(mode="after")
    def check_todo_limit(self):
        if self.note_type == "todo" and len(self.todo_items) > self.max_items_rule:
            raise ValueError(
                f"Todo list exceeds the rule limit of {self.max_items_rule} items."
            )
        return self


class NoteCreate(NoteBase):
    wallpaper: Optional[str] = Field(None, pattern=WALLPAPER_PATTERN)

    @field_validator("layout")
    @classmethod
    def _layout(cls, v):
        return clean_layout(v)


class NoteUpdate(BaseModel):
    folder_id: Optional[int] = None
    title: Optional[str] = Field(None, max_length=3000)
    content: Optional[str] = None
    wallpaper: Optional[str] = Field(None, pattern=WALLPAPER_PATTERN)  # null = use the folder's
    layout: Optional[str] = Field(None, max_length=200)  # paper format settings; null = a normal note
    note_type: Optional[str] = Field(None, pattern="^(regular|todo)$")
    todo_items: Optional[List[str]] = None
    max_items_rule: Optional[int] = Field(None, ge=1, le=50)
    is_encrypted: Optional[bool] = None
    encryption_iv: Optional[str] = None
    encryption_salt: Optional[str] = None
    is_bookmarked: Optional[bool] = None
    bookmark_color: Optional[str] = None
    is_global: Optional[bool] = None

    @field_validator("layout")
    @classmethod
    def _layout(cls, v):
        return clean_layout(v)


class TodoItemAdd(BaseModel):
    text: str = Field(..., min_length=1, max_length=3000)  # the browser encrypts the text, which makes it longer


class NoteResponse(NoteBase):
    id: int
    view_count: int
    last_opened_at: Optional[datetime] = None
    deleted_at: Optional[datetime] = None
    created_at: datetime
    updated_at: datetime

    model_config = {"from_attributes": True}


class NoteBulk(BaseModel):
    """One action applied to several notes at once (also used for a single note)."""
    ids: List[int] = Field(..., min_length=1, max_length=1000)
    action: str = Field(..., pattern="^(move|bookmark|unbookmark|global|unglobal|delete|recover|purge)$")
    folder_id: Optional[int] = None  # only for "move"


# --- Wallpaper Schemas ---
class WallpaperResponse(BaseModel):
    id: int
    name: str
    created_at: datetime

    model_config = {"from_attributes": True}


class ViewWallpaperSet(BaseModel):
    wallpaper: str = Field(..., pattern=WALLPAPER_PATTERN)
