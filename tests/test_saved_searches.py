import json
import unittest
import uuid
from unittest.mock import patch

from paprika_mcp.client import PaprikaClient


class SavedSearchTests(unittest.TestCase):
    def test_create_serializes_rule_tree_as_string(self):
        client = PaprikaClient("unused", "unused")
        rules = {"match": "all", "nodes": [{"type": "rule", "rule": {
            "fields": ["name"], "op": "contains", "value": {"type": "text", "text": "test"},
        }}]}
        with patch.object(client, "_post_gzip_array", return_value={"result": True}) as post:
            response = client.save_saved_search(" Test search ", rules, sort_order=2)
        path, items = post.call_args.args
        self.assertEqual(path, "/v3/sync/recipesearches/")
        item = items[0]
        self.assertEqual(item["name"], "Test search")
        self.assertEqual(item["sort_order"], 2)
        self.assertEqual(json.loads(item["rules"]), rules)
        self.assertEqual(item["uid"], str(uuid.UUID(item["uid"])).upper())
        self.assertEqual(response["saved_search"], item)

    def test_update_reuses_uid(self):
        client = PaprikaClient("unused", "unused")
        rules = {"match": "any", "nodes": []}
        with patch.object(client, "_post_gzip_array", return_value={"result": True}) as post:
            client.save_saved_search("Existing", rules, uid="EXISTING-UID")
        self.assertEqual(post.call_args.args[1][0]["uid"], "EXISTING-UID")


if __name__ == "__main__":
    unittest.main()
