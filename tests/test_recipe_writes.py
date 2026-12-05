import gzip
import json
import unittest
from unittest.mock import patch

import httpx

from paprika_mcp.client import PaprikaClient


class RecipeWriteTests(unittest.TestCase):
    def test_create_posts_complete_gzipped_recipe_to_individual_endpoint(self):
        calls = []

        def request(method, url, **kwargs):
            calls.append((method, url, kwargs))
            return httpx.Response(200, json={"result": True}, request=httpx.Request(method, url))

        client = PaprikaClient(token="token")
        with patch("paprika_mcp.client.httpx.request", side_effect=request):
            result = client.create_recipe(" Soup ", "2 carrots", "Simmer", cookbook_uid="BOOK")

        method, url, kwargs = calls[0]
        recipe = json.loads(gzip.decompress(kwargs["files"]["data"][1]))
        self.assertEqual(method, "POST")
        self.assertEqual(url, f"https://www.paprikaapp.com/api/v2/sync/recipe/{recipe['uid']}/")
        self.assertEqual(recipe["name"], "Soup")
        self.assertEqual(recipe["cookbook_uid"], "BOOK")
        self.assertEqual(recipe["ingredients"], "2 carrots")
        self.assertEqual(recipe["directions"], "Simmer")
        self.assertEqual(recipe["categories"], [])
        self.assertEqual(recipe["photo_hash"], "")
        self.assertEqual(len(recipe["hash"]), 64)
        self.assertEqual(result["recipe"], recipe)

    def test_update_preserves_unedited_fields_and_changes_hash(self):
        original = {
            "uid": "R1", "name": "Soup", "ingredients": "carrots",
            "cookbook_uid": "BOOK", "photo_hash": "PHOTO", "hash": "old-hash",
        }
        calls = []

        def request(method, url, **kwargs):
            calls.append((method, url, kwargs))
            if method == "GET":
                return httpx.Response(200, json={"result": original}, request=httpx.Request(method, url))
            return httpx.Response(200, json={"result": True}, request=httpx.Request(method, url))

        client = PaprikaClient(token="token")
        with patch("paprika_mcp.client.httpx.request", side_effect=request):
            result = client.update_recipe("R1", {"ingredients": "carrots\nonion"})

        self.assertEqual([call[0] for call in calls], ["GET", "POST"])
        recipe = json.loads(gzip.decompress(calls[1][2]["files"]["data"][1]))
        self.assertEqual(recipe["cookbook_uid"], "BOOK")
        self.assertEqual(recipe["photo_hash"], "PHOTO")
        self.assertEqual(recipe["ingredients"], "carrots\nonion")
        self.assertNotEqual(recipe["hash"], "old-hash")
        self.assertEqual(result["recipe"], recipe)

    def test_rejects_changes_to_identity_and_empty_name(self):
        client = PaprikaClient(token="token")
        with self.assertRaises(ValueError):
            client.update_recipe("R1", {"uid": "R2"})
        with patch.object(client, "get_recipe", return_value={"uid": "R1", "name": "Soup"}):
            with self.assertRaises(ValueError):
                client.update_recipe("R1", {"name": " "})


if __name__ == "__main__":
    unittest.main()
