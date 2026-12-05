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
    def test_adds_gallery_photo_and_square_thumbnail(self):
        original = {"uid": "R1", "name": "Soup", "photo": "OLD.jpg", "photo_hash": "OLD",
                    "photo_url": "http://old", "photo_large": None, "hash": "old-hash",
                    "ingredients": "carrots"}
        gallery = [{"uid": "G0", "recipe_uid": "R1"}, {"uid": "G9", "recipe_uid": "OTHER"}]
        calls = []

        def request(method, url, **kwargs):
            calls.append((method, url, kwargs))
            if url.endswith("/sync/photos/"):
                body = {"result": gallery}
            elif method == "GET":
                body = {"result": original}
            else:
                body = {"result": True}
            return httpx.Response(200, json=body, request=httpx.Request(method, url))

        client = PaprikaClient(token="token")
        with patch("paprika_mcp.client.httpx.request", side_effect=request):
            result = client.set_recipe_photo("R1", _png(size=(600, 900), mode="RGB"))

        posts = [c for c in calls if c[0] == "POST"]
        self.assertEqual(len(posts), 2)

        _, photo_url, photo_kwargs = posts[0]
        photo = json.loads(gzip.decompress(photo_kwargs["files"]["data"][1]))
        full_name, full, _ = photo_kwargs["files"]["photo_upload"]
        self.assertEqual(photo_url, f"https://www.paprikaapp.com/api/v2/sync/photo/{photo['uid']}/")
        self.assertEqual(photo["filename"], full_name)
        self.assertEqual(photo["recipe_uid"], "R1")
        self.assertEqual((photo["order_flag"], photo["name"]), (1, "2"))
        self.assertEqual(photo["hash"], hashlib.sha256(full).hexdigest().upper())
        self.assertEqual(Image.open(io.BytesIO(full)).size, (600, 900))

        _, recipe_url, recipe_kwargs = posts[1]
        recipe = json.loads(gzip.decompress(recipe_kwargs["files"]["data"][1]))
        thumb_name, thumb, content_type = recipe_kwargs["files"]["photo_upload"]
        self.assertEqual(recipe_url, "https://www.paprikaapp.com/api/v2/sync/recipe/R1/")
        self.assertEqual(content_type, "image/jpeg")
        self.assertEqual(Image.open(io.BytesIO(thumb)).size, (280, 280))
        self.assertEqual(recipe["photo"], thumb_name)
        self.assertEqual(recipe["photo_hash"], hashlib.sha256(thumb).hexdigest().upper())
        self.assertEqual(recipe["photo_large"], full_name)
        self.assertNotIn("photo_url", recipe)
        self.assertEqual(recipe["ingredients"], "carrots")
        self.assertNotEqual(recipe["hash"], "old-hash")
        self.assertEqual(result["gallery_photos"], 2)

    def test_reuses_identical_gallery_photo_on_retry(self):
        from paprika_mcp.photos import to_jpeg
        source = _png(size=(600, 900), mode="RGB")
        full_hash = hashlib.sha256(to_jpeg(source)).hexdigest().upper()
        gallery = [{"uid": "G1", "filename": "G1.jpg", "recipe_uid": "R1", "hash": full_hash}]
        calls = []

        def request(method, url, **kwargs):
            calls.append((method, url, kwargs))
            if url.endswith("/sync/photos/"):
                body = {"result": gallery}
            elif method == "GET":
                body = {"result": {"uid": "R1", "name": "Soup"}}
            else:
                body = {"result": True}
            return httpx.Response(200, json=body, request=httpx.Request(method, url))

        client = PaprikaClient(token="token")
        with patch("paprika_mcp.client.httpx.request", side_effect=request):
            result = client.set_recipe_photo("R1", source)

        posts = [c for c in calls if c[0] == "POST"]
        self.assertEqual([c[1] for c in posts], ["https://www.paprikaapp.com/api/v2/sync/recipe/R1/"])
        recipe = json.loads(gzip.decompress(posts[0][2]["files"]["data"][1]))
        self.assertEqual(recipe["photo_large"], "G1.jpg")
        self.assertEqual(result["gallery_photos"], 1)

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
