"""Display names and avatars. Presentation only: never part of the persona or the prompt."""

import io
import unicodedata

from PIL import Image, ImageOps, UnidentifiedImageError
from pydantic import BaseModel, ConfigDict, Field, field_validator

from .privacy import sensitive

SCHEMA = """
CREATE TABLE IF NOT EXISTS profiles (
    role TEXT PRIMARY KEY CHECK(role IN ('assistant','user')),
    name TEXT,
    avatar BLOB,
    avatar_version INTEGER NOT NULL DEFAULT 0,
    avatar_size INTEGER,
    updated_at TEXT
);
INSERT OR IGNORE INTO profiles(role) VALUES ('assistant'),('user');
"""
COLUMNS = [("deployment", "profile_revision", "INTEGER NOT NULL DEFAULT 0")]

ROLES = ("assistant", "user")
DEFAULT_NAMES = {"assistant": "Cynthia", "user": None}
IMAGE_TYPES = {"image/jpeg": "JPEG", "image/png": "PNG", "image/webp": "WEBP"}
MAX_UPLOAD = 4 * 1024 * 1024
MAX_PIXELS = 40_000_000
MIN_SIDE, MAX_SIDE, OUTPUT_SIDE = 64, 8192, 512
_NOW = "strftime('%Y-%m-%dT%H:%M:%fZ','now')"


class ProfileChanged(Exception):
    pass


class InvalidImage(ValueError):
    pass


class NameChange(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    name: str | None = Field(max_length=256)

    @field_validator("name")
    @classmethod
    def valid_name(cls, value):
        if value is None:
            return None
        value = value.strip()
        if (not 1 <= len(value) <= 32 or sensitive(value)
                or any(unicodedata.category(c) in ("Cc", "Cf", "Zl", "Zp") for c in value)):
            raise ValueError("Invalid display name")
        return value


class Update(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    revision: int = Field(ge=0, lt=2**63 - 1)
    assistant: NameChange | None = None
    user: NameChange | None = None


def view(db) -> dict:
    result = {"revision": db.execute("SELECT profile_revision FROM deployment").fetchone()[0]}
    for row in db.execute("""SELECT role,name,avatar_version,avatar_size,length(avatar) AS bytes,updated_at
                             FROM profiles ORDER BY role"""):
        role = row["role"]
        avatar = None
        if row["bytes"]:
            version = row["avatar_version"]
            avatar = {"version": version, "url": f"/v1/profile/{role}/avatar?v={version}",
                      "mime": "image/jpeg", "size": row["avatar_size"], "bytes": row["bytes"],
                      "updated_at": row["updated_at"]}
        name = row["name"]
        result[role] = {"name": name if name is not None else DEFAULT_NAMES[role],
                        "is_default": name is None, "avatar": avatar}
    return result


def update(db, body: Update) -> dict:
    current = db.execute("SELECT profile_revision FROM deployment").fetchone()[0]
    if body.revision != current:
        raise ProfileChanged
    changed = False
    for role in ROLES:
        change = getattr(body, role)
        if change is None:
            continue
        changed |= bool(db.execute(
            f"UPDATE profiles SET name=?,updated_at={_NOW} WHERE role=? AND name IS NOT ?",
            (change.name, role, change.name)).rowcount)
    if changed:
        db.execute("UPDATE deployment SET profile_revision=profile_revision+1")
    return view(db)


def set_avatar(db, role: str, jpeg: bytes | None, size: int | None = None) -> tuple[dict, bool]:
    if jpeg is None:
        changed = db.execute(
            f"""UPDATE profiles SET avatar=NULL,avatar_size=NULL,avatar_version=avatar_version+1,
                updated_at={_NOW} WHERE role=? AND avatar IS NOT NULL""", (role,)).rowcount
    else:
        changed = db.execute(
            f"""UPDATE profiles SET avatar=?,avatar_size=?,avatar_version=avatar_version+1,
                updated_at={_NOW} WHERE role=?""", (jpeg, size, role)).rowcount
    if changed:
        db.execute("UPDATE deployment SET profile_revision=profile_revision+1")
    return view(db), bool(changed)


def avatar(db, role: str) -> tuple[bytes, int] | None:
    row = db.execute("SELECT avatar,avatar_version FROM profiles WHERE role=?", (role,)).fetchone()
    return (row[0], row[1]) if row and row[0] else None


def normalize_avatar(raw: bytes, mime: str) -> tuple[bytes, int]:
    """Decode one declared format, drop all metadata, crop to a centred square, re-encode."""
    expected = IMAGE_TYPES[mime]
    try:
        with Image.open(io.BytesIO(raw), formats=[expected]) as image:
            width, height = image.size
            if (not MIN_SIDE <= min(width, height) or max(width, height) > MAX_SIDE
                    or width * height > MAX_PIXELS):
                raise InvalidImage("Unsupported dimensions")
            image.seek(0)
            image.load()
            image = ImageOps.exif_transpose(image)
            if image.mode in ("RGBA", "LA", "P", "PA"):
                image = image.convert("RGBA")
                flat = Image.new("RGB", image.size, "white")
                flat.paste(image, mask=image.getchannel("A"))
                image = flat
            else:
                image = image.convert("RGB")
            side = min(image.size)
            left, top = (image.width - side) // 2, (image.height - side) // 2
            image = image.crop((left, top, left + side, top + side))
            if side > OUTPUT_SIDE:
                image = image.resize((OUTPUT_SIDE, OUTPUT_SIDE), Image.Resampling.LANCZOS)
            out = io.BytesIO()
            # A new image carries no EXIF, ICC or XMP unless passed explicitly.
            image.save(out, "JPEG", quality=85, progressive=True, optimize=True)
            return out.getvalue(), image.width
    except InvalidImage:
        raise
    except (UnidentifiedImageError, Image.DecompressionBombError, OSError, SyntaxError,
            ValueError, EOFError) as exc:
        raise InvalidImage("Bad image") from exc
