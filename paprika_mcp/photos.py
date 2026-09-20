"""Helpers for attaching a JPEG or PNG to a recipe.

Paprika stores a recipe photo as a file named in the recipe's `photo` field,
with `photo_hash` set to the uppercase SHA256 of the bytes. The bytes go up in
a `photo_upload` multipart field next to the gzipped recipe JSON.
"""

from __future__ import annotations

import base64
import hashlib
import uuid
from dataclasses import dataclass

# Declared MIME type (or a lazy short form) -> file extension.
PHOTO_MIME_TYPES = {
    "image/jpeg": "jpg",
    "image/jpg": "jpg",
    "jpeg": "jpg",
    "jpg": "jpg",
    "image/png": "png",
    "png": "png",
}

_EXTENSION_TO_MIME = {"jpg": "image/jpeg", "png": "image/png"}


@dataclass(frozen=True)
class Photo:
    """Image bytes plus the filename and MIME type Paprika will see."""

    data: bytes
    filename: str
    mime_type: str

    @property
    def sha256(self) -> str:
        """Uppercase SHA256 hex, the form Paprika uses for `photo_hash`."""
        return hashlib.sha256(self.data).hexdigest().upper()

    @classmethod
    def from_bytes(cls, data: bytes, extension: str) -> "Photo":
        """Wrap raw bytes with a fresh UUID filename for the given extension."""
        return cls(
            data=data,
            filename=f"{str(uuid.uuid4()).upper()}.{extension}",
            mime_type=_EXTENSION_TO_MIME[extension],
        )


def sniff_photo_type(data: bytes) -> str | None:
    """Return "jpg" or "png" from the magic bytes, or None for anything else."""
    if data[:3] == b"\xff\xd8\xff":
        return "jpg"
    if data[:8] == b"\x89PNG\r\n\x1a\n":
        return "png"
    return None


def decode_photo_base64(photo_base64: str, mime_type: str | None) -> Photo:
    """Decode a base64 image an agent passed inline.

    Accepts a bare base64 string or a `data:image/...;base64,` URL. The
    declared MIME type must be JPEG or PNG and must match the actual bytes.
    Raises ValueError otherwise.
    """
    if not photo_base64 or not isinstance(photo_base64, str):
        raise ValueError("photo_base64 must be a non-empty base64 string")

    key = (mime_type or "").strip().lower()
    if key not in PHOTO_MIME_TYPES:
        raise ValueError(f"unsupported photo type {mime_type!r}; use image/jpeg or image/png")
    extension = PHOTO_MIME_TYPES[key]

    payload = photo_base64.strip()
    if payload.startswith("data:"):
        payload = payload.split(",", 1)[-1]
    try:
        data = base64.b64decode(payload, validate=True)
    except Exception as exc:
        raise ValueError(f"photo_base64 is not valid base64: {exc}") from exc
    if not data:
        raise ValueError("photo_base64 decoded to zero bytes")

    actual = sniff_photo_type(data)
    if actual != extension:
        raise ValueError(
            f"photo was declared {_EXTENSION_TO_MIME[extension]} but the bytes are "
            f"{'not a JPEG or PNG' if actual is None else _EXTENSION_TO_MIME[actual]}"
        )
    return Photo.from_bytes(data, extension)


def attach_photo(recipe: dict, photo: Photo) -> None:
    """Point the recipe's photo fields at `photo`.

    The caller still has to recompute the recipe `hash` and send the bytes as
    the `photo_upload` multipart field, otherwise Paprika keeps the old photo.
    """
    recipe["photo"] = photo.filename
    recipe["photo_hash"] = photo.sha256
    recipe["photo_large"] = photo.filename
    recipe["photo_url"] = None
