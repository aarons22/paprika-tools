import os
import unittest
from unittest.mock import patch

with patch.dict(os.environ, {"PAPRIKA_MCP_SECRET": "test-secret-that-is-long-enough-for-oauth"}):
    from paprika_mcp import remote


class FakeClient:
    def list_cookbooks(self):
        return [
            {"uid": "DEFAULT", "name": "My Recipes", "is_default": True},
            {"uid": "OTHER", "name": "Baking", "is_default": False},
        ]

    def list_categories(self):
        return [
            {"name": "Dinner", "cookbook_uid": None},
            {"name": "Dessert", "cookbook_uid": "OTHER"},
        ]

    def list_menu_items(self):
        return [{"menu_uid": "M1", "name": "Soup"}, {"menu_uid": "M2", "name": "Cake"}]

    def save_saved_search(self, *args):
        return {"saved_search": {"name": args[0], "rules": args[1]}}

    def create_menu_item(self, *args):
        return {"menu_item": {"menu_uid": args[0], "name": args[1]}}


class RemoteCatalogTests(unittest.TestCase):
    def test_category_and_menu_filters(self):
        with patch.object(remote, "_client", return_value=FakeClient()):
            self.assertEqual(remote.list_categories("default"), [{"name": "Dinner", "cookbook_uid": None}])
            self.assertEqual(remote.list_categories("other"), [{"name": "Dessert", "cookbook_uid": "OTHER"}])
            self.assertEqual(remote.list_menu_items("M1"), [{"menu_uid": "M1", "name": "Soup"}])
            with self.assertRaises(ValueError):
                remote.list_categories("missing")

    def test_saved_search_and_menu_write(self):
        with patch.object(remote, "_client", return_value=FakeClient()):
            self.assertEqual(remote.save_saved_search("Dinner", {"match": "all", "nodes": []})["saved_search"]["name"], "Dinner")
            self.assertEqual(remote.add_menu_item("M1", "Soup", 1)["menu_item"]["menu_uid"], "M1")


if __name__ == "__main__":
    unittest.main()
