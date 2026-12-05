"""Remote (hosted) Paprika MCP server for FastMCP Cloud / claude.ai connectors.

Hosted entrypoint: ``paprika_remote.py:mcp`` (repo root), which imports this module.

No Paprika credentials live on the server. Each user signs in through the OAuth
login page served by ``PaprikaOAuthProvider``; their Paprika token travels inside
the sealed access token and is recovered per request.

Required environment:
- ``PAPRIKA_MCP_SECRET``: at least 32 random characters, used to seal OAuth tokens
  and to derive the recipe-index encryption keys.
- ``PAPRIKA_MCP_BASE_URL``: this server's public URL, e.g. https://paprika-mcp.fastmcp.app

Optional, to keep each user's encrypted recipe index across restarts (all three):
- ``PAPRIKA_MCP_KV_ACCOUNT_ID``: Cloudflare account ID.
- ``PAPRIKA_MCP_KV_NAMESPACE_ID``: KV namespace ID.
- ``PAPRIKA_MCP_KV_API_TOKEN``: Cloudflare API token with Workers KV Storage edit access.
Without them the index lives only in memory and is rebuilt after every restart.
"""

import logging
import os

from fastmcp import FastMCP
from fastmcp.server.dependencies import get_access_token
from pydantic import BaseModel, Field

from . import tasks
from .client import PaprikaClient
from .icon import server_icons
from .index_dispatch import IndexDispatcher
from .index_store import INDEX_TTL_SECONDS, CloudflareKVIndexStore
from .photos import load_image
from .oauth import ACCOUNT_CLAIM, PAPRIKA_TOKEN_CLAIM, PaprikaOAuthProvider
from .recipe_cache import RecipeCache
from .recipe_suggestions import find_recipes_for_leftovers as suggest_leftovers, find_recipes_using as suggest_using

logging.getLogger("paprika_mcp").setLevel(logging.INFO)

_secret = os.environ["PAPRIKA_MCP_SECRET"]
_kv = [os.environ.get(f"PAPRIKA_MCP_KV_{name}") for name in ("ACCOUNT_ID", "NAMESPACE_ID", "API_TOKEN")]
_index_secret = os.environ.get("PAPRIKA_MCP_INDEX_SECRET")
_index_worker_url = os.environ.get("PAPRIKA_MCP_INDEX_WORKER_URL")
if any(_kv) and not all(_kv):
    raise RuntimeError("Set all of PAPRIKA_MCP_KV_ACCOUNT_ID, _NAMESPACE_ID and _API_TOKEN, or none.")
if bool(_index_secret) != bool(_index_worker_url) or (_index_secret and not all(_kv)):
    raise RuntimeError("Set PAPRIKA_MCP_INDEX_SECRET and _INDEX_WORKER_URL together with Cloudflare KV.")
if _index_secret and len(_index_secret) < 32:
    raise RuntimeError("PAPRIKA_MCP_INDEX_SECRET must be at least 32 characters.")
index_store = (
    CloudflareKVIndexStore(
        secret=_index_secret or _secret, workflow_format=bool(_index_secret),
        cf_account_id=_kv[0], namespace_id=_kv[1], api_token=_kv[2],
    )
    if all(_kv)
    else None
)
index_dispatcher = (
    IndexDispatcher(url=_index_worker_url, secret=_index_secret)
    if _index_secret and _index_worker_url and index_store else None
)

auth = PaprikaOAuthProvider(
    base_url=os.environ.get("PAPRIKA_MCP_BASE_URL", "http://localhost:8000"),
    secret=_secret,
    stores_recipe_index=index_store is not None,
    start_index=index_dispatcher.start if index_dispatcher else None,
)

_DAYS = INDEX_TTL_SECONDS // 86400
_STORAGE_INSTRUCTIONS = (
    f" To make recipe search fast, this server stores an encrypted index of the user's recipes"
    f" (names, categories, ratings, times, ingredient text) in Cloudflare storage run by the server's"
    f" operator, not by Paprika. The operator can decrypt it. It is deleted {_DAYS} days after"
    f" its last update, or immediately via delete_my_stored_data."
    + (" An encrypted Paprika token is kept in Cloudflare for daily recipe sync; it stops"
       f" working {_DAYS} days after connection and is then removed. The operator can decrypt it."
       " delete_my_stored_data removes it immediately." if index_dispatcher else "")
    if index_store is not None
    else " Recipe search keeps a temporary in-memory index that is never written to storage."
)

mcp = FastMCP(
    "Unofficial Paprika MCP",
    auth=auth,
    icons=server_icons(),
    instructions=(
        "Unofficial connector for the Paprika Recipe Manager. It is not made, endorsed or supported by"
        " Paprika, and it uses Paprika's undocumented API, which may change or break."
        + _STORAGE_INSTRUCTIONS
        + " If the user asks what is stored or how their data is handled, explain this."
    ),
)


recipe_cache = RecipeCache(
    store=index_store, background=index_dispatcher is None,
    reload_store_on_refresh=index_dispatcher is not None,
)


def _paprika_token() -> str:
    access_token = get_access_token()
    paprika_token = (access_token.claims or {}).get(PAPRIKA_TOKEN_CLAIM) if access_token else None
    if not paprika_token:
        raise RuntimeError("Not signed in to Paprika; reconnect the Paprika connector.")
    return paprika_token


def _client() -> PaprikaClient:
    return PaprikaClient(token=_paprika_token())


def _account() -> str:
    """Account ID that keys the user's stored index."""
    access_token = get_access_token()
    account = (access_token.claims or {}).get(ACCOUNT_CLAIM) if access_token else None
    if not account:
        raise RuntimeError("Not signed in to Paprika; reconnect the Paprika connector.")
    return account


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


class MealInput(BaseModel):
    date: str = Field(description="Day to plan it on, YYYY-MM-DD.")
    meal: str = Field(default="Dinner", description="Meal type name, e.g. 'Breakfast', 'Lunch', 'Dinner', 'Snacks'.")
    recipe_uid: str | None = Field(default=None, description="Recipe UID from find_recipes to link the recipe.")
    name: str | None = Field(
        default=None,
        description="Text for a meal without a recipe, e.g. 'Leftovers'; with recipe_uid, overrides the recipe name.",
    )


@mcp.tool(annotations=WRITE)
def plan_meals(meals: list[MealInput]) -> dict:
    """Put recipes or text-only meals on the meal plan, e.g. "chili for dinner Thursday".

    Plan a whole week in one call. Give recipe_uid (from find_recipes) to link a
    recipe, or just a name for something like "Eat out". A meal already planned
    for the same day and meal type is skipped and returned in already_planned.
    Resolve relative days ("Thursday") to dates in the user's time zone first.

    Args:
        meals: Meals to plan, each with a date, optional meal type (default Dinner),
            and a recipe_uid or a name.
    """
    return tasks.plan_meals(_client(), [meal.model_dump() for meal in meals])


@mcp.tool(annotations={"readOnlyHint": False, "destructiveHint": True, "openWorldHint": True})
def remove_planned_meals(date: str, names: list[str], meal: str | None = None) -> dict:
    """Take meals off the meal plan for one day, by name.

    The recipe itself is not touched. To move a meal, remove it here and add it
    on the new day with plan_meals. A name matches an entry's full name
    (case-insensitive) or a single entry containing it; unmatched or ambiguous
    names are returned with what is planned that day.

    Args:
        date: The day, YYYY-MM-DD.
        names: Meal names to remove, as shown by get_week_plan.
        meal: Only remove from this meal type, e.g. "Dinner"; omit for any.
    """
    return tasks.remove_planned_meals(_client(), date, names, meal=meal)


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

    Paprika only lists recipe IDs, so the server indexes recipes in the
    background, at Paprika's rate limit of about one per second (around half an
    hour for a large library, the first time). Searches never wait for it: while
    it runs, the result has a "note" saying how many recipes aren't searchable
    yet. Tell the user results may be incomplete rather than concluding a recipe
    doesn't exist. The hosted index is stored encrypted between sessions; see
    delete_my_stored_data.

    Args:
        query: Words that must all appear in the recipe name.
        ingredients: Ingredient words that must all appear, e.g. ["leek", "potato"].
        category: Category name, e.g. "Dinner".
        cookbook: Cookbook name (partial names work); omit to search all cookbooks.
        favorites_only: Only recipes marked as favorites.
        limit: Maximum results, 1-50 (default 20).
    """
    account = _account()
    return tasks.find_recipes(
        _client(), recipe_cache, account,
        query=query, ingredients=ingredients, category=category,
        cookbook=cookbook, favorites_only=favorites_only, limit=limit, account=account,
    )


@mcp.tool(annotations=READ_ONLY)
def find_recipes_using(
    ingredients: list[str], exclude_recipe_uids: list[str] | None = None, limit: int = 10,
) -> dict:
    """Find recipes that use any named ingredient, such as cabbage or harissa.

    Shows the matching recipe ingredient lines. Pass UIDs from get_week_plan in
    exclude_recipe_uids to avoid suggesting meals already planned. Results may be
    incomplete while the recipe index is building.
    """
    account = _account()
    return suggest_using(_client(), recipe_cache, account, ingredients,
                         exclude_recipe_uids=exclude_recipe_uids, limit=limit, account=account)


@mcp.tool(annotations=READ_ONLY)
def find_recipes_for_leftovers(
    recipe_uid: str, ingredients: list[str] | None = None,
    exclude_recipe_uids: list[str] | None = None, limit: int = 5,
) -> dict:
    """Find different dishes for ingredients that may be left after a chosen recipe.

    Omit ingredients to consider non-staple, non-protein ingredients in the source;
    name one or more to focus the search (for example, black olives). Suggestions
    show matching ingredient lines and a simple variety assessment. Actual leftovers
    and package sizes are unknown. Pass planned recipe UIDs to exclude them.
    """
    account = _account()
    return suggest_leftovers(_client(), recipe_cache, account, recipe_uid,
                             ingredients=ingredients, exclude_recipe_uids=exclude_recipe_uids,
                             limit=limit, account=account)


@mcp.tool(annotations={"readOnlyHint": False, "destructiveHint": True, "idempotentHint": True,
                       "openWorldHint": False})
async def delete_my_stored_data() -> dict:
    """Delete the recipe search index this server keeps for the user.

    Removes the encrypted index from storage and from memory and stops any
    indexing in progress. With durable indexing it also deletes the stored
    Paprika token used for daily sync; indexing starts again only after the
    user reconnects. Otherwise the next find_recipes call starts a fresh index;
    to stop that, remove the connector instead. Nothing in the user's Paprika
    account changes.
    """
    account = _account()
    if index_dispatcher:
        await index_dispatcher.delete(account)
    recipe_cache.forget(account, account)
    stored = "the encrypted index in storage and " if index_store is not None else ""
    if index_dispatcher:
        stored = "the encrypted index and stored Paprika token, stopped daily sync, and deleted "
    return {"deleted": f"Deleted {stored}the in-memory index. Your Paprika account is unchanged."}


@mcp.tool(annotations=READ_ONLY)
def get_recipe(uid: str) -> dict:
    """Read a recipe: ingredients and directions as lists, plus servings, times, difficulty,
    rating (absent when unrated), favorite, cookbook, categories, nutrition, source and notes.

    Args:
        uid: Recipe UID from find_recipes or a get_week_plan meal's recipe_uid.
    """
    return tasks.get_recipe(_client(), uid)


@mcp.tool(annotations=WRITE)
def create_recipe(
    name: str, ingredients: str = "", directions: str = "",
    description: str = "", notes: str = "", servings: str = "",
    prep_time: str = "", cook_time: str = "", categories: list[str] | None = None,
    cookbook_uid: str | None = None, source: str = "", source_url: str = "",
) -> dict:
    """Create a recipe and return its UID and submitted record.

    Ingredients and directions are newline-separated text. Use list_cookbooks
    to get a cookbook_uid, or omit it for the default cookbook. Read the new
    recipe with get_recipe(uid); hosted search can lag until its next index sync.
    """
    return _client().create_recipe(
        name, ingredients, directions, description, notes, servings,
        prep_time, cook_time, categories, cookbook_uid, source, source_url,
    )


@mcp.tool(annotations={"readOnlyHint": False, "destructiveHint": True, "openWorldHint": True})
def update_recipe(uid: str, changes: dict) -> dict:
    """Change selected fields of an existing recipe by UID.

    Use get_recipe to inspect it first. Supported fields include name,
    ingredients, directions, notes, categories, cookbook_uid, times, rating,
    on_favorites and in_trash. Other fields are preserved. Read changes with
    get_recipe(uid); hosted search can lag until its next index sync.
    """
    return _client().update_recipe(uid, changes)


@mcp.tool(annotations={"readOnlyHint": False, "destructiveHint": True, "openWorldHint": True})
def set_recipe_photo(uid: str, image_url: str | None = None, image_base64: str | None = None) -> dict:
    """Set a recipe's main photo (added to its gallery, with a square thumbnail).

    Give exactly one source: image_url (a public http(s) image, e.g. from the
    recipe's web page) or image_base64 (raw base64 or a data: URL). Any common
    image format works; it is converted to a JPEG of at most 2048px a side.
    """
    return _client().set_recipe_photo(uid, load_image(image_url, image_base64))


@mcp.tool(annotations=READ_ONLY)
def list_cookbooks() -> list[dict]:
    """List cookbooks with their UIDs, names and default status."""
    return _client().list_cookbooks()


@mcp.tool(annotations=WRITE)
def create_cookbook(name: str, order_flag: int = 0) -> dict:
    """Create a non-default cookbook and return its UID."""
    return _client().create_cookbook(name, order_flag)


@mcp.tool(annotations=READ_ONLY)
def list_categories(cookbook_uid: str | None = None) -> list[dict]:
    """List recipe categories, optionally in one cookbook by UID.

    Use list_cookbooks for UIDs. The default cookbook's categories have a null
    cookbook_uid in Paprika's sync response.
    """
    client = _client()
    categories = client.list_categories()
    if cookbook_uid is None:
        return categories
    books = client.list_cookbooks()
    book = next((b for b in books if str(b.get("uid", "")).lower() == cookbook_uid.lower()), None)
    if book is None:
        raise ValueError("cookbook_uid does not match a cookbook")
    target = None if book.get("is_default") else cookbook_uid.lower()
    return [c for c in categories if (str(c.get("cookbook_uid")).lower()
            if c.get("cookbook_uid") else None) == target]


@mcp.tool(annotations=READ_ONLY)
def list_saved_searches() -> list[dict]:
    """List Paprika 4 saved advanced recipe searches and their rule trees."""
    return _client().list_saved_searches()


@mcp.tool(annotations=WRITE)
def save_saved_search(
    name: str, rules: dict, sort_order: int = 0,
    order_flag: int = 0, uid: str | None = None,
) -> dict:
    """Create or update a saved advanced search.

    Use list_saved_searches to inspect rule syntax. Pass its UID to update;
    omit uid to create. Rules need match ('all' or 'any') and nodes (list).
    """
    return _client().save_saved_search(name, rules, sort_order, order_flag, uid)


@mcp.tool(annotations=READ_ONLY)
def list_menus() -> list[dict]:
    """List reusable saved menus with their UIDs, names and day counts."""
    return _client().list_menus()


@mcp.tool(annotations=READ_ONLY)
def list_menu_items(menu_uid: str | None = None) -> list[dict]:
    """List saved-menu items, optionally within one menu by UID."""
    items = _client().list_menu_items()
    return [item for item in items if item.get("menu_uid") == menu_uid] if menu_uid else items


@mcp.tool(annotations=WRITE)
def create_menu(name: str, days: int, notes: str = "", order_flag: int = 0) -> dict:
    """Create a reusable saved menu and return its UID."""
    return _client().create_menu(name, days, notes, order_flag)


@mcp.tool(annotations=WRITE)
def add_menu_item(
    menu_uid: str, name: str, day: int, recipe_uid: str | None = None,
    order_flag: int = 0, type_uid: str = "", scale: str | None = None,
    is_ingredient: bool = False,
) -> dict:
    """Add a recipe or text-only entry to a saved menu by menu UID."""
    return _client().create_menu_item(
        menu_uid, name, day, recipe_uid, order_flag, type_uid, scale, is_ingredient,
    )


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


class PantryItemInput(BaseModel):
    name: str = Field(description="Ingredient name, e.g. 'black beans'.")
    quantity: str = Field(default="", description="Optional amount on hand, e.g. '3 cans'.")
    note: str = Field(default="", description="Optional note.")
    expiration_date: str | None = Field(default=None, description="Optional expiration date, YYYY-MM-DD.")


@mcp.tool(annotations=READ_ONLY)
def list_pantry_items(location_name: str | None = None, include_out_of_stock: bool = False) -> dict:
    """Show what's in the pantry, grouped by location (e.g. Pantry, Freezer).

    Args:
        location_name: Pantry location name (case-insensitive, partial names work).
            Omit for every location. An unknown name returns the location names.
        include_out_of_stock: Also show items marked out of stock (default false).
    """
    return tasks.list_pantry_items(
        _client(), location_name=location_name, include_out_of_stock=include_out_of_stock
    )


@mcp.tool(annotations=WRITE)
def add_pantry_items(items: list[PantryItemInput], location_name: str | None = None) -> dict:
    """Add one or more items to a pantry location in a single step.

    Items already in that location and in stock are skipped. Items there but
    marked out of stock are put back in stock instead of duplicated.

    Args:
        items: Items to add, each with a name and optional quantity, note and expiration date.
        location_name: Pantry location name, e.g. "Freezer"; omit for the default location.
    """
    return tasks.add_pantry_items(
        _client(), [item.model_dump() for item in items], location_name=location_name
    )


@mcp.tool(annotations={"readOnlyHint": False, "destructiveHint": True, "openWorldHint": True})
def remove_pantry_items(
    names: list[str], location_name: str | None = None, out_of_stock_only: bool = False
) -> dict:
    """Remove items from the pantry by name, or just mark them out of stock.

    Removing deletes the item from Paprika. With out_of_stock_only the item stays
    in the pantry marked out of stock, which add_pantry_items can undo.
    Names must match the item's full name (case-insensitive); call
    list_pantry_items to see exact names. Unmatched names are returned in
    not_found. Without location_name, a name found in more than one location is
    left alone and returned in ambiguous.

    Args:
        names: Pantry item names to remove.
        location_name: Pantry location to remove from; omit to search all locations.
        out_of_stock_only: Mark out of stock instead of deleting (default false).
    """
    return tasks.remove_pantry_items(
        _client(), names, location_name=location_name, out_of_stock_only=out_of_stock_only
    )


if __name__ == "__main__":
    mcp.run(transport="http", host="127.0.0.1", port=8000)
