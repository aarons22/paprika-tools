import unittest

from paprika_mcp import tasks
from paprika_mcp.tasks import NotFoundError

LISTS = [
    {"uid": "L-DEFAULT", "name": "My Grocery List", "is_default": True, "order_flag": 0},
    {"uid": "L-COSTCO", "name": "Costco", "is_default": False, "order_flag": 1},
    {"uid": "L-TJ", "name": "Trader Joe's", "is_default": False, "order_flag": 2},
]

MEAL_TYPES = [
    {"uid": "T-DINNER", "name": "Dinner", "order_flag": 2, "original_type": 2},
    {"uid": "T-LUNCH", "name": "Lunch", "order_flag": 1, "original_type": 1},
    {"uid": "T-BFAST", "name": "Breakfast", "order_flag": 0, "original_type": 0},
    {"uid": "T-SNACK", "name": "Snacks", "order_flag": 3, "original_type": 3},
    {"uid": "T-DESSERT", "name": "Dessert", "order_flag": 4},
]


def grocery(uid, name, list_uid="L-DEFAULT", purchased=False, aisle="", **extra):
    return {
        "uid": uid, "name": name, "list_uid": list_uid, "purchased": purchased,
        "aisle": aisle, "quantity": "", "instruction": "", "recipe": None,
        "recipe_uid": None, "order_flag": 0, "ingredient": name.lower(), "separate": False,
        **extra,
    }


class FakeClient:
    def __init__(self, groceries=None, meals=None, recipe=None):
        self.groceries = groceries or []
        self.meals = meals or []
        self.recipe = recipe or {}
        self.saved = []

    def list_grocery_lists(self):
        return LISTS

    def list_grocery_items(self):
        return self.groceries

    def save_grocery_items(self, items):
        self.saved.append(items)
        return {"result": True}

    def list_meal_plans(self):
        return self.meals

    def list_meal_types(self):
        return MEAL_TYPES

    def save_meal_plans(self, meals):
        self.saved.append(meals)
        return {"result": True}

    def get_recipe(self, uid):
        return self.recipe

    def list_categories(self):
        return [{"uid": "CAT-BAKE", "name": "Baking"}]

    def list_cookbooks(self):
        return [{"uid": "BOOK-1", "name": "My Recipes", "is_default": True},
                {"uid": "BOOK-2", "name": "Desserts", "is_default": False}]


class ResolveGroceryListTests(unittest.TestCase):
    def test_default_exact_and_partial(self):
        self.assertEqual(tasks.resolve_grocery_list(LISTS, None)["uid"], "L-DEFAULT")
        self.assertEqual(tasks.resolve_grocery_list(LISTS, "costco")["uid"], "L-COSTCO")
        self.assertEqual(tasks.resolve_grocery_list(LISTS, "trader")["uid"], "L-TJ")

    def test_unknown_and_ambiguous_names_explain(self):
        with self.assertRaises(NotFoundError) as unknown:
            tasks.resolve_grocery_list(LISTS, "Walmart")
        self.assertIn("Costco", str(unknown.exception))
        with self.assertRaises(NotFoundError) as ambiguous:
            tasks.resolve_grocery_list(LISTS, "o")
        self.assertIn("more than one", str(ambiguous.exception))


class GroceryTaskTests(unittest.TestCase):
    def test_list_groups_by_aisle_and_hides_checked(self):
        client = FakeClient([
            grocery("1", "milk", aisle="Dairy", quantity="1 gal"),
            grocery("2", "apples", aisle="Produce"),
            grocery("3", "eggs", aisle="Dairy", purchased=True),
            grocery("4", "foil"),
            grocery("5", "tp", list_uid="L-COSTCO"),
        ])
        result = tasks.list_grocery_items(client)
        self.assertEqual(result["list"], "My Grocery List")
        self.assertEqual(result["count"], 3)
        self.assertEqual(list(result["aisles"]), ["Dairy", "Produce", "Other"])
        self.assertEqual(result["aisles"]["Dairy"], [{"name": "milk", "quantity": "1 gal"}])
        with_checked = tasks.list_grocery_items(client, include_checked=True)
        self.assertEqual(with_checked["count"], 4)

    def test_add_batches_and_skips_items_already_on_list(self):
        client = FakeClient([grocery("1", "Milk", list_uid="L-COSTCO")])
        result = tasks.add_grocery_items(
            client,
            [{"name": "milk"}, {"name": "Eggs", "quantity": "2 dozen", "note": "large"}, {"name": "eggs"}, {"name": " "}],
            list_name="costco",
        )
        self.assertEqual(result, {"list": "Costco", "added": ["Eggs"], "already_on_list": ["milk", "eggs"]})
        self.assertEqual(len(client.saved), 1)
        (record,) = client.saved[0]
        self.assertEqual(record["list_uid"], "L-COSTCO")
        self.assertEqual((record["quantity"], record["instruction"], record["ingredient"]), ("2 dozen", "large", "eggs"))
        self.assertEqual(record["aisle"], "")
        self.assertEqual(record["uid"], record["uid"].upper())

    def test_check_off_updates_full_records_and_reports_missing(self):
        milk = grocery("1", "Milk", aisle="Dairy")
        dupe = grocery("2", "milk")
        client = FakeClient([milk, dupe, grocery("3", "Bread")])
        result = tasks.check_off_grocery_items(client, ["MILK", "caviar"])
        self.assertEqual(result, {"list": "My Grocery List", "checked_off": ["Milk"], "not_found": ["caviar"]})
        updated = client.saved[0]
        self.assertEqual({u["uid"] for u in updated}, {"1", "2"})
        self.assertTrue(all(u["purchased"] for u in updated))
        self.assertEqual(updated[0]["aisle"], "Dairy")  # rest of the record is preserved

    def test_uncheck_puts_items_back(self):
        client = FakeClient([grocery("1", "Milk", purchased=True), grocery("2", "Bread")])
        result = tasks.check_off_grocery_items(client, ["milk", "bread"], checked=False)
        self.assertEqual(result["unchecked"], ["Milk"])
        self.assertEqual(result["not_found"], ["bread"])  # bread was never checked
        self.assertFalse(client.saved[0][0]["purchased"])


class WeekPlanTests(unittest.TestCase):
    def test_days_in_order_with_empty_days_and_meal_order(self):
        meals = [
            {"date": "2026-12-07 00:00:00", "type": 2, "name": "Tacos", "recipe_uid": "R1", "order_flag": 0},
            {"date": "2026-12-07 00:00:00", "type": 0, "name": "Oatmeal", "recipe_uid": None, "order_flag": 0},
            {"date": "2026-12-09 00:00:00", "type": 7, "name": "Mystery", "order_flag": 0},
            {"date": "2026-12-08 00:00:00", "type": 2, "name": "Gone", "deleted": True},
            {"date": "2026-12-20 00:00:00", "type": 2, "name": "Out of range"},
            {"date": "garbage", "type": 2, "name": "Bad date"},
        ]
        plan = tasks.get_week_plan(FakeClient(meals=meals), start_date="2026-12-07", days=3)
        self.assertEqual([d["date"] for d in plan], ["2026-12-07", "2026-12-08", "2026-12-09"])
        self.assertEqual(plan[0]["weekday"], "Monday")
        self.assertEqual(plan[0]["meals"], [
            {"meal": "Breakfast", "name": "Oatmeal"},
            {"meal": "Dinner", "name": "Tacos", "recipe_uid": "R1"},
        ])
        self.assertEqual(plan[1]["meals"], [])
        self.assertEqual(plan[2]["meals"], [{"meal": "Other", "name": "Mystery"}])

    def test_days_bounds(self):
        with self.assertRaises(ValueError):
            tasks.get_week_plan(FakeClient(), start_date="2026-12-07", days=0)
        with self.assertRaises(ValueError):
            tasks.get_week_plan(FakeClient(), start_date="2026-12-07", days=32)


    def test_meal_type_names_come_from_account(self):
        meals = [{"date": "2026-12-07 00:00:00", "type": 3, "type_uid": "T-SNACK", "name": "Nuts"}]
        plan = tasks.get_week_plan(FakeClient(meals=meals), start_date="2026-12-07", days=1)
        self.assertEqual(plan[0]["meals"], [{"meal": "Snacks", "name": "Nuts"}])


class ResolveMealTypeTests(unittest.TestCase):
    def test_default_exact_and_prefix(self):
        self.assertEqual(tasks.resolve_meal_type(MEAL_TYPES, None)["uid"], "T-DINNER")
        self.assertEqual(tasks.resolve_meal_type(MEAL_TYPES, "lunch")["uid"], "T-LUNCH")
        self.assertEqual(tasks.resolve_meal_type(MEAL_TYPES, "snack")["uid"], "T-SNACK")
        self.assertEqual(tasks.resolve_meal_type(MEAL_TYPES, "Snacks ")["uid"], "T-SNACK")

    def test_unknown_lists_types(self):
        with self.assertRaises(NotFoundError) as unknown:
            tasks.resolve_meal_type(MEAL_TYPES, "brunch")
        self.assertIn("Breakfast, Lunch, Dinner, Snacks, Dessert", str(unknown.exception))


class PlanMealsTests(unittest.TestCase):
    def test_plans_recipe_and_text_meals_in_one_request(self):
        client = FakeClient(
            meals=[{"uid": "M1", "date": "2026-12-10 00:00:00", "type": 2, "type_uid": "T-DINNER",
                    "name": "Salad", "order_flag": 0}],
            recipe={"uid": "R-CHILI", "name": "Chili"},
        )
        result = tasks.plan_meals(client, [
            {"date": "2026-12-10", "recipe_uid": "R-CHILI"},
            {"date": "2026-12-11", "meal": "lunch", "name": "Leftovers"},
        ])
        self.assertEqual(result["planned"], [
            {"date": "2026-12-10", "weekday": "Thursday", "meal": "Dinner", "name": "Chili", "recipe_uid": "R-CHILI"},
            {"date": "2026-12-11", "weekday": "Friday", "meal": "Lunch", "name": "Leftovers"},
        ])
        self.assertEqual(len(client.saved), 1)
        chili, leftovers = client.saved[0]
        self.assertEqual(chili["date"], "2026-12-10 00:00:00")
        self.assertEqual((chili["type"], chili["type_uid"], chili["order_flag"]), (2, "T-DINNER", 1))
        self.assertEqual(chili["recipe_uid"], "R-CHILI")
        self.assertFalse(chili["deleted"])
        self.assertEqual(chili["uid"], chili["uid"].upper())
        self.assertEqual((leftovers["type"], leftovers["recipe_uid"], leftovers["order_flag"]), (1, None, 0))

    def test_skips_meal_already_planned_in_that_slot(self):
        client = FakeClient(
            meals=[{"uid": "M1", "date": "2026-12-10 00:00:00", "type": 2, "type_uid": None,
                    "recipe_uid": "R-CHILI", "name": "Chili", "order_flag": 0}],
            recipe={"uid": "R-CHILI", "name": "Chili"},
        )
        result = tasks.plan_meals(client, [
            {"date": "2026-12-10", "recipe_uid": "R-CHILI"},
            {"date": "2026-12-10", "meal": "Lunch", "recipe_uid": "R-CHILI"},
        ])
        self.assertEqual([p["meal"] for p in result["planned"]], ["Lunch"])
        self.assertEqual(result["already_planned"][0]["meal"], "Dinner")

    def test_custom_meal_type_without_original_type(self):
        client = FakeClient()
        tasks.plan_meals(client, [{"date": "2026-12-10", "meal": "dessert", "name": "Pie"}])
        self.assertEqual((client.saved[0][0]["type_uid"], client.saved[0][0]["type"]), ("T-DESSERT", 0))

    def test_rejects_bad_input(self):
        with self.assertRaises(ValueError):
            tasks.plan_meals(FakeClient(), [])
        with self.assertRaises(ValueError):
            tasks.plan_meals(FakeClient(), [{"date": "Thursday", "name": "Tacos"}])
        with self.assertRaises(ValueError):
            tasks.plan_meals(FakeClient(), [{"date": "2026-12-10"}])
        with self.assertRaises(NotFoundError):
            tasks.plan_meals(FakeClient(recipe={}), [{"date": "2026-12-10", "recipe_uid": "nope"}])


class RemovePlannedMealsTests(unittest.TestCase):
    MEALS = [
        {"uid": "M1", "date": "2026-12-10 00:00:00", "type": 2, "type_uid": "T-DINNER", "name": "Beef Chili"},
        {"uid": "M2", "date": "2026-12-10 00:00:00", "type": 1, "type_uid": "T-LUNCH", "name": "Chicken Soup"},
        {"uid": "M3", "date": "2026-12-10 00:00:00", "type": 1, "type_uid": "T-LUNCH", "name": "Chicken Wrap"},
        {"uid": "M4", "date": "2026-12-11 00:00:00", "type": 2, "type_uid": "T-DINNER", "name": "Beef Chili"},
    ]

    def test_soft_deletes_full_records_for_that_day_only(self):
        client = FakeClient(meals=[dict(m) for m in self.MEALS])
        result = tasks.remove_planned_meals(client, "2026-12-10", ["chili"])
        self.assertEqual(result["removed"], [{"meal": "Dinner", "name": "Beef Chili"}])
        self.assertEqual(client.saved[0], [{**self.MEALS[0], "deleted": True}])
        self.assertNotIn("not_found", result)

    def test_ambiguous_and_missing_names_report_the_day(self):
        client = FakeClient(meals=[dict(m) for m in self.MEALS])
        result = tasks.remove_planned_meals(client, "2026-12-10", ["chicken", "pizza"])
        self.assertEqual(result["removed"], [])
        self.assertEqual(result["ambiguous"], {"chicken": ["Chicken Soup", "Chicken Wrap"]})
        self.assertEqual(result["not_found"], ["pizza"])
        self.assertEqual(len(result["planned_that_day"]), 3)

    def test_meal_type_narrows_matches(self):
        client = FakeClient(meals=[dict(m) for m in self.MEALS])
        result = tasks.remove_planned_meals(client, "2026-12-10", ["chili"], meal="lunch")
        self.assertEqual(result["not_found"], ["chili"])
        self.assertEqual(client.saved[0], [])


class RecipeTests(unittest.TestCase):
    def test_readable_recipe_drops_plumbing(self):
        recipe = {
            "uid": "R1", "name": "Muffins", "ingredients": "2 cups flour\n\n 1 egg ",
            "directions": "1. Mix.\n2. Bake.", "servings": "12", "rating": 5,
            "categories": ["CAT-BAKE", "Holiday"], "photo_hash": "abc", "hash": "def", "notes": "",
            "in_trash": False, "cook_time": "25 min", "cookbook_uid": None,
            "on_favorites": True, "difficulty": "Easy", "nutritional_info": "Calories: 210\nProtein: 4g",
        }
        view = tasks.get_recipe(FakeClient(recipe=recipe), "R1")
        self.assertEqual(view["ingredients"], ["2 cups flour", "1 egg"])
        self.assertEqual(view["directions"], ["1. Mix.", "2. Bake."])
        self.assertEqual(view["cook_time"], "25 min")
        self.assertEqual(view["categories"], ["Baking", "Holiday"])
        self.assertEqual(view["cookbook"], "My Recipes")  # null cookbook_uid = default cookbook
        self.assertEqual((view["favorite"], view["difficulty"]), (True, "Easy"))
        self.assertEqual(view["nutrition"], ["Calories: 210", "Protein: 4g"])
        for absent in ("photo_hash", "hash", "notes", "in_trash"):
            self.assertNotIn(absent, view)


if __name__ == "__main__":
    unittest.main()
