import threading
import unittest

from paprika_mcp import tasks
from paprika_mcp.recipe_cache import RecipeCache, cache_key
from paprika_mcp.tasks import NotFoundError, parse_ingredient_line

COOKBOOKS = [
    {"uid": "BOOK-DEFAULT", "name": "My Recipes", "is_default": True},
    {"uid": "BOOK-BAKE", "name": "Baking", "is_default": False},
]

CATEGORIES = [
    {"uid": "CAT-DINNER", "name": "Dinner"},
    {"uid": "CAT-SOUP", "name": "Soup"},
]


def recipe(uid, name, ingredients="", categories=(), cookbook_uid=None, rating=0, **extra):
    return {
        "uid": uid, "name": name, "ingredients": ingredients, "categories": list(categories),
        "cookbook_uid": cookbook_uid, "rating": rating, "in_trash": False, "on_favorites": False,
        "total_time": "", **extra,
    }


class FakeClient:
    def __init__(self, recipes, groceries=None, pantry=None):
        self.recipes = {r["uid"]: r for r in recipes}
        self.hashes = {uid: "h1" for uid in self.recipes}
        self.groceries = groceries or []
        self.pantry = pantry or []
        self.saved = []
        self.fetches = []

    def list_recipes(self):
        return [{"uid": uid, "hash": self.hashes[uid]} for uid in self.recipes]

    def get_recipe(self, uid):
        self.fetches.append(uid)
        return self.recipes[uid]

    def list_cookbooks(self):
        return COOKBOOKS

    def list_categories(self):
        return CATEGORIES

    def list_grocery_lists(self):
        return [{"uid": "L1", "name": "My Grocery List", "is_default": True}]

    def list_grocery_items(self):
        return self.groceries

    def list_pantry_items(self):
        return self.pantry

    def save_grocery_items(self, items):
        self.saved.append(items)
        return {"result": True}


def fetch(client, uid):
    return client.get_recipe(uid)


class FakeClock:
    def __init__(self):
        self.now = 0.0

    def __call__(self):
        return self.now


class RecipeCacheTests(unittest.TestCase):
    def test_hash_aware_refresh_and_removal(self):
        clock = FakeClock()
        cache = RecipeCache(clock=clock, fetch=fetch, workers=2, stub_ttl_seconds=30)
        client = FakeClient([recipe("A", "Apple Pie"), recipe("B", "Bread")])
        first = cache.refresh(client, "k")
        self.assertEqual((first.fetched, first.pending, len(first.recipes)), (2, 0, 2))

        # Within the stub TTL nothing is re-listed or fetched.
        self.assertEqual(cache.refresh(client, "k").fetched, 0)

        clock.now = 31
        client.hashes["A"] = "h2"
        client.recipes["A"]["name"] = "Apple Tart"
        del client.recipes["B"], client.hashes["B"]
        client.fetches.clear()
        second = cache.refresh(client, "k")
        self.assertEqual(client.fetches, ["A"])
        self.assertEqual([r["name"] for r in second.recipes], ["Apple Tart"])

    def test_time_budget_leaves_rest_pending(self):
        clock = FakeClock()

        def slow_fetch(client, uid):
            clock.now += 10  # every fetch "takes" 10 seconds
            return client.get_recipe(uid)

        cache = RecipeCache(clock=clock, fetch=slow_fetch, workers=1, budget_seconds=25)
        client = FakeClient([recipe(str(i), f"R{i}") for i in range(10)])
        result = cache.refresh(client, "k")
        self.assertLess(result.fetched, 10)
        self.assertEqual(result.pending, 10 - result.fetched)
        # The next call continues where the last left off, even within the stub TTL.
        again = cache.refresh(client, "k")
        self.assertGreater(again.fetched, 0)
        self.assertEqual(len(again.recipes), result.fetched + again.fetched)

    def test_failed_fetches_stay_pending(self):
        def flaky(client, uid):
            if uid == "B":
                raise RuntimeError("boom")
            return client.get_recipe(uid)

        cache = RecipeCache(clock=FakeClock(), fetch=flaky)
        result = cache.refresh(FakeClient([recipe("A", "A"), recipe("B", "B")]), "k")
        self.assertEqual((result.fetched, result.pending), (1, 1))

    def test_users_are_separate_and_lru_evicted(self):
        cache = RecipeCache(clock=FakeClock(), fetch=fetch, max_users=2)
        cache.refresh(FakeClient([recipe("A", "A")]), "u1")
        cache.refresh(FakeClient([recipe("B", "B")]), "u2")
        self.assertEqual([r["uid"] for r in cache.refresh(FakeClient([recipe("A", "A")]), "u1").recipes], ["A"])
        cache.refresh(FakeClient([recipe("C", "C")]), "u3")  # evicts u2 (least recently used)
        evicted_client = FakeClient([recipe("B", "B")])
        self.assertEqual(cache.refresh(evicted_client, "u2").fetched, 1)

    def test_cache_key_hides_token(self):
        key = cache_key("secret-token")
        self.assertNotIn("secret", key)
        self.assertEqual(len(key), 64)

    def test_concurrent_refreshes_for_one_user_fetch_once(self):
        cache = RecipeCache(clock=FakeClock(), fetch=fetch)
        client = FakeClient([recipe(str(i), f"R{i}") for i in range(20)])
        threads = [threading.Thread(target=cache.refresh, args=(client, "k")) for _ in range(4)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        self.assertEqual(sorted(client.fetches), sorted(str(i) for i in range(20)))


class FindRecipesTests(unittest.TestCase):
    def setUp(self):
        self.client = FakeClient([
            recipe("1", "Chicken Pot Pie", "2 cups chicken\n1 leek", ["CAT-DINNER"], rating=4),
            recipe("2", "Lemon Chicken", "1 lb chicken\n2 lemons", ["cat-dinner"], rating=5, on_favorites=True),
            recipe("3", "Leek and Potato Soup", "3 leeks\n4 potatoes", ["CAT-SOUP"]),
            recipe("4", "Banana Bread", "3 bananas", ["Baking"], cookbook_uid="BOOK-BAKE", total_time="1 hr"),
            recipe("5", "Old Chicken Thing", "chicken", in_trash=True),
        ])
        self.cache = RecipeCache(clock=FakeClock(), fetch=fetch)

    def find(self, **kwargs):
        return tasks.find_recipes(self.client, self.cache, "k", **kwargs)

    def test_name_words_rank_prefix_then_rating_and_skip_trash(self):
        result = self.find(query="chicken")
        self.assertEqual([r["name"] for r in result["recipes"]], ["Chicken Pot Pie", "Lemon Chicken"])
        self.assertEqual(result["total_matches"], 2)
        self.assertNotIn("note", result)

    def test_ingredient_category_cookbook_favorites(self):
        self.assertEqual([r["uid"] for r in self.find(ingredients=["leek", "potato"])["recipes"]], ["3"])
        dinner = self.find(category="dinner")["recipes"]
        self.assertEqual({r["uid"] for r in dinner}, {"1", "2"})
        self.assertEqual({tuple(r["categories"]) for r in dinner}, {("Dinner",)})  # UIDs shown as names
        self.assertEqual([r["uid"] for r in self.find(category="Baking")["recipes"]], ["4"])  # name fallback
        baking = self.find(cookbook="bak")["recipes"]
        self.assertEqual(baking, [{"uid": "4", "name": "Banana Bread", "cookbook": "Baking",
                                   "categories": ["Baking"], "total_time": "1 hr"}])
        default_book = {r["uid"] for r in self.find(cookbook="My Recipes")["recipes"]}
        self.assertEqual(default_book, {"1", "2", "3"})
        self.assertEqual([r["uid"] for r in self.find(favorites_only=True)["recipes"]], ["2"])

    def test_limit_and_unknown_cookbook(self):
        self.assertEqual(len(self.find(limit=1)["recipes"]), 1)
        with self.assertRaises(ValueError):
            self.find(limit=0)
        with self.assertRaises(NotFoundError) as err:
            self.find(cookbook="Nope")
        self.assertIn("Baking", str(err.exception))

    def test_note_when_still_indexing(self):
        clock = FakeClock()

        def slow(client, uid):
            clock.now += 10
            return client.get_recipe(uid)

        cache = RecipeCache(clock=clock, fetch=slow, workers=1, budget_seconds=15)
        result = tasks.find_recipes(self.client, cache, "k")
        self.assertIn("Still indexing", result["note"])


class ParseIngredientTests(unittest.TestCase):
    def test_lines(self):
        cases = {
            "2 cups flour, sifted": ("2 cups", "flour", "sifted"),
            "1/2 cup of sugar": ("1/2 cup", "sugar", ""),
            "1 1/2 tsp salt": ("1 1/2 tsp", "salt", ""),
            "1½ cups milk": ("1½ cups", "milk", ""),
            "1 (14 oz) can diced tomatoes": ("1 (14 oz) can", "diced tomatoes", ""),
            "3-4 cloves garlic, minced": ("3-4 cloves", "garlic", "minced"),
            "2 tomatoes": ("2", "tomatoes", ""),
            "- 2 large eggs": ("2", "large eggs", ""),
            "Salt and pepper to taste": ("", "Salt and pepper to taste", ""),
        }
        for line, expected in cases.items():
            self.assertEqual(parse_ingredient_line(line), expected, line)
        for skipped in ("", "   ", "For the sauce:", "1 2 3"):
            self.assertIsNone(parse_ingredient_line(skipped), skipped)


class AddRecipeToGroceryTests(unittest.TestCase):
    def test_adds_linked_items_with_exclusions_pantry_and_dedupe(self):
        client = FakeClient(
            [recipe("R1", "Pot Pie", "For the filling:\n2 cups chicken, diced\n1 tsp salt\n1 cup peas\n2 onions\n3 tbsp butter")],
            groceries=[{"uid": "G1", "name": "Peas", "list_uid": "L1", "purchased": False}],
            pantry=[{"ingredient": "butter", "in_stock": True}, {"ingredient": "onion", "in_stock": False}],
        )
        result = tasks.add_recipe_to_grocery_list(client, "R1", exclude=["salt"])
        self.assertEqual(result["added"], ["2 cups chicken", "2 onions", "3 tbsp butter"])
        self.assertEqual(result["already_on_list"], ["peas"])
        self.assertEqual(result["excluded"], ["salt"])
        self.assertEqual(result["in_pantry"], ["butter"])
        self.assertIn("added anyway", result["note"])
        chicken = client.saved[0][0]
        self.assertEqual((chicken["recipe_uid"], chicken["recipe"], chicken["instruction"]), ("R1", "Pot Pie", "diced"))
        self.assertEqual((chicken["quantity"], chicken["ingredient"], chicken["list_uid"]), ("2 cups", "chicken", "L1"))

    def test_skip_pantry_items(self):
        client = FakeClient(
            [recipe("R1", "Toast", "2 slices bread\n1 tbsp butter")],
            pantry=[{"ingredient": "butter", "in_stock": True}],
        )
        result = tasks.add_recipe_to_grocery_list(client, "R1", skip_pantry_items=True)
        self.assertEqual(result["added"], ["2 slices bread"])
        self.assertNotIn("note", result)


if __name__ == "__main__":
    unittest.main()
