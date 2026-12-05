import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import httpx

from paprika_mcp import server
from paprika_mcp.recipe_index import _fetch_recipe_with_retry, sync_recipe_index


class FakeRecipes:
    def __init__(self):
        self.hashes = {"A": "one", "B": "two"}
        self.details = {
            "A": {"uid": "A", "name": "Apple", "cookbook_uid": None, "categories": ["Fruit"], "in_trash": False},
            "B": {"uid": "B", "name": "Bread", "cookbook_uid": "other", "categories": ["Baking"], "in_trash": False},
        }
        self.fetched = []

    def list_recipes(self):
        return [{"uid": uid, "hash": hash_value} for uid, hash_value in self.hashes.items()]

    def get_recipe(self, uid):
        self.fetched.append(uid)
        return self.details[uid]

    def _get_token(self):
        return "token"


class RecipeIndexTests(unittest.TestCase):
    def test_rate_limit_is_retried(self):
        class RateLimitedClient:
            calls = 0

            def get_recipe(self, uid):
                self.calls += 1
                if self.calls == 1:
                    request = httpx.Request("GET", "https://example.test/recipe")
                    response = httpx.Response(429, request=request)
                    raise httpx.HTTPStatusError("rate limited", request=request, response=response)
                return {"uid": uid}

        client = RateLimitedClient()
        with patch("paprika_mcp.recipe_index.time.sleep") as sleep:
            self.assertEqual(_fetch_recipe_with_retry(client, "A"), {"uid": "A"})
        self.assertEqual(client.calls, 2)
        sleep.assert_called_once()

    def test_refreshes_only_changed_hashes_and_drops_removed_recipes(self):
        client = FakeRecipes()
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "index.json"
            first, count = sync_recipe_index(client, path)
            self.assertEqual(count, 2)
            self.assertEqual({row["uid"] for row in first}, {"A", "B"})

            client.fetched.clear()
            second, count = sync_recipe_index(client, path)
            self.assertEqual(count, 0)
            self.assertEqual(client.fetched, [])

            client.hashes = {"A": "changed"}
            third, count = sync_recipe_index(client, path)
            self.assertEqual(count, 1)
            self.assertEqual(client.fetched, ["A"])
            self.assertEqual([row["uid"] for row in third], ["A"])

    def test_added_and_updated_recipes_appear_on_next_local_index_sync(self):
        client = FakeRecipes()
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "index.json"
            sync_recipe_index(client, path)

            client.hashes["C"] = "new-hash"
            client.details["C"] = {
                "uid": "C", "name": "Carrot Soup", "cookbook_uid": None,
                "categories": ["Soup"], "in_trash": False,
            }
            client.hashes["A"] = "updated-hash"
            client.details["A"]["name"] = "Apple Tart"
            client.fetched.clear()

            indexed, refreshed = sync_recipe_index(client, path)
            self.assertEqual(refreshed, 2)
            self.assertCountEqual(client.fetched, ["A", "C"])
            self.assertEqual({row["uid"]: row["name"] for row in indexed}, {
                "A": "Apple Tart", "B": "Bread", "C": "Carrot Soup",
            })
            self.assertEqual(sync_recipe_index(client, path)[1], 0)

    def test_cookbook_tool_maps_default_and_paginates(self):
        class FakeClient:
            def list_cookbooks(self):
                return [{"uid": "default", "is_default": True}, {"uid": "other", "is_default": False}]

        rows = [
            {"uid": "A", "name": "Apple", "cookbook_uid": None, "categories": ["Fruit"], "in_trash": False},
            {"uid": "B", "name": "Bread", "cookbook_uid": "other", "categories": ["Baking"], "in_trash": False},
        ]
        with patch.object(server, "_client", return_value=FakeClient()), \
             patch.object(server, "sync_recipe_index", return_value=(rows, 0)), \
             patch.object(server, "recipe_index_path", return_value=Path("unused")):
            result = server.list_cookbook_recipes("default", category="Fruit", limit=1)
            self.assertEqual(result["total"], 1)
            self.assertEqual(result["recipes"][0]["uid"], "A")
            self.assertEqual(server.list_cookbook_recipes("other")["recipes"][0]["uid"], "B")


if __name__ == "__main__":
    unittest.main()
