"""Load images from a URL, base64 text or a file and turn them into Paprika-ready JPEGs."""

import base64
import binascii
import io
import ipaddress
import socket
from pathlib import Path
from urllib.parse import urlparse

import httpx
from PIL import Image, ImageOps, UnidentifiedImageError

MAX_IMAGE_BYTES = 20 * 1024 * 1024
MAX_DIMENSION = 2048
JPEG_QUALITY = 88
THUMBNAIL_SIZE = 280


def _check_public_host(url: str) -> None:
    """Refuse URLs that are not http(s) or that resolve to a private address."""
    parsed = urlparse(url)
    if parsed.scheme not in ("http", "https") or not parsed.hostname:
        raise ValueError("image_url must be an http or https URL")
    try:
        infos = socket.getaddrinfo(parsed.hostname, parsed.port or None)
    except socket.gaierror as exc:
        raise ValueError(f"could not resolve image_url host {parsed.hostname!r}") from exc
    for info in infos:
        address = ipaddress.ip_address(info[4][0])
        if not address.is_global:
            raise ValueError("image_url must point to a public internet address")


def download_image(url: str) -> bytes:
    """Download an image, following redirects only to public hosts."""
    for _ in range(5):
        _check_public_host(url)
        with httpx.stream("GET", url, timeout=30, follow_redirects=False,
                          headers={"User-Agent": "paprika-mcp"}) as response:
            if response.is_redirect:
                url = str(response.url.join(response.headers["location"]))
                continue
            response.raise_for_status()
            data = bytearray()
            for chunk in response.iter_bytes():
                data.extend(chunk)
                if len(data) > MAX_IMAGE_BYTES:
                    raise ValueError("image is larger than 20 MB")
            return bytes(data)
    raise ValueError("image_url redirected too many times")


def decode_base64_image(text: str) -> bytes:
    """Decode base64 image data, accepting an optional data: URL prefix."""
    if text.startswith("data:"):
        text = text.split(",", 1)[-1]
    try:
        data = base64.b64decode("".join(text.split()), validate=True)
    except (binascii.Error, ValueError) as exc:
        raise ValueError("image_base64 is not valid base64") from exc
    if len(data) > MAX_IMAGE_BYTES:
        raise ValueError("image is larger than 20 MB")
    return data


def load_image(
    image_url: str | None = None,
    image_base64: str | None = None,
    file_path: str | None = None,
) -> bytes:
    """Return raw image bytes from exactly one source."""
    sources = [s for s in (image_url, image_base64, file_path) if s]
    if len(sources) != 1:
        raise ValueError("give exactly one image source")
    if image_url:
        return download_image(image_url)
    if image_base64:
        return decode_base64_image(image_base64)
    path = Path(file_path).expanduser()  # type: ignore[arg-type]
    if path.stat().st_size > MAX_IMAGE_BYTES:
        raise ValueError("image is larger than 20 MB")
    return path.read_bytes()


def _open_rgb(data: bytes) -> Image.Image:
    try:
        image = Image.open(io.BytesIO(data))
        image.load()
    except (UnidentifiedImageError, OSError) as exc:
        raise ValueError("the data is not a readable image") from exc
    image = ImageOps.exif_transpose(image)
    if image.mode != "RGB":
        rgba = image.convert("RGBA")
        image = Image.new("RGB", rgba.size, (255, 255, 255))
        image.paste(rgba, mask=rgba.getchannel("A"))
    return image


def _encode(image: Image.Image) -> bytes:
    out = io.BytesIO()
    image.save(out, "JPEG", quality=JPEG_QUALITY, optimize=True)
    return out.getvalue()


def to_jpeg(data: bytes) -> bytes:
    """Re-encode any Pillow-readable image as an upright RGB JPEG, at most 2048px a side."""
    image = _open_rgb(data)
    image.thumbnail((MAX_DIMENSION, MAX_DIMENSION))
    return _encode(image)


def to_thumbnail(data: bytes) -> bytes:
    """Center-crop an image to the 280px square JPEG Paprika uses for a recipe's ``photo``."""
    image = ImageOps.fit(_open_rgb(data), (THUMBNAIL_SIZE, THUMBNAIL_SIZE), Image.Resampling.LANCZOS)
    return _encode(image)
