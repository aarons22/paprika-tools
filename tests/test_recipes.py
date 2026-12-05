import threading
import time
import unittest

from paprika_mcp import tasks
from paprika_mcp.client import PaprikaAuthError
from paprika_mcp.index_store import MemoryIndexStore
from paprika_mcp.recipe_cache import RecipeCache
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
        self.list_error = None

    def list_recipes(self, timeout=30):
        if self.list_error:
            raise self.list_error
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


def fetch(client, uid, timeout):
    return client.get_recipe(uid)


class FakeClock:
    def __init__(self):
        self.now = 0.0

    def __call__(self):
        return self.now


def make_cache(**kwargs):
    kwargs.setdefault("clock", FakeClock())
    kwargs.setdefault("fetch", fetch)
    kwargs.setdefault("sleep", lambda seconds: None)
    kwargs.setdefault("background", False)
    return RecipeCache(**kwargs)


class SpyStore(MemoryIndexStore):
    def __init__(self):
        super().__init__("s" * 40)
        self.saves = []

    def save(self, account, recipes):
        self.saves.append(len(recipes))
        super().save(account, recipes)


class RecipeCacheTests(unittest.TestCase):
    def test_refresh_never_fetches_and_worker_fills_in(self):
        cache = make_cache()
        client = FakeClient([recipe("A", "Apple Pie"), recipe("B", "Bread")])
        first = cache.refresh(client, "k")
        self.assertEqual((len(first.recipes), first.pending, client.fetches), (0, 2, []))
        cache.run_until_idle("k")
        done = cache.refresh(client, "k")
        self.assertEqual((len(done.recipes), done.pending), (2, 0))

    def test_hash_aware_refresh_and_removal(self):
        clock = FakeClock()
        cache = make_cache(clock=clock, stub_ttl_seconds=30)
        client = FakeClient([recipe("A", "Apple Pie"), recipe("B", "Bread")])
        cache.refresh(client, "k")
        cache.run_until_idle("k")

        clock.now = 31
        client.hashes["A"] = "h2"
        client.recipes["A"]["name"] = "Apple Tart"
        del client.recipes["B"], client.hashes["B"]
        client.fetches.clear()
        self.assertEqual(cache.refresh(client, "k").pending, 1)
        cache.run_until_idle("k")
        self.assertEqual(client.fetches, ["A"])
        self.assertEqual([r["name"] for r in cache.refresh(client, "k").recipes], ["Apple Tart"])

    def test_added_and_updated_recipes_refresh_search_index_after_stub_ttl(self):
        clock = FakeClock()
        cache = make_cache(clock=clock, stub_ttl_seconds=30)
        client = FakeClient([recipe("A", "Apple Pie", "apples")])
        cache.refresh(client, "k")
        cache.run_until_idle("k")

        client.recipes["B"] = recipe("B", "Carrot Soup", "carrots")
        client.hashes["B"] = "h1"
        client.recipes["A"] = recipe("A", "Apple Tart", "pears")
        client.hashes["A"] = "h2"
        clock.now = 31

        pending = cache.refresh(client, "k")
        self.assertEqual(pending.pending, 2)
        cache.run_until_idle("k")
        carrot_results = tasks.find_recipes(client, cache, "k", query="Carrot")
        apple_results = tasks.find_recipes(client, cache, "k", query="Apple")
        self.assertEqual([row["name"] for row in carrot_results["recipes"]], ["Carrot Soup"])
        self.assertEqual([row["name"] for row in apple_results["recipes"]], ["Apple Tart"])
        self.assertEqual(tasks.find_recipes(client, cache, "k", ingredients=["apples"])["total_matches"], 0)
        self.assertCountEqual(client.fetches, ["A", "A", "B"])

    def test_paced_and_backs_off_on_failures_then_gives_up(self):
        sleeps = []
        calls = {"B": 0}

        def flaky(client, uid, timeout):
            if uid == "B":
                calls["B"] += 1
                raise TimeoutError("stalled")
            return client.get_recipe(uid)

        cache = make_cache(fetch=flaky, sleep=sleeps.append, fetch_interval=1.5, stall_backoff=15)
        client = FakeClient([recipe("A", "A"), recipe("B", "B")])
        cache.refresh(client, "k")
        cache.run_until_idle("k")
        self.assertEqual(calls["B"], 5)  # MAX_ATTEMPTS, then dropped until the next stub sync
        self.assertEqual(sleeps.count(15), 5)
        self.assertIn(1.5, sleeps)  # paced after the successful fetch
        result = cache.refresh(client, "k")
        self.assertEqual(([r["uid"] for r in result.recipes], result.pending), (["A"], 0))

    def test_auth_error_pauses_and_keeps_work(self):
        def expired(client, uid, timeout):
            raise PaprikaAuthError("expired")

        cache = make_cache(fetch=expired)
        client = FakeClient([recipe("A", "A")])
        cache.refresh(client, "k")
        cache.run_until_idle("k")
        self.assertEqual(cache.refresh(client, "k").pending, 1)

    def test_persists_checkpoints_and_reloads_after_restart(self):
        store = SpyStore()
        client = FakeClient([recipe(str(i), f"R{i}") for i in range(5)])
        cache = make_cache(store=store, checkpoint_every=2)
        cache.refresh(client, "acct", "acct")
        cache.run_until_idle("acct")
        self.assertEqual(store.saves, [1, 2, 3, 4, 5])  # early progress is durable

        client.fetches.clear()
        clock = FakeClock()
        restarted = make_cache(store=store, clock=clock)
        result = restarted.refresh(client, "acct", "acct")
        self.assertEqual((len(result.recipes), result.pending, client.fetches), (5, 0, []))
        self.assertEqual(store.saves[-1], 5)  # first use after a restart refreshes the expiry
        saves = len(store.saves)
        clock.now = 3600
        restarted.refresh(client, "acct", "acct")
        self.assertEqual(len(store.saves), saves)  # but not on every search
        clock.now = 25 * 3600
        restarted.refresh(client, "acct", "acct")
        self.assertEqual(len(store.saves), saves + 1)

    def test_hosted_search_reads_workflow_updates_without_writing(self):
        store = SpyStore()
        client = FakeClient([recipe("A", "Apple Pie"), recipe("B", "Banana Bread")])
        cache = make_cache(store=store, reload_store_on_refresh=True)
        self.assertEqual(cache.refresh(client, "acct", "acct").pending, 2)
        store.save("acct", {"B": {"uid": "B", "name": "Banana Bread", "hash": "h1"}})
        saves = len(store.saves)
        result = cache.refresh(client, "acct", "acct")
        self.assertEqual(([r["name"] for r in result.recipes], result.pending), (["Banana Bread"], 1))
        self.assertEqual(len(store.saves), saves)

    def test_hosted_search_uses_workflow_progress_without_listing_stubs(self):
        class WorkflowStore(SpyStore):
            def load_progress(self, account):
                return 1

        class NoStubClient(FakeClient):
            def list_recipes(self, **kwargs):
                raise AssertionError("Hosted search should not list recipe stubs")

        store = WorkflowStore()
        store.save("acct", {"B": {"uid": "B", "name": "Banana Bread", "hash": "h1"}})
        cache = make_cache(store=store, reload_store_on_refresh=True)
        result = cache.refresh(NoStubClient([]), "acct", "acct")
        self.assertEqual(([r["name"] for r in result.recipes], result.pending), (["Banana Bread"], 1))

    def test_first_recipe_survives_restart_while_worker_is_running(self):
        store = SpyStore()
        fetching_second = threading.Event()
        release_second = threading.Event()
        client = FakeClient([recipe("A", "A"), recipe("B", "B")])

        def pause_on_second(client, uid, timeout):
            if uid == "B":
                fetching_second.set()
                release_second.wait()
            return client.get_recipe(uid)

        cache = RecipeCache(store=store, fetch=pause_on_second, fetch_interval=0,
                            checkpoint_every=100)
        cache.refresh(client, "acct", "acct")
        worker = cache._users["acct"].worker
        try:
            self.assertTrue(fetching_second.wait(2))
            self.assertEqual(store.saves, [1])
            restarted = make_cache(store=store)
            result = restarted.refresh(client, "acct", "acct")
            self.assertEqual((len(result.recipes), result.pending), (1, 1))
        finally:
            release_second.set()
            worker.join(2)

    def test_checkpoints_are_batched_after_early_progress(self):
        store = SpyStore()
        client = FakeClient([recipe(str(i), f"R{i}") for i in range(36)])
        cache = make_cache(store=store)
        cache.refresh(client, "acct", "acct")
        cache.run_until_idle("acct")
        self.assertEqual(store.saves, [*range(1, 11), 35, 36])

    def test_without_account_nothing_is_stored(self):
        store = SpyStore()
        cache = make_cache(store=store)
        cache.refresh(FakeClient([recipe("A", "A")]), "k")
        cache.run_until_idle("k")
        self.assertEqual(store.saves, [])

    def test_forget_deletes_memory_and_storage(self):
        store = SpyStore()
        cache = make_cache(store=store)
        client = FakeClient([recipe("A", "A")])
        cache.refresh(client, "acct", "acct")
        cache.run_until_idle("acct")
        cache.forget("acct", "acct")
        self.assertIsNone(store.load("acct"))
        self.assertEqual(cache.refresh(client, "acct", "acct").pending, 1)

    def test_users_are_separate_and_lru_evicted(self):
        cache = make_cache(max_users=2)
        for key in ("u1", "u2"):
            cache.refresh(FakeClient([recipe(key, key)]), key)
            cache.run_until_idle(key)
        cache.refresh(FakeClient([recipe("u1", "u1")]), "u1")  # u1 is now most recent
        cache.refresh(FakeClient([recipe("u3", "u3")]), "u3")  # evicts u2
        self.assertEqual(cache.refresh(FakeClient([recipe("u2", "u2")]), "u2").pending, 1)

    def test_background_worker_runs_on_its_own(self):
        cache = RecipeCache(fetch=fetch, fetch_interval=0)
        client = FakeClient([recipe(str(i), f"R{i}") for i in range(20)])
        cache.refresh(client, "k")
        deadline = time.monotonic() + 5
        while cache.refresh(client, "k").pending and time.monotonic() < deadline:
            time.sleep(0.01)
        self.assertEqual(sorted(client.fetches), sorted(str(i) for i in range(20)))  # each fetched once

    def test_stalled_stub_sync_searches_existing_index(self):
        clock = FakeClock()
        cache = make_cache(clock=clock)
        client = FakeClient([recipe("A", "A")])
        cache.refresh(client, "k")
        cache.run_until_idle("k")
        clock.now = 31
        client.list_error = TimeoutError("stalled")
        self.assertEqual([r["uid"] for r in cache.refresh(client, "k").recipes], ["A"])
        with self.assertRaises(RuntimeError):  # nothing to fall back on
            make_cache().refresh(client, "other")


class FindRecipesTests(unittest.TestCase):
    def setUp(self):
        self.client = FakeClient([
            recipe("1", "Chicken Pot Pie", "2 cups chicken\n1 leek", ["CAT-DINNER"], rating=4),
            recipe("2", "Lemon Chicken", "1 lb chicken\n2 lemons", ["cat-dinner"], rating=5, on_favorites=True),
            recipe("3", "Leek and Potato Soup", "3 leeks\n4 potatoes", ["CAT-SOUP"]),
            recipe("4", "Banana Bread", "3 bananas", ["Baking"], cookbook_uid="BOOK-BAKE", total_time="1 hr"),
            recipe("5", "Old Chicken Thing", "chicken", in_trash=True),
        ])
        self.cache = make_cache()
        self.cache.refresh(self.client, "k")
        self.cache.run_until_idle("k")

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

    def test_note_while_indexing_with_estimate(self):
        result = tasks.find_recipes(self.client, make_cache(), "fresh")
        self.assertEqual(result["recipes"], [])
        self.assertIn("5 more will be searchable in about 1 min", result["note"])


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
