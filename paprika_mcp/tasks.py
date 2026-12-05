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
from datetime import date, datetime, timedelta
from typing import Any

import httpx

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


# --- Pantry ---


def resolve_pantry_location(locations: list[dict], name: str | None) -> dict:
    """Pick a pantry location by name (case-insensitive), or the default one.

    Same matching as grocery lists: exact name, then a unique partial match.
    """
    if not locations:
        raise NotFoundError("This Paprika account has no pantry locations.")
    available = ", ".join(sorted(str(loc.get("name")) for loc in locations))
    if name is None or not name.strip():
        default = next((loc for loc in locations if loc.get("is_default")), None)
        return default or sorted(locations, key=lambda loc: loc.get("order_flag") or 0)[0]
    wanted = name.strip().casefold()
    exact = [loc for loc in locations if str(loc.get("name", "")).casefold() == wanted]
    if len(exact) == 1:
        return exact[0]
    partial = [loc for loc in locations if wanted in str(loc.get("name", "")).casefold()]
    if len(partial) == 1:
        return partial[0]
    if len(exact) + len(partial) > 1:
        matches = ", ".join(sorted(str(loc.get("name")) for loc in (exact or partial)))
        raise NotFoundError(f"'{name}' matches more than one pantry location: {matches}.")
    raise NotFoundError(f"No pantry location named '{name}'. Locations: {available}.")


def _item_location_uid(item: dict, default_uid: str | None) -> str | None:
    """An item's location UID; Paprika may send null for the default location."""
    uid = item.get("location_uid")
    return str(uid).lower() if uid else (default_uid.lower() if default_uid else None)


def _pantry_context(client: PaprikaClient) -> tuple[list[dict], dict[str, str], str | None]:
    locations = client.list_pantry_locations()
    names = {str(loc.get("uid", "")).lower(): str(loc.get("name") or "") for loc in locations}
    default = next((loc for loc in locations if loc.get("is_default")), None)
    return locations, names, (default or {}).get("uid")


def _pantry_view(item: dict) -> dict[str, Any]:
    view: dict[str, Any] = {"name": item.get("ingredient") or ""}
    if item.get("quantity"):
        view["quantity"] = item["quantity"]
    if item.get("notes"):
        view["note"] = item["notes"]
    if item.get("has_expiration") and item.get("expiration_date"):
        view["expires"] = str(item["expiration_date"])[:10]
    if not item.get("in_stock"):
        view["in_stock"] = False
    return view


def list_pantry_items(
    client: PaprikaClient, location_name: str | None = None, include_out_of_stock: bool = False
) -> dict[str, Any]:
    """Return pantry items grouped by location (one location when named)."""
    locations, names, default_uid = _pantry_context(client)
    wanted = None
    if location_name is not None and location_name.strip():
        wanted = str(resolve_pantry_location(locations, location_name)["uid"]).lower()
    grouped: dict[str, list[dict]] = {}
    count = 0
    for item in sorted(client.list_pantry_items(), key=lambda i: str(i.get("ingredient") or "").casefold()):
        loc_uid = _item_location_uid(item, default_uid)
        if wanted is not None and loc_uid != wanted:
            continue
        if not include_out_of_stock and not item.get("in_stock"):
            continue
        grouped.setdefault(names.get(loc_uid or "", "Unknown location"), []).append(_pantry_view(item))
        count += 1
    return {"count": count, "locations": grouped}


def add_pantry_items(
    client: PaprikaClient, items: list[dict], location_name: str | None = None
) -> dict[str, Any]:
    """Add items (each ``{name, quantity?, note?, expiration_date?}``) to a location.

    An item already in that location and in stock is skipped. One that is there
    but out of stock is marked in stock again, with any new quantity or note.
    """
    locations, _, default_uid = _pantry_context(client)
    location = resolve_pantry_location(locations, location_name)
    location_uid = str(location["uid"])
    existing = {
        str(i.get("ingredient") or "").casefold(): i
        for i in client.list_pantry_items()
        if _item_location_uid(i, default_uid) == location_uid.lower()
    }
    now = datetime.now().strftime("%Y-%m-%d 00:00:00")
    records: list[dict] = []
    added: list[str] = []
    restocked: list[str] = []
    skipped: list[str] = []
    for entry in items:
        name = str(entry.get("name") or "").strip()
        if not name:
            continue
        quantity = str(entry.get("quantity") or "")
        note = str(entry.get("note") or "")
        expires = _parse_expiration(entry.get("expiration_date"))
        current = existing.get(name.casefold())
        if current is not None and current.get("in_stock"):
            skipped.append(current.get("ingredient") or name)
            continue
        if current is not None:
            record = {**current, "in_stock": True, "purchase_date": now}
            if quantity:
                record["quantity"] = quantity
            if note:
                record["notes"] = note
            if expires:
                record.update(expiration_date=expires, has_expiration=True)
            restocked.append(current.get("ingredient") or name)
        else:
            record = {
                "uid": str(uuid.uuid4()).upper(),
                "ingredient": name,
                "quantity": quantity,
                "notes": note,
                "aisle": "",  # Paprika assigns the aisle from the ingredient
                "aisle_uid": None,
                "location_uid": location_uid,
                "purchase_date": now,
                "expiration_date": expires,
                "has_expiration": expires is not None,
                "in_stock": True,
            }
            added.append(name)
        existing[name.casefold()] = record
        records.append(record)
    client.save_pantry_items(records)
    result: dict[str, Any] = {"location": location.get("name"), "added": added}
    if restocked:
        result["restocked"] = restocked
    if skipped:
        result["already_in_pantry"] = skipped
    return result


def _parse_expiration(value: Any) -> str | None:
    if value is None or not str(value).strip():
        return None
    try:
        return date.fromisoformat(str(value).strip()[:10]).strftime("%Y-%m-%d 00:00:00")
    except ValueError as exc:
        raise ValueError(f"expiration_date must be YYYY-MM-DD, got {value!r}") from exc


def remove_pantry_items(
    client: PaprikaClient,
    names: list[str],
    location_name: str | None = None,
    out_of_stock_only: bool = False,
) -> dict[str, Any]:
    """Delete pantry items by name, or just mark them out of stock.

    Without a location, a name may match in any location, but a name found in
    more than one location is left alone and reported in ``ambiguous``.
    """
    locations, loc_names, default_uid = _pantry_context(client)
    wanted = None
    location = None
    if location_name is not None and location_name.strip():
        location = resolve_pantry_location(locations, location_name)
        wanted = str(location["uid"]).lower()
    by_name: dict[str, list[dict]] = {}
    for item in client.list_pantry_items():
        if wanted is not None and _item_location_uid(item, default_uid) != wanted:
            continue
        by_name.setdefault(str(item.get("ingredient") or "").casefold(), []).append(item)

    updates: list[dict] = []
    changed: list[str] = []
    not_found: list[str] = []
    ambiguous: dict[str, list[str]] = {}
    for name in names:
        key = name.strip().casefold()
        matches = by_name.get(key)
        if not matches:
            not_found.append(name)
            continue
        places = {_item_location_uid(m, default_uid) for m in matches}
        if wanted is None and len(places) > 1:
            ambiguous[name] = sorted(loc_names.get(p or "", "Unknown location") for p in places)
            continue
        by_name.pop(key)
        for item in matches:
            updates.append({**item, "in_stock": False} if out_of_stock_only else {**item, "deleted": True})
        changed.append(matches[0].get("ingredient") or name)
    client.save_pantry_items(updates)
    result: dict[str, Any] = {
        "marked_out_of_stock" if out_of_stock_only else "removed": changed,
        "not_found": not_found,
    }
    if location is not None:
        result["location"] = location.get("name")
    if ambiguous:
        result["ambiguous"] = ambiguous
        result["note"] = "Names in ambiguous are in more than one location; pass location_name."
    return result


# --- Meal plan ---


def _meal_date(meal: dict) -> date | None:
    try:
        return date.fromisoformat(str(meal.get("date", "")).split(" ")[0])
    except ValueError:
        return None


def _meal_type_names(client: PaprikaClient) -> dict[str, str]:
    """Meal type UID -> name, so custom and renamed meal types show correctly."""
    return {str(t["uid"]): str(t["name"]) for t in client.list_meal_types() if t.get("uid") and t.get("name")}


def _meal_label(meal: dict, type_names: dict[str, str]) -> str:
    return type_names.get(str(meal.get("type_uid"))) or MEAL_TYPES.get(meal.get("type"), "Other")


def resolve_meal_type(types: list[dict], name: str | None) -> dict:
    """Pick a meal type by name (case-insensitive); Dinner when none is given.

    "snack" finds "Snacks": exact names match first, then a unique name that
    starts with, or is the start of, what was asked for.
    """
    types = [t for t in types if not t.get("deleted")]
    if not types:
        raise NotFoundError("This Paprika account has no meal types.")
    wanted = (name or "Dinner").strip().casefold()
    exact = [t for t in types if str(t.get("name", "")).casefold() == wanted]
    if len(exact) == 1:
        return exact[0]
    prefix = [
        t for t in types
        if str(t.get("name", "")).casefold().startswith(wanted)
        or wanted.startswith(str(t.get("name", "")).casefold())
    ]
    if len(prefix) == 1:
        return prefix[0]
    available = ", ".join(str(t.get("name")) for t in sorted(types, key=lambda t: t.get("order_flag") or 0))
    raise NotFoundError(f"No single meal type named '{name}'. Meal types: {available}.")


def _parse_day(value: str) -> date:
    try:
        return date.fromisoformat(str(value).strip()[:10])
    except ValueError:
        raise ValueError(f"'{value}' is not a date; use YYYY-MM-DD.") from None


def plan_meals(client: PaprikaClient, meals: list[dict]) -> dict[str, Any]:
    """Put recipes or text-only meals on the meal plan in one request.

    Each meal is ``{date, meal?, recipe_uid?, name?}``: ``meal`` is a meal type
    name (default Dinner); give ``recipe_uid`` to link a recipe (its name is
    used unless ``name`` is set) or just ``name`` for a text-only entry. A meal
    already planned for the same day and meal type is skipped.
    """
    if not meals:
        raise ValueError("meals must not be empty")
    types = client.list_meal_types()
    existing = [m for m in client.list_meal_plans() if not m.get("deleted")]
    recipes: dict[str, dict] = {}

    records: list[dict] = []
    planned: list[dict] = []
    already: list[dict] = []
    for request in meals:
        day = _parse_day(request.get("date", ""))
        meal_type = resolve_meal_type(types, request.get("meal"))
        recipe_uid = (request.get("recipe_uid") or "").strip() or None
        name = (request.get("name") or "").strip()
        if recipe_uid:
            if recipe_uid not in recipes:
                try:
                    recipes[recipe_uid] = client.get_recipe(recipe_uid)
                except httpx.HTTPStatusError:
                    recipes[recipe_uid] = {}
            recipe = recipes[recipe_uid]
            if not recipe or recipe.get("in_trash"):
                raise NotFoundError(f"No recipe with uid '{recipe_uid}'; use find_recipes to get one.")
            recipe_uid = recipe.get("uid") or recipe_uid
            name = name or str(recipe.get("name") or "")
        if not name:
            raise ValueError("Each meal needs a recipe_uid or a name.")

        type_uid = str(meal_type["uid"])
        original = meal_type.get("original_type")
        type_num = original if isinstance(original, int) else 0
        same_slot = [
            m for m in existing + records
            if _meal_date(m) == day
            and (m.get("type_uid") == type_uid or (not m.get("type_uid") and m.get("type") == type_num))
        ]
        view = {"date": day.isoformat(), "weekday": day.strftime("%A"), "meal": meal_type["name"], "name": name}
        if recipe_uid:
            view["recipe_uid"] = recipe_uid
        if any(
            (recipe_uid and m.get("recipe_uid") == recipe_uid)
            or str(m.get("name", "")).casefold() == name.casefold()
            for m in same_slot
        ):
            already.append(view)
            continue
        record = {
            "uid": str(uuid.uuid4()).upper(),
            "recipe_uid": recipe_uid,
            "date": f"{day.isoformat()} 00:00:00",
            "type": type_num,
            "name": name,
            "order_flag": max((m.get("order_flag") or 0 for m in same_slot), default=-1) + 1,
            "type_uid": type_uid,
            "scale": None,
            "is_ingredient": False,
            "deleted": False,
        }
        records.append(record)
        planned.append(view)
    client.save_meal_plans(records)

    result: dict[str, Any] = {"planned": planned}
    if already:
        result["already_planned"] = already
    return result


def remove_planned_meals(
    client: PaprikaClient, date_: str, names: list[str], meal: str | None = None
) -> dict[str, Any]:
    """Take meals off one day's plan by name; ``meal`` narrows to one meal type.

    A name matches an entry's full name (case-insensitive) or, failing that,
    a single entry whose name contains it. Unmatched names go in ``not_found``.
    """
    day = _parse_day(date_)
    type_names = _meal_type_names(client)
    on_day = [m for m in client.list_meal_plans() if not m.get("deleted") and _meal_date(m) == day]
    if meal:
        wanted_type = resolve_meal_type(client.list_meal_types(), meal)
        on_day = [m for m in on_day if _meal_label(m, type_names) == wanted_type["name"]]

    records: list[dict] = []
    removed_uids: set[str] = set()
    removed: list[dict] = []
    not_found: list[str] = []
    ambiguous: dict[str, list[str]] = {}
    for raw in names:
        wanted = raw.strip().casefold()
        if not wanted:
            continue
        candidates = [m for m in on_day if m.get("uid") not in removed_uids]
        matches = [m for m in candidates if str(m.get("name", "")).casefold() == wanted]
        if not matches:
            matches = [m for m in candidates if wanted in str(m.get("name", "")).casefold()]
            if len(matches) > 1:
                ambiguous[raw] = [str(m.get("name")) for m in matches]
                continue
        if not matches:
            not_found.append(raw)
            continue
        for m in matches:
            removed_uids.add(m.get("uid"))
            records.append({**m, "deleted": True})
            removed.append({"meal": _meal_label(m, type_names), "name": m.get("name") or ""})
    client.save_meal_plans(records)

    result: dict[str, Any] = {"date": day.isoformat(), "removed": removed}
    if not_found:
        result["not_found"] = not_found
    if ambiguous:
        result["ambiguous"] = ambiguous
    if not_found or ambiguous:
        result["planned_that_day"] = [
            {"meal": _meal_label(m, type_names), "name": m.get("name") or ""}
            for m in on_day if m.get("uid") not in removed_uids
        ]
    return result


def get_week_plan(
    client: PaprikaClient, start_date: str | None = None, days: int = 7
) -> list[dict[str, Any]]:
    """Return each day in the range with its meals, including empty days."""
    if not 1 <= days <= MAX_PLAN_DAYS:
        raise ValueError(f"days must be between 1 and {MAX_PLAN_DAYS}")
    start = date.fromisoformat(start_date) if start_date else date.today()
    end = start + timedelta(days=days - 1)
    type_names = _meal_type_names(client)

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
                "meal": _meal_label(meal, type_names),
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
