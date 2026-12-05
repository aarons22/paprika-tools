import unittest

from paprika_mcp.recipe_cache import RecipeCache
from paprika_mcp.recipe_suggestions import find_recipes_for_leftovers, find_recipes_using


class Client:
    def __init__(self):
        self.recipes = {
            "A": {"uid": "A", "name": "Taco Pie", "ingredients": "1 can black olives\n2 cups chicken\n1 lime\nsalt"},
            "B": {"uid": "B", "name": "Olive Pasta", "ingredients": "1/2 cup black olives\n2 tbsp capers", "rating": 4},
            "C": {"uid": "C", "name": "Taco Salad", "ingredients": "black olives\nlettuce", "rating": 5},
            "D": {"uid": "D", "name": "Lime Soup", "ingredients": "2 limes\nwater"},
            "E": {"uid": "E", "name": "Chicken Soup", "ingredients": "1 lb chicken"},
        }

    def list_recipes(self, **kwargs):
        return [{"uid": uid, "hash": "h1"} for uid in self.recipes]

    def get_recipe(self, uid, **kwargs):
        return self.recipes[uid]


class SuggestionsTests(unittest.TestCase):
    def setUp(self):
        self.client = Client()
        self.cache = RecipeCache(background=False, fetch=lambda client, uid, timeout: client.get_recipe(uid))
        self.cache.refresh(self.client, "user")
        self.cache.run_until_idle("user")

    def test_using_matches_any_ingredient_and_excludes_recipes(self):
        result = find_recipes_using(self.client, self.cache, "user", ["black olive", "lime"], ["A"])
        self.assertEqual([r["uid"] for r in result["recipes"]], ["C", "B", "D"])
        self.assertEqual(result["recipes"][1]["matched_ingredients"][0]["recipe_lines"], ["1/2 cup black olives"])

    def test_leftovers_prioritizes_different_dish_and_skips_protein(self):
        result = find_recipes_for_leftovers(self.client, self.cache, "user", "A", ["black olives"])
        self.assertEqual([r["uid"] for r in result["recipes"]], ["B", "C"])
        self.assertIn("package sizes", result["leftover_estimate"])
        all_ingredients = find_recipes_for_leftovers(self.client, self.cache, "user", "A")["ingredients"]
        self.assertNotIn("chicken", all_ingredients)
        self.assertNotIn("salt", all_ingredients)
        self.assertIn("lime", all_ingredients)

    def test_validation_and_partial_index_note(self):
        with self.assertRaisesRegex(ValueError, "Not found"):
            find_recipes_for_leftovers(self.client, self.cache, "user", "A", ["miso"])
        with self.assertRaisesRegex(ValueError, "limit"):
            find_recipes_using(self.client, self.cache, "user", ["lime"], limit=0)
        fresh = RecipeCache(background=False)
        self.assertIn("incomplete", find_recipes_using(self.client, fresh, "fresh", ["lime"])["note"])


if __name__ == "__main__":
    unittest.main()
