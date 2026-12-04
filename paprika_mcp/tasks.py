"""Task-shaped Paprika operations shared by the MCP servers.

Each function does one thing a person actually asks for ("what's for dinner
this week", "add milk to Costco", "check off eggs") and hides Paprika's sync
plumbing: UIDs, order flags, aisle assignment, and soft-delete flags. Lists
are referred to by name, with the default list used when none is given.

Functions take a ``PaprikaClient`` so they can be tested with a fake client.
"""

from __future__ import annotations

import re
import uuid
from datetime import date, timedelta
from typing import Any

from .client import PaprikaClient
from .recipe_cache import FETCH_INTERVAL_SECONDS, RecipeCache

MEAL_TYPES = {0: "Breakfast", 1: "Lunch", 2: "Dinner", 3: "Snack"}
NO_AISLE = "Other"
MAX_PLAN_DAYS = 31


class NotFoundError(ValueError):
    """A name didn't match anything; the message lists what does exist."""


# --- Grocery lists ---


def resolve_grocery_list(lists: list[dict], name: str | None) -> dict:
    """Pick a grocery list by name (case-insensitive), or the default list.

    Matches an exact name first, then a unique partial match. Raises
    NotFoundError naming the available lists when nothing (or too much) matches.
    """
    lists = [g for g in lists if not g.get("deleted")]
    if not lists:
        raise NotFoundError("This Paprika account has no grocery lists.")
    available = ", ".join(sorted(str(g.get("name")) for g in lists))
    if name is None or not name.strip():
        default = next((g for g in lists if g.get("is_default")), None)
        return default or sorted(lists, key=lambda g: g.get("order_flag") or 0)[0]
    wanted = name.strip().casefold()
    exact = [g for g in lists if str(g.get("name", "")).casefold() == wanted]
    if len(exact) == 1:
        return exact[0]
    partial = [g for g in lists if wanted in str(g.get("name", "")).casefold()]
    if len(partial) == 1:
        return partial[0]
    if len(exact) + len(partial) > 1:
        matches = ", ".join(sorted(str(g.get("name")) for g in (exact or partial)))
        raise NotFoundError(f"'{name}' matches more than one grocery list: {matches}.")
    raise NotFoundError(f"No grocery list named '{name}'. Lists: {available}.")


def _item_view(item: dict) -> dict[str, Any]:
    view: dict[str, Any] = {"name": item.get("name") or ""}
    if item.get("quantity"):
        view["quantity"] = item["quantity"]
    if item.get("instruction"):
        view["note"] = item["instruction"]
    if item.get("recipe"):
        view["recipe"] = item["recipe"]
    if item.get("purchased"):
        view["checked"] = True
    return view


def list_grocery_items(
    client: PaprikaClient, list_name: str | None = None, include_checked: bool = False
) -> dict[str, Any]:
    """Return one list's items grouped by aisle, unchecked items only by default."""
    grocery_list = resolve_grocery_list(client.list_grocery_lists(), list_name)
    items = [
        i
        for i in client.list_grocery_items()
        if i.get("list_uid") == grocery_list["uid"] and (include_checked or not i.get("purchased"))
    ]
    aisles: dict[str, list[dict]] = {}
    for item in sorted(items, key=lambda i: str(i.get("name") or "").casefold()):
        aisles.setdefault(item.get("aisle") or NO_AISLE, []).append(_item_view(item))
    ordered = dict(sorted(aisles.items(), key=lambda kv: (kv[0] == NO_AISLE, kv[0].casefold())))
    return {"list": grocery_list.get("name"), "count": len(items), "aisles": ordered}


def _new_grocery_record(
    list_uid: str,
    name: str,
    quantity: str = "",
    note: str = "",
    recipe_uid: str | None = None,
    recipe_name: str | None = None,
) -> dict:
    return {
        "uid": str(uuid.uuid4()).upper(),
        "recipe_uid": recipe_uid,
        "name": name,
        "order_flag": 0,
        "purchased": False,
        "aisle": "",  # Paprika assigns the aisle from the ingredient
        "ingredient": name.lower(),
        "recipe": recipe_name,
        "instruction": note,
        "quantity": quantity,
        "separate": False,
        "list_uid": list_uid,
    }


def _unchecked_names(client: PaprikaClient, list_uid: str) -> set[str]:
    return {
        str(i.get("name") or "").casefold()
        for i in client.list_grocery_items()
        if i.get("list_uid") == list_uid and not i.get("purchased")
    }


def add_grocery_items(
    client: PaprikaClient, items: list[dict], list_name: str | None = None
) -> dict[str, Any]:
    """Add items (each ``{name, quantity?, note?}``) to a list in one request.

    Items already on the list and unchecked are skipped rather than duplicated.
    Paprika assigns aisles itself from each item's name.
    """
    grocery_list = resolve_grocery_list(client.list_grocery_lists(), list_name)
    on_list = _unchecked_names(client, grocery_list["uid"])
    new_records: list[dict] = []
    added: list[str] = []
    skipped: list[str] = []
    for entry in items:
        name = str(entry.get("name") or "").strip()
        if not name:
            continue
        key = name.casefold()
        if key in on_list:
            skipped.append(name)
            continue
        on_list.add(key)
        new_records.append(
            _new_grocery_record(
                grocery_list["uid"],
                name,
                quantity=str(entry.get("quantity") or ""),
                note=str(entry.get("note") or ""),
            )
        )
        added.append(name)
    client.save_grocery_items(new_records)
    return {"list": grocery_list.get("name"), "added": added, "already_on_list": skipped}


def check_off_grocery_items(
    client: PaprikaClient,
    names: list[str],
    list_name: str | None = None,
    checked: bool = True,
) -> dict[str, Any]:
    """Check items off a list by name, or uncheck them with ``checked=False``.

    Checking off is Paprika's only way to remove an item, and it's reversible.
    Matches whole names case-insensitively; every matching item is updated.
    """
    grocery_list = resolve_grocery_list(client.list_grocery_lists(), list_name)
    candidates = [
        i
        for i in client.list_grocery_items()
        if i.get("list_uid") == grocery_list["uid"] and bool(i.get("purchased")) != checked
    ]
    by_name: dict[str, list[dict]] = {}
    for item in candidates:
        by_name.setdefault(str(item.get("name") or "").casefold(), []).append(item)

    updates: list[dict] = []
    changed: list[str] = []
    not_found: list[str] = []
    for name in names:
        matches = by_name.pop(name.strip().casefold(), None)
        if not matches:
            not_found.append(name)
            continue
        for item in matches:
            updates.append({**item, "purchased": checked})
        changed.append(matches[0].get("name") or name)
    client.save_grocery_items(updates)
    key = "checked_off" if checked else "unchecked"
    return {"list": grocery_list.get("name"), key: changed, "not_found": not_found}


# --- Meal plan ---


def _meal_date(meal: dict) -> date | None:
    try:
        return date.fromisoformat(str(meal.get("date", "")).split(" ")[0])
    except ValueError:
        return None


def get_week_plan(
    client: PaprikaClient, start_date: str | None = None, days: int = 7
) -> list[dict[str, Any]]:
    """Return each day in the range with its meals, including empty days."""
    if not 1 <= days <= MAX_PLAN_DAYS:
        raise ValueError(f"days must be between 1 and {MAX_PLAN_DAYS}")
    start = date.fromisoformat(start_date) if start_date else date.today()
    end = start + timedelta(days=days - 1)

    by_day: dict[date, list[dict]] = {}
    for meal in client.list_meal_plans():
        meal_day = _meal_date(meal)
        if meal_day is None or meal.get("deleted") or not start <= meal_day <= end:
            continue
        by_day.setdefault(meal_day, []).append(meal)

    plan = []
    for offset in range(days):
        day = start + timedelta(days=offset)
        meals = sorted(
            by_day.get(day, []),
            key=lambda m: (m.get("type") if isinstance(m.get("type"), int) else 99, m.get("order_flag") or 0),
        )
        entries = []
        for meal in meals:
            entry: dict[str, Any] = {
                "meal": MEAL_TYPES.get(meal.get("type"), "Other"),
                "name": meal.get("name") or "",
            }
            if meal.get("recipe_uid"):
                entry["recipe_uid"] = meal["recipe_uid"]
            entries.append(entry)
        plan.append({"date": day.isoformat(), "weekday": day.strftime("%A"), "meals": entries})
    return plan


# --- Recipes ---


def _lines(text: Any) -> list[str]:
    return [line.strip() for line in str(text or "").splitlines() if line.strip()]


def _category_lookup(client: PaprikaClient) -> dict[str, str]:
    """Category UID (lowercased) -> name."""
    return {
        str(c.get("uid", "")).lower(): str(c.get("name"))
        for c in client.list_categories()
        if c.get("uid") and c.get("name")
    }


def _category_names(values: Any, lookup: dict[str, str]) -> list[str]:
    """Recipes may reference categories by UID or by name; return names."""
    return [lookup.get(str(v).lower(), str(v)) for v in values or []]


def get_recipe(client: PaprikaClient, uid: str) -> dict[str, Any]:
    """Return a recipe as readable fields, dropping sync and photo plumbing."""
    recipe = client.get_recipe(uid)
    view: dict[str, Any] = {"uid": recipe.get("uid"), "name": recipe.get("name")}
    for key in ("description", "servings", "prep_time", "cook_time", "total_time", "difficulty",
                "source", "source_url", "notes"):
        if recipe.get(key):
            view[key] = recipe[key]
    if recipe.get("rating"):
        view["rating"] = recipe["rating"]
    if recipe.get("on_favorites"):
        view["favorite"] = True
    cookbooks = client.list_cookbooks()
    default_uid = next((b.get("uid") for b in cookbooks if b.get("is_default")), None)
    book_uid = _recipe_cookbook_uid(recipe, default_uid)
    book = next((b.get("name") for b in cookbooks if str(b.get("uid", "")).lower() == book_uid), None)
    if book:
        view["cookbook"] = book
    if recipe.get("categories"):
        view["categories"] = _category_names(recipe["categories"], _category_lookup(client))
    if recipe.get("nutritional_info"):
        view["nutrition"] = _lines(recipe["nutritional_info"])
    view["ingredients"] = _lines(recipe.get("ingredients"))
    view["directions"] = _lines(recipe.get("directions"))
    if recipe.get("in_trash"):
        view["in_trash"] = True
    return view


# --- Recipe search ---

MAX_SEARCH_RESULTS = 50


def _resolve_cookbook(cookbooks: list[dict], name: str) -> dict:
    wanted = name.strip().casefold()
    exact = [b for b in cookbooks if str(b.get("name", "")).casefold() == wanted]
    partial = exact or [b for b in cookbooks if wanted in str(b.get("name", "")).casefold()]
    if len(partial) == 1:
        return partial[0]
    available = ", ".join(sorted(str(b.get("name")) for b in cookbooks))
    if partial:
        raise NotFoundError(f"'{name}' matches more than one cookbook: {available}.")
    raise NotFoundError(f"No cookbook named '{name}'. Cookbooks: {available}.")


def _recipe_cookbook_uid(recipe: dict, default_uid: str | None) -> str | None:
    # Recipes in the default cookbook report cookbook_uid as null.
    uid = recipe.get("cookbook_uid")
    return str(uid).lower() if uid else (default_uid.lower() if default_uid else None)


def find_recipes(
    client: PaprikaClient,
    cache: RecipeCache,
    key: str,
    query: str | None = None,
    ingredients: list[str] | None = None,
    category: str | None = None,
    cookbook: str | None = None,
    favorites_only: bool = False,
    limit: int = 20,
    account: str | None = None,
) -> dict[str, Any]:
    """Search all recipes by name words, ingredients, category, cookbook, favorites.

    ``account`` lets the cache persist the index; see ``RecipeCache.refresh``.
    """
    if not 1 <= limit <= MAX_SEARCH_RESULTS:
        raise ValueError(f"limit must be between 1 and {MAX_SEARCH_RESULTS}")
    cookbooks = client.list_cookbooks()
    default_uid = next((b.get("uid") for b in cookbooks if b.get("is_default")), None)
    names = {str(b.get("uid", "")).lower(): b.get("name") for b in cookbooks}
    wanted_book = None
    if cookbook:
        wanted_book = str(_resolve_cookbook(cookbooks, cookbook).get("uid", "")).lower()

    refreshed = cache.refresh(client, key, account)
    words = [w for w in (query or "").casefold().split() if w]
    needed = [i.strip().casefold() for i in (ingredients or []) if i.strip()]
    wanted_category = category.strip().casefold() if category else None
    categories = _category_lookup(client)

    matches = []
    for recipe in refreshed.recipes:
        if recipe.get("in_trash"):
            continue
        name = str(recipe.get("name") or "")
        if words and not all(w in name.casefold() for w in words):
            continue
        if needed and not all(i in recipe.get("_ingredients", "") for i in needed):
            continue
        if wanted_category and wanted_category not in {
            c.casefold() for c in _category_names(recipe.get("categories"), categories)
        }:
            continue
        if wanted_book and _recipe_cookbook_uid(recipe, default_uid) != wanted_book:
            continue
        if favorites_only and not recipe.get("on_favorites"):
            continue
        matches.append(recipe)

    phrase = " ".join(words)
    matches.sort(
        key=lambda r: (
            not (phrase and str(r.get("name") or "").casefold().startswith(phrase)),
            -(r.get("rating") or 0),
            str(r.get("name") or "").casefold(),
        )
    )
    results = []
    for recipe in matches[:limit]:
        view: dict[str, Any] = {"uid": recipe.get("uid"), "name": recipe.get("name")}
        book = names.get(_recipe_cookbook_uid(recipe, default_uid) or "")
        if book:
            view["cookbook"] = book
        if recipe.get("categories"):
            view["categories"] = _category_names(recipe["categories"], categories)
        if recipe.get("rating"):
            view["rating"] = recipe["rating"]
        if recipe.get("total_time"):
            view["total_time"] = recipe["total_time"]
        if recipe.get("on_favorites"):
            view["favorite"] = True
        results.append(view)

    response: dict[str, Any] = {"total_matches": len(matches), "recipes": results}
    if refreshed.pending < 0 and cache.external_index:
        response["note"] = "Recipe indexing is starting. Results may be incomplete until it finishes."
    elif refreshed.pending:
        if cache.external_index:
            response["note"] = (
                f"Indexing in the background: searched the {len(refreshed.recipes)} recipes indexed so far; "
                f"{refreshed.pending} more remain. Results may be incomplete until indexing finishes."
            )
        else:
            minutes = max(1, round(refreshed.pending * FETCH_INTERVAL_SECONDS / 60))
            response["note"] = (
                f"Indexing in the background: searched the {len(refreshed.recipes)} recipes indexed so far; "
                f"{refreshed.pending} more will be searchable in about {minutes} min. Results may be incomplete "
                "until then, so if the recipe isn't found, say indexing is still in progress."
            )
    return response


# --- Recipe ingredients -> grocery list ---

_FRACTIONS = "¼½¾⅓⅔⅛⅜⅝⅞"
# Most specific first: "1 1/2", "1/2", "1.5" / "1½", "½".
_NUMBER = rf"(?:\d+\s+\d+/\d+|\d+/\d+|\d+(?:[.,]\d+)?(?:\s*[{_FRACTIONS}])?|[{_FRACTIONS}])"
_UNITS = (
    "cups?|c|tablespoons?|tbsps?|tbs|T|teaspoons?|tsps?|t|ounces?|oz|fl\\.? ?oz|pounds?|lbs?|"
    "grams?|g|kilograms?|kg|milliliters?|ml|liters?|l|quarts?|qts?|pints?|pts?|gallons?|gal|"
    "pinch(?:es)?|dash(?:es)?|cloves?|cans?|packages?|pkgs?|sticks?|slices?|bunch(?:es)?|"
    "sprigs?|heads?|jars?|bottles?|containers?|bags?|boxes?"
)
_QUANTITY_RE = re.compile(
    rf"^\s*(?P<qty>{_NUMBER}(?:\s*(?:-|–|to)\s*{_NUMBER})?"
    rf"(?:\s*\([^)]*\))?"
    rf"(?:\s*(?:{_UNITS})\.?(?=\s|$))?)\s*(?:of\s+)?(?P<rest>.*)$",
)


def parse_ingredient_line(line: str) -> tuple[str, str, str] | None:
    """Split "2 cups flour, sifted" into ("2 cups", "flour", "sifted").

    Returns None for blank lines and section headers like "For the sauce:".
    """
    text = line.strip().lstrip("-•*").strip()
    if not text or not re.search(r"[A-Za-z]", text) or text.endswith(":"):
        return None
    quantity, rest = "", text
    match = _QUANTITY_RE.match(text)
    if match and match.group("rest"):
        quantity, rest = match.group("qty").strip(), match.group("rest").strip()
    name, _, note = rest.partition(",")
    name = name.strip()
    if not name:
        return None
    return quantity, name, note.strip()


def _in_pantry(name: str, pantry: list[str]) -> bool:
    lowered = name.casefold()
    return any(re.search(rf"\b{re.escape(p)}\b", lowered) for p in pantry if p)


def add_recipe_to_grocery_list(
    client: PaprikaClient,
    uid: str,
    list_name: str | None = None,
    exclude: list[str] | None = None,
    skip_pantry_items: bool = False,
) -> dict[str, Any]:
    """Add a recipe's ingredients to a grocery list, linked to the recipe.

    Ingredients matching an ``exclude`` term are left out. Ingredients that match
    an in-stock pantry item are reported in ``in_pantry`` and, with
    ``skip_pantry_items``, left out too. Ingredients already on the list are skipped.
    """
    recipe = client.get_recipe(uid)
    grocery_list = resolve_grocery_list(client.list_grocery_lists(), list_name)
    on_list = _unchecked_names(client, grocery_list["uid"])
    excluded_terms = [e.strip().casefold() for e in (exclude or []) if e.strip()]
    pantry = [
        str(p.get("ingredient") or "").strip().casefold()
        for p in client.list_pantry_items()
        if p.get("in_stock")
    ]

    records: list[dict] = []
    added: list[str] = []
    already: list[str] = []
    excluded: list[str] = []
    in_pantry: list[str] = []
    for line in str(recipe.get("ingredients") or "").splitlines():
        parsed = parse_ingredient_line(line)
        if parsed is None:
            continue
        quantity, name, note = parsed
        lowered = name.casefold()
        if any(term in lowered for term in excluded_terms):
            excluded.append(name)
            continue
        if _in_pantry(name, pantry):
            in_pantry.append(name)
            if skip_pantry_items:
                continue
        if lowered in on_list:
            already.append(name)
            continue
        on_list.add(lowered)
        records.append(
            _new_grocery_record(
                grocery_list["uid"], name, quantity=quantity, note=note,
                recipe_uid=recipe.get("uid") or uid, recipe_name=recipe.get("name"),
            )
        )
        added.append(f"{quantity} {name}".strip())
    client.save_grocery_items(records)

    result: dict[str, Any] = {
        "list": grocery_list.get("name"),
        "recipe": recipe.get("name"),
        "added": added,
    }
    for label, values in (("already_on_list", already), ("excluded", excluded), ("in_pantry", in_pantry)):
        if values:
            result[label] = values
    if in_pantry and not skip_pantry_items:
        result["note"] = "Items in in_pantry were added anyway; check them off if you have enough."
    return result
