import base64

import pytest

from paprika_mcp.photos import Photo, attach_photo, decode_photo_base64, sniff_photo_type

from .conftest import JPEG_BYTES, PNG_BYTES


def test_sniff_photo_type():
    assert sniff_photo_type(PNG_BYTES) == "png"
    assert sniff_photo_type(JPEG_BYTES) == "jpg"
    assert sniff_photo_type(b"GIF89a....") is None
    assert sniff_photo_type(b"") is None


def test_decode_png():
    photo = decode_photo_base64(base64.b64encode(PNG_BYTES).decode(), "image/png")
    assert photo.data == PNG_BYTES
    assert photo.mime_type == "image/png"
    assert photo.filename.endswith(".png")


def test_decode_jpeg_short_form_and_data_url():
    payload = "data:image/jpeg;base64," + base64.b64encode(JPEG_BYTES).decode()
    photo = decode_photo_base64(payload, "jpeg")
    assert photo.data == JPEG_BYTES
    assert photo.mime_type == "image/jpeg"
    assert photo.filename.endswith(".jpg")


@pytest.mark.parametrize(
    "payload, mime, message",
    [
        (base64.b64encode(PNG_BYTES).decode(), "image/gif", "unsupported photo type"),
        ("not base64!!", "image/png", "not valid base64"),
        (base64.b64encode(PNG_BYTES).decode(), "image/jpeg", "declared image/jpeg"),
        (base64.b64encode(b"plain text").decode(), "image/png", "not a JPEG or PNG"),
        ("", "image/png", "non-empty"),
    ],
)
def test_decode_rejects(payload, mime, message):
    with pytest.raises(ValueError, match=message):
        decode_photo_base64(payload, mime)


def test_attach_photo_sets_paprika_fields():
    recipe = {"photo": "old.png", "photo_hash": "OLD", "photo_large": "old.png", "photo_url": "http://x"}
    photo = Photo.from_bytes(PNG_BYTES, "png")
    attach_photo(recipe, photo)
    assert recipe["photo"] == photo.filename
    assert recipe["photo_large"] == photo.filename
    assert recipe["photo_url"] is None
    assert recipe["photo_hash"] == photo.sha256
    assert recipe["photo_hash"] == recipe["photo_hash"].upper()
    assert len(recipe["photo_hash"]) == 64


def test_fetch_photo_downloads_and_sniffs(client, fake):
    fake.images["https://example.com/pic"] = (200, JPEG_BYTES, "application/octet-stream")
    photo = client.fetch_photo("https://example.com/pic")
    assert photo.data == JPEG_BYTES
    assert photo.mime_type == "image/jpeg"
    request = fake.requests[-1]
    assert "paprika-mcp" in request.headers["user-agent"]
    assert request.headers["accept"].startswith("image/jpeg")


@pytest.mark.parametrize(
    "url, setup, message",
    [
        ("file:///etc/passwd", None, "http"),
        ("https://example.com/missing", (404, b"", "text/plain"), "HTTP 404"),
        ("https://example.com/page", (200, b"<html>hi</html>", "text/html"), "not a JPEG or PNG"),
    ],
)
def test_fetch_photo_rejects(client, fake, url, setup, message):
    if setup:
        fake.images[url] = setup
    with pytest.raises(ValueError, match=message):
        client.fetch_photo(url)


def test_fetch_photo_size_limit(client, fake):
    fake.images["https://example.com/big.png"] = (200, PNG_BYTES, "image/png")
    with pytest.raises(ValueError, match="larger than"):
        client.fetch_photo("https://example.com/big.png", max_bytes=10)
