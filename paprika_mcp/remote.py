"""Remote (hosted) Paprika MCP server for FastMCP Cloud / claude.ai connectors.

Hosted entrypoint: ``paprika_remote.py:mcp`` (repo root), which imports this module.

No Paprika credentials live on the server. Each user signs in through the OAuth
login page served by ``PaprikaOAuthProvider``; their Paprika token travels inside
the sealed access token and is recovered per request.

Required environment:
- ``PAPRIKA_MCP_SECRET``: at least 32 random characters, used to seal OAuth tokens.
- ``PAPRIKA_MCP_BASE_URL``: this server's public URL, e.g. https://paprika-mcp.fastmcp.app
"""

import os

from fastmcp import FastMCP
from fastmcp.server.dependencies import get_access_token
from pydantic import BaseModel, Field

from . import tasks
from .client import PaprikaClient
from .oauth import PAPRIKA_TOKEN_CLAIM, PaprikaOAuthProvider
from .recipe_cache import RecipeCache, cache_key

auth = PaprikaOAuthProvider(
    base_url=os.environ.get("PAPRIKA_MCP_BASE_URL", "http://localhost:8000"),
    secret=os.environ["PAPRIKA_MCP_SECRET"],
)

mcp = FastMCP("Unofficial Paprika MCP", auth=auth)


recipe_cache = RecipeCache()


def _paprika_token() -> str:
    access_token = get_access_token()
    paprika_token = (access_token.claims or {}).get(PAPRIKA_TOKEN_CLAIM) if access_token else None
    if not paprika_token:
        raise RuntimeError("Not signed in to Paprika; reconnect the Paprika connector.")
    return paprika_token


def _client() -> PaprikaClient:
    return PaprikaClient(token=_paprika_token())


READ_ONLY = {"readOnlyHint": True, "openWorldHint": True}
WRITE = {"readOnlyHint": False, "destructiveHint": False, "openWorldHint": True}


class GroceryItemInput(BaseModel):
    name: str = Field(description="Item name as it should appear on the list, e.g. 'Milk'.")
    quantity: str = Field(default="", description="Optional amount, e.g. '2 gallons'.")
    note: str = Field(default="", description="Optional note, e.g. 'organic'.")


@mcp.tool(annotations=READ_ONLY)
def get_sync_status() -> dict:
    """Check the Paprika connection and get per-resource change counters.

    The counters increment on every modification; they are not item counts.
    Useful mainly to confirm the account is reachable.
    """
    return _client().get_sync_status()


@mcp.tool(annotations=READ_ONLY)
def get_week_plan(start_date: str | None = None, days: int = 7) -> list[dict]:
    """Show the meal plan day by day, e.g. "what's for dinner this week?".

    Returns every day in the range (empty days included) with its meals in
    breakfast/lunch/dinner/snack order. Meals linked to a recipe include a
    recipe_uid for get_recipe.

    Args:
        start_date: First day, YYYY-MM-DD. Pass the user's local date when known;
            defaults to today on the server (UTC).
        days: Number of days to show, 1-31 (default 7).
    """
    return tasks.get_week_plan(_client(), start_date=start_date, days=days)


@mcp.tool(annotations=READ_ONLY)
def find_recipes(
    query: str | None = None,
    ingredients: list[str] | None = None,
    category: str | None = None,
    cookbook: str | None = None,
    favorites_only: bool = False,
    limit: int = 20,
) -> dict:
    """Search all recipes, e.g. "chicken recipes", "something with leeks and potatoes".

    Every filter given must match. Returns short summaries (uid, name, cookbook,
    categories, rating, total time); pass a uid to get_recipe for the full recipe.

    The first search in a while indexes the account's recipes, which can take a
    few calls for large libraries: if the result has a "note" saying indexing is
    still in progress, search again to cover the remaining recipes.

    Args:
        query: Words that must all appear in the recipe name.
        ingredients: Ingredient words that must all appear, e.g. ["leek", "potato"].
        category: Category name, e.g. "Dinner".
        cookbook: Cookbook name (partial names work); omit to search all cookbooks.
        favorites_only: Only recipes marked as favorites.
        limit: Maximum results, 1-50 (default 20).
    """
    token = _paprika_token()
    return tasks.find_recipes(
        PaprikaClient(token=token), recipe_cache, cache_key(token),
        query=query, ingredients=ingredients, category=category,
        cookbook=cookbook, favorites_only=favorites_only, limit=limit,
    )


@mcp.tool(annotations=READ_ONLY)
def get_recipe(uid: str) -> dict:
    """Read a recipe: ingredients and directions as lists, plus servings, times, difficulty,
    rating (absent when unrated), favorite, cookbook, categories, nutrition, source and notes.

    Args:
        uid: Recipe UID from find_recipes or a get_week_plan meal's recipe_uid.
    """
    return tasks.get_recipe(_client(), uid)


@mcp.tool(annotations=READ_ONLY)
def list_grocery_items(list_name: str | None = None, include_checked: bool = False) -> dict:
    """Show what's on a grocery list, grouped by aisle.

    Args:
        list_name: Grocery list name (case-insensitive, partial names work).
            Omit to use the default list. An unknown name returns the list names.
        include_checked: Also show items already checked off (default false).
    """
    return tasks.list_grocery_items(_client(), list_name=list_name, include_checked=include_checked)


@mcp.tool(annotations=WRITE)
def add_grocery_items(items: list[GroceryItemInput], list_name: str | None = None) -> dict:
    """Add one or more items to a grocery list in a single step.

    Items already on the list (and not checked off) are skipped instead of
    duplicated. Paprika assigns aisles automatically.

    Args:
        items: Items to add, each with a name and optional quantity and note.
        list_name: Grocery list name; omit for the default list.
    """
    return tasks.add_grocery_items(
        _client(), [item.model_dump() for item in items], list_name=list_name
    )


@mcp.tool(annotations=WRITE)
def add_recipe_to_grocery_list(
    uid: str,
    list_name: str | None = None,
    exclude: list[str] | None = None,
    skip_pantry_items: bool = False,
) -> dict:
    """Add a recipe's ingredients to a grocery list, linked to the recipe.

    Each ingredient line becomes an item with its quantity ("2 cups") and any
    prep note ("chopped"). Section headers are ignored and ingredients already on
    the list are skipped. Ingredients matching an in-stock pantry item are listed
    in in_pantry; they're still added unless skip_pantry_items is true.

    Args:
        uid: Recipe UID from find_recipes or get_week_plan.
        list_name: Grocery list name; omit for the default list.
        exclude: Ingredient words to leave out, e.g. ["salt", "olive oil"].
        skip_pantry_items: Leave out ingredients that are in stock in the pantry.
    """
    return tasks.add_recipe_to_grocery_list(
        _client(), uid, list_name=list_name, exclude=exclude, skip_pantry_items=skip_pantry_items
    )


@mcp.tool(annotations=WRITE)
def check_off_grocery_items(
    names: list[str], list_name: str | None = None, checked: bool = True
) -> dict:
    """Check items off a grocery list by name, or put them back with checked=false.

    Checking off is how Paprika removes items; it can always be undone.
    Names must match an item's full name (case-insensitive). Unmatched names
    are returned in not_found; call list_grocery_items to see exact names.

    Args:
        names: Item names to check off (or uncheck).
        list_name: Grocery list name; omit for the default list.
        checked: True to check off (default), False to uncheck.
    """
    return tasks.check_off_grocery_items(_client(), names, list_name=list_name, checked=checked)


if __name__ == "__main__":
    mcp.run(transport="http", host="127.0.0.1", port=8000)
