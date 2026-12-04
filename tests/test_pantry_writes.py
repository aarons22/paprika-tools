import unittest

from paprika_mcp import tasks

PANTRY = "pantry-uid"
FREEZER = "freezer-uid"


class FakePantryClient:
    def __init__(self, items):
        self.items = items
        self.saved: list[dict] = []

    def list_pantry_locations(self):
        return [
            {"uid": PANTRY, "name": "Pantry", "is_default": True, "order_flag": 0},
            {"uid": FREEZER, "name": "Freezer", "is_default": False, "order_flag": 1},
        ]

    def list_pantry_items(self):
        return self.items

    def save_pantry_items(self, items):
        self.saved.extend(items)
        return {"result": True}


def item(uid, name, location, in_stock=True, **extra):
    return {"uid": uid, "ingredient": name, "location_uid": location, "in_stock": in_stock,
            "quantity": "", "notes": "", **extra}


class PantryTaskTests(unittest.TestCase):
    def test_list_groups_by_location_and_maps_null_to_default(self):
        client = FakePantryClient([
            item("A", "rice", None), item("B", "peas", FREEZER), item("C", "flour", PANTRY, in_stock=False),
        ])
        result = tasks.list_pantry_items(client)
        self.assertEqual(result["count"], 2)
        self.assertEqual(result["locations"], {"Pantry": [{"name": "rice"}], "Freezer": [{"name": "peas"}]})
        only = tasks.list_pantry_items(client, "pant", include_out_of_stock=True)
        self.assertEqual(list(only["locations"]), ["Pantry"])
        self.assertEqual(only["count"], 2)

    def test_add_creates_restocks_and_skips(self):
        client = FakePantryClient([
            item("A", "Peas", FREEZER), item("B", "ice cream", FREEZER, in_stock=False),
            item("C", "corn", PANTRY),
        ])
        result = tasks.add_pantry_items(
            client,
            [{"name": "peas"}, {"name": "Ice Cream", "quantity": "2"},
             {"name": "corn", "expiration_date": "2027-01-15"}, {"name": "corn"}],
            location_name="freezer",
        )
        self.assertEqual(result, {"location": "Freezer", "added": ["corn"],
                                  "restocked": ["ice cream"], "already_in_pantry": ["Peas", "corn"]})
        restocked, new = client.saved
        self.assertEqual((restocked["uid"], restocked["in_stock"], restocked["quantity"]), ("B", True, "2"))
        self.assertEqual(new["location_uid"], FREEZER)
        self.assertEqual(new["expiration_date"], "2027-01-15 00:00:00")
        self.assertTrue(new["has_expiration"])

    def test_add_defaults_to_default_location(self):
        client = FakePantryClient([])
        self.assertEqual(tasks.add_pantry_items(client, [{"name": "salt"}])["location"], "Pantry")
        self.assertEqual(client.saved[0]["location_uid"], PANTRY)

    def test_add_rejects_bad_expiration(self):
        with self.assertRaises(ValueError):
            tasks.add_pantry_items(FakePantryClient([]), [{"name": "milk", "expiration_date": "soon"}])

    def test_unknown_location_lists_names(self):
        with self.assertRaisesRegex(tasks.NotFoundError, "Freezer, Pantry"):
            tasks.add_pantry_items(FakePantryClient([]), [{"name": "x"}], location_name="garage")

    def test_remove_deletes_and_reports_ambiguous(self):
        client = FakePantryClient([
            item("A", "rice", None), item("B", "peas", FREEZER), item("C", "peas", PANTRY),
        ])
        result = tasks.remove_pantry_items(client, ["Rice", "peas", "beans"])
        self.assertEqual(result["removed"], ["rice"])
        self.assertEqual(result["not_found"], ["beans"])
        self.assertEqual(result["ambiguous"], {"peas": ["Freezer", "Pantry"]})
        self.assertEqual([(s["uid"], s["deleted"]) for s in client.saved], [("A", True)])

    def test_remove_in_location_and_out_of_stock_only(self):
        client = FakePantryClient([item("B", "peas", FREEZER), item("C", "peas", PANTRY)])
        result = tasks.remove_pantry_items(client, ["peas"], location_name="Freezer", out_of_stock_only=True)
        self.assertEqual(result, {"marked_out_of_stock": ["peas"], "not_found": [], "location": "Freezer"})
        self.assertEqual(client.saved, [{**item("B", "peas", FREEZER), "in_stock": False}])


if __name__ == "__main__":
    unittest.main()
