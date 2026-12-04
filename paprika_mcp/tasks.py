"""Task-shaped Paprika operations shared by the MCP servers.

Each function does one thing a person actually asks for ("what's for dinner
this week", "add milk to Costco", "check off eggs") and hides Paprika's sync
plumbing: UIDs, order flags, aisle assignment, and soft-delete flags. Lists
are referred to by name, with the default list used when none is given.

Functions take a ``PaprikaClient`` so they can be tested with a fake client.
"""

from __future__ import annotations

import uuid
from datetime import date, timedelta
from typing import Any

from .client import PaprikaClient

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


def add_grocery_items(
    client: PaprikaClient, items: list[dict], list_name: str | None = None
) -> dict[str, Any]:
    """Add items (each ``{name, quantity?, note?}``) to a list in one request.

    Items already on the list and unchecked are skipped rather than duplicated.
    Paprika assigns aisles itself from each item's name.
    """
    grocery_list = resolve_grocery_list(client.list_grocery_lists(), list_name)
    on_list = {
        str(i.get("name") or "").casefold()
        for i in client.list_grocery_items()
        if i.get("list_uid") == grocery_list["uid"] and not i.get("purchased")
    }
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
            {
                "uid": str(uuid.uuid4()).upper(),
                "recipe_uid": None,
                "name": name,
                "order_flag": 0,
                "purchased": False,
                "aisle": "",
                "ingredient": name.lower(),
                "recipe": None,
                "instruction": str(entry.get("note") or ""),
                "quantity": str(entry.get("quantity") or ""),
                "separate": False,
                "list_uid": grocery_list["uid"],
            }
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


def get_recipe(client: PaprikaClient, uid: str) -> dict[str, Any]:
    """Return a recipe as readable fields, dropping sync and photo plumbing."""
    recipe = client.get_recipe(uid)
    view: dict[str, Any] = {"uid": recipe.get("uid"), "name": recipe.get("name")}
    for key in ("description", "servings", "prep_time", "cook_time", "total_time", "source", "source_url", "notes"):
        if recipe.get(key):
            view[key] = recipe[key]
    if recipe.get("rating"):
        view["rating"] = recipe["rating"]
    if recipe.get("categories"):
        view["categories"] = recipe["categories"]
    view["ingredients"] = _lines(recipe.get("ingredients"))
    view["directions"] = _lines(recipe.get("directions"))
    if recipe.get("in_trash"):
        view["in_trash"] = True
    return view
