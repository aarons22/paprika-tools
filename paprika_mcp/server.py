from fastmcp import FastMCP

from . import tasks
from .client import PaprikaClient
from .config import get_settings, recipe_index_path, token_cache_path
from .icon import server_icons
from .photos import load_image
from .recipe_index import sync_recipe_index
from .recipe_cache import RecipeCache
from .recipe_suggestions import find_recipes_for_leftovers as suggest_leftovers, find_recipes_using as suggest_using

mcp = FastMCP("Paprika Recipe Manager", icons=server_icons())
recipe_cache = RecipeCache()

MEAL_TYPES = {0: "Breakfast", 1: "Lunch", 2: "Dinner", 3: "Snack"}


def _client() -> PaprikaClient:
    settings = get_settings()
    return PaprikaClient(
        email=settings.paprika_email,
        password=settings.paprika_password,
        token_cache_path=token_cache_path(),
    )


@mcp.tool()
def get_sync_status() -> dict:
    """Get sync status counters for all Paprika resource types.

    Returns change counters (not total counts) that increment on each
    modification. Useful for detecting which resource types have changed
    since the last sync.
    """
    return _client().get_sync_status()


@mcp.tool()
def list_recipes() -> list[dict]:
    """List all recipes as lightweight {uid, hash} pairs.

    Returns only uid and hash for each recipe — not full recipe data.
    Use get_recipe(uid) to fetch complete details for a specific recipe.
    The hash field can be used to detect changes without re-fetching unchanged recipes.
    """
    return _client().list_recipes()


@mcp.tool()
def list_cookbook_recipes(
    cookbook_uid: str,
    category: str | None = None,
    name_query: str | None = None,
    include_trash: bool = False,
    limit: int = 100,
    offset: int = 0,
) -> dict:
    """Browse recipe summaries within one cookbook.

    The first call builds a local index by fetching all recipe details. Later
    calls fetch only recipes whose sync hashes changed. Results are sorted by
    name and paginated.

    Args:
        cookbook_uid: Cookbook UID from list_cookbooks, including the default.
        category: Optional category name within that cookbook.
        name_query: Optional case-insensitive name substring.
        include_trash: Include deleted recipes when true.
        limit: Maximum summaries to return, from 1 to 500.
        offset: Number of matching summaries to skip.
    """
    if not 1 <= limit <= 500:
        raise ValueError("limit must be between 1 and 500")
    if offset < 0:
        raise ValueError("offset must be non-negative")
    client = _client()
    books = client.list_cookbooks()
    book = next((b for b in books if str(b.get("uid", "")).lower() == cookbook_uid.lower()), None)
    if book is None:
        raise ValueError("cookbook_uid does not match a cookbook")
    indexed, refreshed = sync_recipe_index(client, recipe_index_path())
    target_uid = None if book.get("is_default") else cookbook_uid.lower()
    recipes = [r for r in indexed if (None if r.get("cookbook_uid") is None
               else str(r["cookbook_uid"]).lower()) == target_uid]
    if not include_trash:
        recipes = [r for r in recipes if not r.get("in_trash")]
    if category is not None:
        recipes = [r for r in recipes if category.casefold() in
                   {str(name).casefold() for name in (r.get("categories") or [])}]
    if name_query is not None:
        recipes = [r for r in recipes if name_query.casefold() in str(r.get("name") or "").casefold()]
    recipes.sort(key=lambda r: (str(r.get("name") or "").casefold(), str(r.get("uid") or "")))
    return {"total": len(recipes), "offset": offset, "limit": limit,
            "refreshed": refreshed, "recipes": recipes[offset:offset + limit]}


@mcp.tool()
def get_recipe(uid: str) -> dict:
    """Get full details for a specific recipe by its UID.

    Returns the complete recipe object including name, ingredients, directions,
    notes, nutrition, timing, rating, categories, cookbook_uid, source, and metadata.

    Args:
        uid: The recipe's unique identifier (uppercase UUID4 format).
    """
    return _client().get_recipe(uid)


@mcp.tool()
def create_recipe(
    name: str, ingredients: str = "", directions: str = "",
    description: str = "", notes: str = "", servings: str = "",
    prep_time: str = "", cook_time: str = "", categories: list[str] | None = None,
    cookbook_uid: str | None = None, source: str = "", source_url: str = "",
) -> dict:
    """Create a recipe. Use list_cookbooks for an optional cookbook_uid.

    Ingredients and directions are newline-separated text. Omit cookbook_uid
    for the default cookbook. Returns the complete saved recipe and its UID.
    """
    return _client().create_recipe(
        name, ingredients, directions, description, notes, servings,
        prep_time, cook_time, categories, cookbook_uid, source, source_url,
    )


@mcp.tool()
def update_recipe(uid: str, changes: dict) -> dict:
    """Update selected recipe fields without losing the other fields.

    Fetches the complete current recipe, applies changes, and sends the full
    record required by Paprika. Use get_recipe to inspect the recipe first.
    Editable fields include name, ingredients, directions, notes, categories,
    cookbook_uid, times, rating, favorite and in_trash.
    """
    return _client().update_recipe(uid, changes)


@mcp.tool()
def set_recipe_photo(
    uid: str, image_url: str | None = None, image_base64: str | None = None,
    file_path: str | None = None,
) -> dict:
    """Set a recipe's main photo (added to its gallery, with a square thumbnail).

    Give exactly one source: image_url (a public http(s) image), image_base64
    (raw base64 or a data: URL) or file_path (a local image file). Any common
    image format works; it is converted to a JPEG of at most 2048px a side.
    """
    return _client().set_recipe_photo(uid, load_image(image_url, image_base64, file_path))


@mcp.tool()
def find_recipes_using(
    ingredients: list[str], exclude_recipe_uids: list[str] | None = None, limit: int = 10,
) -> dict:
    """Find recipes using any named ingredient; show matching ingredient lines.

    Exclude known planned recipe UIDs with exclude_recipe_uids. Results may be
    incomplete while the background recipe index is building.
    """
    return suggest_using(_client(), recipe_cache, "local", ingredients,
                         exclude_recipe_uids=exclude_recipe_uids, limit=limit)


@mcp.tool()
def find_recipes_for_leftovers(
    recipe_uid: str, ingredients: list[str] | None = None,
    exclude_recipe_uids: list[str] | None = None, limit: int = 5,
) -> dict:
    """Suggest different dishes for possible extras from a chosen recipe.

    Optionally focus on named ingredients and exclude planned recipe UIDs.
    Actual leftovers and package sizes are unknown.
    """
    return suggest_leftovers(_client(), recipe_cache, "local", recipe_uid,
                             ingredients=ingredients, exclude_recipe_uids=exclude_recipe_uids,
                             limit=limit)


@mcp.tool()
def list_cookbooks() -> list[dict]:
    """List cookbooks with their UIDs, names, order, and default status.

    Use a cookbook UID to identify the cookbook referenced by a recipe's
    cookbook_uid field. Recipes in the default cookbook may have a null UID.
    """
    return _client().list_cookbooks()


@mcp.tool()
def create_cookbook(name: str, order_flag: int = 0) -> dict:
    """Create a non-default cookbook.

    Args:
        name: Cookbook display name; must not be blank.
        order_flag: Display ordering hint.
    """
    return _client().create_cookbook(name=name, order_flag=order_flag)


@mcp.tool()
def list_categories(cookbook_uid: str | None = None) -> list[dict]:
    """List recipe categories, optionally within one cookbook.

    Returns category uid, name, order_flag, parent_uid, and cookbook_uid.
    Recipe objects reference category names within their cookbook, not category UIDs.

    Args:
        cookbook_uid: Optional cookbook UID. When omitted, returns categories
            across all cookbooks. The default cookbook's UID is accepted even
            though its categories have null cookbook_uid in the sync response.
    """
    client = _client()
    categories = client.list_categories()
    if cookbook_uid is None:
        return categories
    requested_uid = cookbook_uid.lower()
    is_default = any(
        book.get("is_default") and str(book.get("uid", "")).lower() == requested_uid
        for book in client.list_cookbooks()
    )
    if is_default:
        return [category for category in categories if category.get("cookbook_uid") is None]
    return [
        category for category in categories
        if str(category.get("cookbook_uid", "")).lower() == requested_uid
    ]


@mcp.tool()
def list_pantry_locations() -> list[dict]:
    """List pantry locations with UIDs, display order, and default status."""
    return _client().list_pantry_locations()


@mcp.tool()
def list_pantry_items(location_uid: str | None = None, include_out_of_stock: bool = True) -> list[dict]:
    """List pantry items, optionally filtering by location and stock status.

    The default location's UID is accepted even though its items have a null
    location_uid in the sync response.
    """
    client = _client()
    items = client.list_pantry_items()
    if location_uid is not None:
        locations = client.list_pantry_locations()
        location = next((loc for loc in locations
                         if str(loc.get("uid", "")).lower() == location_uid.lower()), None)
        if location is None:
            raise ValueError("location_uid does not match a pantry location")
        target_uid = None if location.get("is_default") else location_uid.lower()
        items = [item for item in items if (None if item.get("location_uid") is None
                 else str(item["location_uid"]).lower()) == target_uid]
    if not include_out_of_stock:
        items = [item for item in items if item.get("in_stock")]
    return items


@mcp.tool()
def add_pantry_items(items: list[dict], location_name: str | None = None) -> dict:
    """Add items to a pantry location by name.

    Each item is {"name", "quantity"?, "note"?, "expiration_date"? (YYYY-MM-DD)}.
    Items already in that location and in stock are skipped; out-of-stock ones
    are put back in stock. location_name matches case-insensitively (partial
    names work); omit it for the default location.
    """
    return tasks.add_pantry_items(_client(), items, location_name=location_name)


@mcp.tool()
def remove_pantry_items(
    names: list[str], location_name: str | None = None, out_of_stock_only: bool = False
) -> dict:
    """Delete pantry items by full name (case-insensitive), or mark them out of stock.

    Without location_name every location is searched, but a name found in more
    than one location is left alone and returned in ambiguous.
    """
    return tasks.remove_pantry_items(
        _client(), names, location_name=location_name, out_of_stock_only=out_of_stock_only
    )


@mcp.tool()
def list_saved_searches() -> list[dict]:
    """List saved advanced recipe searches from Paprika 4."""
    return _client().list_saved_searches()


@mcp.tool()
def save_saved_search(
    name: str,
    rules: dict,
    sort_order: int = 0,
    order_flag: int = 0,
    uid: str | None = None,
) -> dict:
    """Create or update a Paprika 4 saved advanced search.

    Use list_saved_searches to inspect an existing rule tree. Rules must be an
    object with `match` (`all` or `any`) and a `nodes` list. Pass an existing
    UID to update that search; omit it to create a new one.
    """
    return _client().save_saved_search(name, rules, sort_order, order_flag, uid)


@mcp.tool()
def list_grocery_lists() -> list[dict]:
    """List all grocery lists.

    Returns each list's uid, name, order_flag, is_default, and reminders_list fields.
    Use the uid from this response to filter grocery items by list.
    """
    return _client().list_grocery_lists()


@mcp.tool()
def list_grocery_items(list_uid: str, include_checked: bool = False) -> list[dict]:
    """List grocery items for a specific grocery list.

    Returns items with name, quantity, ingredient, aisle, purchased status,
    recipe reference, and list membership.

    Args:
        list_uid: Grocery list UID to filter items.
        include_checked: Include checked/purchased items when true.
    """
    items = _client().list_grocery_items()
    items = [item for item in items if item.get("list_uid") == list_uid]
    if not include_checked:
        items = [item for item in items if not item.get("purchased")]
    return items


@mcp.tool()
def list_meal_plans(start_date: str | None = None, end_date: str | None = None) -> list[dict]:
    """List meal plan entries, optionally filtered by date range.

    Returns meal entries with name, date, meal type, and optional recipe reference.
    Each entry includes a human-readable meal_type_name field in addition to the
    numeric type field (0=Breakfast, 1=Lunch, 2=Dinner, 3=Snack).

    Args:
        start_date: Optional start date (YYYY-MM-DD) inclusive.
        end_date: Optional end date (YYYY-MM-DD) inclusive.
    """
    meals = _client().list_meal_plans()
    if start_date or end_date:
        from datetime import date

        start = date.fromisoformat(start_date) if start_date else None
        end = date.fromisoformat(end_date) if end_date else None

        filtered: list[dict] = []
        for meal in meals:
            meal_date_str = meal.get("date", "").split(" ")[0]
            try:
                meal_date = date.fromisoformat(meal_date_str)
            except Exception:
                continue
            if start and meal_date < start:
                continue
            if end and meal_date > end:
                continue
            filtered.append(meal)
        meals = filtered
    for meal in meals:
        meal["meal_type_name"] = MEAL_TYPES.get(meal.get("type"), "Unknown")
    return meals


@mcp.tool()
def get_meals_for_date(date: str) -> list[dict]:
    """Get meal plan entries for a specific date (YYYY-MM-DD).

    Returns meals scheduled on the given date with an added meal_type_name field.
    """
    meals = _client().list_meal_plans()
    filtered: list[dict] = []
    for meal in meals:
        meal_date = meal.get("date", "").split(" ")[0]
        if meal_date == date:
            meal["meal_type_name"] = MEAL_TYPES.get(meal.get("type"), "Unknown")
            filtered.append(meal)
    return filtered


@mcp.tool()
def list_meal_types() -> list[dict]:
    """List meal types (Breakfast, Lunch, Dinner, Snacks and any custom ones)."""
    return _client().list_meal_types()


@mcp.tool()
def plan_meals(meals: list[dict]) -> dict:
    """Put recipes or text-only meals on the meal plan in one call.

    Each meal is {"date" (YYYY-MM-DD), "meal"? (meal type name, default Dinner),
    "recipe_uid"?, "name"?}. Give recipe_uid to link a recipe (its name is used
    unless name is set), or just name for a text-only entry. A meal already
    planned for the same day and meal type is skipped and returned in
    already_planned.
    """
    return tasks.plan_meals(_client(), meals)


@mcp.tool()
def remove_planned_meals(date: str, names: list[str], meal: str | None = None) -> dict:
    """Take meals off one day's plan by name (the recipes are not touched).

    A name matches an entry's full name (case-insensitive) or a single entry
    containing it. meal narrows to one meal type, e.g. "Dinner". Unmatched or
    ambiguous names are returned with what is planned that day.
    """
    return tasks.remove_planned_meals(_client(), date, names, meal=meal)


@mcp.tool()
def list_menus() -> list[dict]:
    """List all reusable saved menus.

    Returns each menu's uid, name, notes, number of days, and display order.
    Use list_menu_items(menu_uid) to retrieve the meals in a specific menu.
    """
    return _client().list_menus()


@mcp.tool()
def list_menu_items(menu_uid: str | None = None) -> list[dict]:
    """List items from reusable saved menus.

    Args:
        menu_uid: Optional menu UID. When omitted, returns items from every menu.
    """
    items = _client().list_menu_items()
    if menu_uid is not None:
        items = [item for item in items if item.get("menu_uid") == menu_uid]
    return items


@mcp.tool()
def create_menu(
    name: str,
    days: int,
    notes: str = "",
    order_flag: int = 0,
) -> dict:
    """Create a reusable saved menu.

    Args:
        name: Menu display name.
        days: Number of days in the menu; must be at least 1.
        notes: Optional free-text notes.
        order_flag: Display ordering hint.
    """
    return _client().create_menu(name=name, days=days, notes=notes, order_flag=order_flag)


@mcp.tool()
def add_menu_item(
    menu_uid: str,
    name: str,
    day: int,
    recipe_uid: str | None = None,
    order_flag: int = 0,
    type_uid: str = "",
    scale: str | None = None,
    is_ingredient: bool = False,
) -> dict:
    """Add a recipe or text-only meal to a reusable saved menu.

    Args:
        menu_uid: UID of the containing menu.
        name: Menu item display name.
        day: One-based day position within the menu.
        recipe_uid: Optional recipe UID; omit for a text-only menu item.
        order_flag: Display order within the day.
        type_uid: Optional Paprika meal-type UID.
        scale: Optional serving-size scale.
        is_ingredient: Whether the entry represents an ingredient.
    """
    return _client().create_menu_item(
        menu_uid=menu_uid,
        name=name,
        day=day,
        recipe_uid=recipe_uid,
        order_flag=order_flag,
        type_uid=type_uid,
        scale=scale,
        is_ingredient=is_ingredient,
    )


@mcp.tool()
def add_grocery_item(
    list_uid: str,
    name: str,
    quantity: str | None = None,
    instruction: str | None = None,
    purchased: bool = False,
    ingredient: str | None = None,
    order_flag: int = 0,
    separate: bool = False,
    recipe_uid: str | None = None,
) -> dict:
    """Add a grocery item to a specific list.

    Requires list_uid. If ingredient is not provided, it defaults to name.lower().
    """
    return _client().create_grocery_item(
        list_uid=list_uid,
        name=name,
        quantity=quantity,
        instruction=instruction,
        purchased=purchased,
        ingredient=ingredient,
        order_flag=order_flag,
        separate=separate,
        recipe_uid=recipe_uid,
    )


def main() -> None:
    settings = get_settings()
    mcp.run(transport="http", host="127.0.0.1", port=settings.paprika_port)


if __name__ == "__main__":
    main()
