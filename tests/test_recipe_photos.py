import base64
import gzip
import hashlib
import io
import json
import unittest
from unittest.mock import patch

import httpx
from PIL import Image

from paprika_mcp import photos
from paprika_mcp.client import PaprikaClient


def _png(size=(40, 30), mode="RGBA") -> bytes:
    out = io.BytesIO()
    Image.new(mode, size, (10, 20, 30, 128) if mode == "RGBA" else (10, 20, 30)).save(out, "PNG")
    return out.getvalue()


class RecipePhotoTests(unittest.TestCase):
    def test_uploads_jpeg_with_recipe_record(self):
        original = {"uid": "R1", "name": "Soup", "photo": "OLD.jpg", "photo_hash": "OLD",
                    "photo_url": "http://old", "hash": "old-hash", "ingredients": "carrots"}
        calls = []

        def request(method, url, **kwargs):
            calls.append((method, url, kwargs))
            body = {"result": original} if method == "GET" else {"result": True}
            return httpx.Response(200, json=body, request=httpx.Request(method, url))

        client = PaprikaClient(token="token")
        with patch("paprika_mcp.client.httpx.request", side_effect=request):
            result = client.set_recipe_photo("R1", _png())

        self.assertEqual([c[0] for c in calls], ["GET", "POST"])
        _, url, kwargs = calls[1]
        self.assertEqual(url, "https://www.paprikaapp.com/api/v2/sync/recipe/R1/")
        recipe = json.loads(gzip.decompress(kwargs["files"]["data"][1]))
        filename, jpeg, content_type = kwargs["files"]["photo_upload"]
        self.assertEqual(content_type, "image/jpeg")
        self.assertEqual(jpeg[:3], b"\xff\xd8\xff")
        self.assertEqual(recipe["photo"], filename)
        self.assertTrue(filename.endswith(".jpg"))
        self.assertEqual(recipe["photo_hash"], hashlib.sha256(jpeg).hexdigest().upper())
        self.assertNotIn("photo_url", recipe)
        self.assertEqual(recipe["ingredients"], "carrots")
        self.assertNotEqual(recipe["hash"], "old-hash")
        self.assertEqual(result["photo"], filename)

    def test_to_jpeg_downscales_large_images(self):
        big = _png(size=(4000, 1000), mode="RGB")
        image = Image.open(io.BytesIO(photos.to_jpeg(big)))
        self.assertEqual(image.format, "JPEG")
        self.assertEqual(image.size, (2048, 512))

    def test_rejects_non_images(self):
        with self.assertRaises(ValueError):
            photos.to_jpeg(b"not an image")

    def test_load_image_sources(self):
        data = _png()
        encoded = base64.b64encode(data).decode()
        self.assertEqual(photos.load_image(image_base64=encoded), data)
        self.assertEqual(photos.load_image(image_base64=f"data:image/png;base64,{encoded}"), data)
        with self.assertRaises(ValueError):
            photos.load_image()
        with self.assertRaises(ValueError):
            photos.load_image(image_url="https://example.com/a.jpg", image_base64=encoded)

    def test_refuses_private_and_non_http_urls(self):
        for url in ("file:///etc/passwd", "http://127.0.0.1/a.jpg", "http://169.254.169.254/latest"):
            with self.assertRaises(ValueError):
                photos.download_image(url)


if __name__ == "__main__":
    unittest.main()
