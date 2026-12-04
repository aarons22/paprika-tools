import unittest
from unittest.mock import patch

from paprika_mcp import server


class PantryScopeTests(unittest.TestCase):
    def test_default_location_and_stock_filter(self):
        class FakeClient:
            def list_pantry_locations(self):
                return [{"uid": "default", "is_default": True}, {"uid": "freezer", "is_default": False}]

            def list_pantry_items(self):
                return [
                    {"uid": "A", "location_uid": None, "in_stock": True},
                    {"uid": "B", "location_uid": None, "in_stock": False},
                    {"uid": "C", "location_uid": "freezer", "in_stock": True},
                ]

        with patch.object(server, "_client", return_value=FakeClient()):
            self.assertEqual(len(server.list_pantry_items()), 3)
            self.assertEqual([x["uid"] for x in server.list_pantry_items("default", False)], ["A"])
            self.assertEqual([x["uid"] for x in server.list_pantry_items("freezer")], ["C"])


if __name__ == "__main__":
    unittest.main()
