import json

from paprika_mcp.recipe_cache import RecipeCache

from .conftest import make_recipe


def recipe_gets(fake):
    return [r for r in fake.requests if r.method == "GET" and "/sync/recipe/" in r.url.path]


def test_first_refresh_fetches_everything_then_only_changes(client, fake, tmp_path):
    fake.add(make_recipe("A", "Apple pie"))
    fake.add(make_recipe("B", "Bread"))
    cache = RecipeCache(tmp_path / "cache.json")

    names = sorted(r["name"] for r in cache.all_recipes(client))
    assert names == ["Apple pie", "Bread"]
    assert len(recipe_gets(fake)) == 2

    # Nothing changed: only the list call happens.
    cache.all_recipes(client)
    assert len(recipe_gets(fake)) == 2

    # One recipe changes hash: exactly one re-fetch.
    fake.recipes["B"]["name"] = "Banana bread"
    fake.recipes["B"]["hash"] = "hash-B2"
    names = sorted(r["name"] for r in cache.all_recipes(client))
    assert names == ["Apple pie", "Banana bread"]
    assert len(recipe_gets(fake)) == 3


def test_cache_persists_to_disk_and_drops_removed(client, fake, tmp_path):
    path = tmp_path / "cache.json"
    fake.add(make_recipe("A", "Apple pie"))
    fake.add(make_recipe("B", "Bread"))
    RecipeCache(path).all_recipes(client)
    assert set(json.loads(path.read_text())) == {"A", "B"}

    del fake.recipes["B"]
    fresh = RecipeCache(path)  # new process: loads from disk
    names = [r["name"] for r in fresh.all_recipes(client)]
    assert names == ["Apple pie"]
    assert len(recipe_gets(fake)) == 2  # A came from disk, nothing re-fetched
    assert set(json.loads(path.read_text())) == {"A"}


def test_trash_hidden_by_default(client, fake, tmp_path):
    fake.add(make_recipe("A", "Apple pie"))
    fake.add(make_recipe("T", "Trashed", in_trash=True))
    cache = RecipeCache(tmp_path / "cache.json")
    assert [r["uid"] for r in cache.all_recipes(client)] == ["A"]
    assert sorted(r["uid"] for r in cache.all_recipes(client, include_trash=True)) == ["A", "T"]


def test_invalidate_refetches_one(client, fake, tmp_path):
    fake.add(make_recipe("A", "Apple pie"))
    cache = RecipeCache(tmp_path / "cache.json")
    cache.all_recipes(client)
    cache.invalidate("A")
    cache.all_recipes(client)
    assert len(recipe_gets(fake)) == 2


def test_unreadable_cache_file_is_ignored(client, fake, tmp_path):
    path = tmp_path / "cache.json"
    path.write_text("{not json")
    fake.add(make_recipe("A", "Apple pie"))
    assert [r["uid"] for r in RecipeCache(path).all_recipes(client)] == ["A"]
