import re
import unittest
import uuid
from unittest.mock import patch

from paprika_mcp.client import PaprikaClient


class CookbookCreationTests(unittest.TestCase):
    def test_create_uses_verified_v3_payload(self) -> None:
        client = PaprikaClient("unused", "unused")
        with patch.object(client, "_post_gzip_array", return_value={"result": True}) as post:
            result = client.create_cookbook("  Test Cookbook  ", order_flag=3)

        path, rows = post.call_args.args
        self.assertEqual(path, "/v3/sync/cookbooks/")
        self.assertEqual(len(rows), 1)
        cookbook = rows[0]
        self.assertEqual(cookbook["name"], "Test Cookbook")
        self.assertEqual(cookbook["order_flag"], 3)
        self.assertFalse(cookbook["is_default"])
        self.assertEqual(cookbook["uid"], str(uuid.UUID(cookbook["uid"])))
        self.assertRegex(cookbook["created"], re.compile(r"^\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}$"))
        self.assertEqual(result["cookbook"], cookbook)


if __name__ == "__main__":
    unittest.main()
