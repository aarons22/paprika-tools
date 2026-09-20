import hashlib
import json
import re
import uuid
from datetime import date as date_type
from datetime import datetime

import httpx
from fastmcp import FastMCP

from .client import PaprikaAPIError, PaprikaClient
from .config import get_settings, recipe_cache_path, token_cache_path
from .image_generator import ImageGenerator
from .photos import Photo, attach_photo, decode_photo_base64
from .recipe_cache import RecipeCache

mcp = FastMCP("Paprika Recipe Manager")

MEAL_TYPES = {0: "Breakfast", 1: "Lunch", 2: "Dinner", 3: "Snack"}
MEAL_TYPE_VALUES = {name.lower(): value for value, name in MEAL_TYPES.items()}

# Full recipe objects, refreshed by hash. Shared by every search/filter tool.
_recipe_cache = RecipeCache(recipe_cache_path())


def _client() -> PaprikaClient:
    settings = get_settings()
    return PaprikaClient(
        email=settings.paprika_email,
        password=settings.paprika_password,
        token_cache_path=token_cache_path(),
    )


def _image_generator() -> ImageGenerator | None:
    """The AI image generator, or None when no Replicate token is configured."""
    token = get_settings().replicate_api_token
    return ImageGenerator(api_token=token) if token else None


def _all_recipes(client: PaprikaClient | None = None) -> list[dict]:
    return _recipe_cache.all_recipes(client or _client())


def _resolve_photo(
    client: PaprikaClient,
    photo_url: str | None,
    photo_base64: str | None,
    photo_mime_type: str | None,
) -> Photo | None:
    """Turn the user's photo arguments into a Photo, or None if none were given."""
    if photo_url and photo_base64:
        raise ValueError("give either photo_url or photo_base64, not both")
    if photo_url:
        return client.fetch_photo(photo_url)
    if photo_base64:
        if not photo_mime_type:
            raise ValueError("photo_mime_type (image/jpeg or image/png) is required with photo_base64")
        return decode_photo_base64(photo_base64, photo_mime_type)
    return None


def _generate_photo(client: PaprikaClient, recipe: dict, custom_instructions: str = "") -> Photo:
    """Generate an AI food photo for the recipe and download it."""
    generator = _image_generator()
    if generator is None:
        raise ValueError(
            "AI image generation is not configured; set REPLICATE_API_TOKEN "
            "(or [replicate] api_token in config.toml) and install paprika-mcp[ai]"
        )
    url = generator.generate(recipe.get("name", ""), recipe.get("description", ""), custom_instructions)
    return client.fetch_photo(url)


def _write_recipe_photo(client: PaprikaClient, recipe: dict, photo: Photo) -> dict:
    """Attach `photo` to a stored recipe, upload both, and read the result back."""
    uid = recipe["uid"]
    attach_photo(recipe, photo)
    recipe["hash"] = _recipe_hash(recipe)
    client.upsert_recipe(uid, recipe, photo=photo)
    _recipe_cache.invalidate(uid)

    stored = _fetch_recipe(client, uid)
    if stored is None:
        raise RuntimeError(f"recipe {uid} could not be read back after the write")
    if stored.get("photo") != photo.filename:
        raise RuntimeError(
            f"readback mismatch for recipe {uid}: stored photo {stored.get('photo')!r} "
            f"!= uploaded {photo.filename!r}"
        )
    return stored


def _recipe_hash(recipe: dict) -> str:
    """Deterministic 64-char hex change-detection hash for a recipe object."""
    material = {key: value for key, value in recipe.items() if key != "hash"}
    return hashlib.sha256(json.dumps(material, sort_keys=True).encode("utf-8")).hexdigest()


def _fetch_recipe(client: PaprikaClient, uid: str) -> dict | None:
    """Return the stored recipe, or None if it does not exist yet."""
    try:
        recipe = client.get_recipe(uid)
    except PaprikaAPIError as exc:
        if "not found" in str(exc).lower():
            return None
        raise
    except httpx.HTTPStatusError as exc:
        if exc.response.status_code == 404:
            return None
        raise
    return recipe if isinstance(recipe, dict) and recipe.get("uid") else None


def _normalize_meal_type(value) -> int:
    """Accept 0-3 or Breakfast/Lunch/Dinner/Snack; return the numeric type."""
    if isinstance(value, bool):
        raise ValueError(f"invalid meal type: {value!r}")
    if isinstance(value, int) and value in MEAL_TYPES:
        return value
    if isinstance(value, str):
        text = value.strip()
        if text.isdigit() and int(text) in MEAL_TYPES:
            return int(text)
        if text.lower() in MEAL_TYPE_VALUES:
            return MEAL_TYPE_VALUES[text.lower()]
    raise ValueError(
        f"invalid meal type: {value!r} (expected 0-3 or one of "
        f"{', '.join(MEAL_TYPES.values())})"
    )


def _normalize_meal_date(value) -> str:
    """Accept YYYY-MM-DD or YYYY-MM-DD HH:MM:SS; return the full timestamp."""
    text = str(value).strip()
    try:
        if " " in text:
            datetime.strptime(text, "%Y-%m-%d %H:%M:%S")
            return text
        date_type.fromisoformat(text)
    except ValueError as exc:
        raise ValueError(
            f"invalid meal date: {value!r} (expected YYYY-MM-DD or YYYY-MM-DD HH:MM:SS)"
        ) from exc
    return f"{text} 00:00:00"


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
def get_recipe(uid: str) -> dict:
    """Get full details for a specific recipe by its UID.

    Returns the complete recipe object including name, ingredients, directions,
    notes, nutrition, timing, rating, categories, source, and metadata.

    Args:
        uid: The recipe's unique identifier (uppercase UUID4 format).
    """
    return _client().get_recipe(uid)


@mcp.tool()
def list_categories() -> list[dict]:
    """List all recipe categories.

    Returns category uid, name, order_flag, and parent_uid (for nested categories).
    Recipe objects reference categories by name, not UID.
    """
    return _client().list_categories()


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


@mcp.tool()
def upsert_recipe(
    name: str,
    ingredients: str = "",
    directions: str = "",
    description: str = "",
    notes: str = "",
    nutritional_info: str = "",
    servings: str = "",
    difficulty: str = "",
    prep_time: str = "",
    cook_time: str = "",
    total_time: str = "",
    rating: int = 0,
    categories: list[str] = [],
    tags: list[str] = [],
    source: str = "",
    source_url: str = "",
    image_url: str = "",
    uid: str | None = None,
    in_trash: bool = False,
    photo_url: str | None = None,
    photo_base64: str | None = None,
    photo_mime_type: str | None = None,
    generate_image: bool = False,
) -> dict:
    """Create or update a recipe, optionally with a photo.

    Omit `uid` to create a new recipe (a fresh uppercase UUID4 is generated).
    Pass an existing `uid` to update it: the stored recipe is fetched first and
    only the arguments you supply are overlaid, so unset arguments keep their
    stored values and `created` is preserved. An unknown `uid` creates a recipe
    with that uid.

    Because unset arguments fall back to the stored value, an existing text
    field cannot be cleared by passing "" — set it to a new value instead.

    Notes:
        - `categories` are matched by category NAME, not UID (see list_categories).
        - `source` / `source_url` preserve attribution; keep them when capturing
          a recipe from the web.
        - Soft-delete with `in_trash=True` — Paprika has no true delete endpoint
          for recipes. Pass `in_trash=False` on a later update to restore it.

    Photo (all optional; omit them all to leave the current photo alone):
        - `photo_url`: public http(s) URL of a JPEG or PNG. The server downloads
          it, so prefer this over base64 to keep the conversation small.
        - `photo_base64` + `photo_mime_type` (image/jpeg or image/png): the image
          inline. A data: URL prefix is tolerated.
        - `generate_image=True`: make an AI food photo instead (needs a
          Replicate token; costs a fraction of a cent). Ignored when a photo is
          supplied.

    Returns {"created": bool, "recipe": {...}, "photo_source": ...} where
    `recipe` is read back from the API after the write, so a returned recipe is
    always a verified write. `photo_source` is "upload", "ai", or None.
    """
    client = _client()

    # Resolve the photo first so a bad image fails before anything is written.
    photo = _resolve_photo(client, photo_url, photo_base64, photo_mime_type)
    photo_source = "upload" if photo else None

    existing: dict | None = None
    if uid:
        existing = _fetch_recipe(client, uid)
    else:
        uid = str(uuid.uuid4()).upper()
    created = existing is None
    stored_before = existing or {}

    def overlay(field: str, value, default):
        """Supplied (non-default) arguments win; otherwise keep the stored value."""
        if value != default:
            return value
        current = stored_before.get(field, default)
        return default if current is None else current

    recipe = {
        "uid": uid,
        "name": overlay("name", name, ""),
        "ingredients": overlay("ingredients", ingredients, ""),
        "directions": overlay("directions", directions, ""),
        "description": overlay("description", description, ""),
        "notes": overlay("notes", notes, ""),
        "nutritional_info": overlay("nutritional_info", nutritional_info, ""),
        "servings": overlay("servings", servings, ""),
        "difficulty": overlay("difficulty", difficulty, ""),
        "prep_time": overlay("prep_time", prep_time, ""),
        "cook_time": overlay("cook_time", cook_time, ""),
        "total_time": overlay("total_time", total_time, ""),
        "rating": overlay("rating", rating, 0),
        "categories": list(overlay("categories", categories, [])),
        "tags": list(overlay("tags", tags, [])),
        "source": overlay("source", source, ""),
        "source_url": overlay("source_url", source_url, ""),
        "image_url": overlay("image_url", image_url, ""),
        "photo": stored_before.get("photo") or "",
        "photo_hash": stored_before.get("photo_hash") or "",
        "photo_large": stored_before.get("photo_large"),
        "photo_url": stored_before.get("photo_url"),
        "created": stored_before.get("created") or datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "on_favorites": bool(stored_before.get("on_favorites", False)),
        "on_grocery_list": stored_before.get("on_grocery_list"),
        "in_trash": in_trash,
        "is_pinned": bool(stored_before.get("is_pinned", False)),
        "scale": stored_before.get("scale"),
    }
    if not recipe["name"]:
        raise ValueError("recipe name is required")

    if photo is None and generate_image:
        photo = _generate_photo(client, recipe)
        photo_source = "ai"
    if photo is not None:
        attach_photo(recipe, photo)
    recipe["hash"] = _recipe_hash(recipe)

    client.upsert_recipe(uid, recipe, photo=photo)
    _recipe_cache.invalidate(uid)

    stored = _fetch_recipe(client, uid)
    if stored is None:
        raise RuntimeError(f"recipe {uid} could not be read back after the write")
    if stored.get("uid") != uid or stored.get("name") != recipe["name"]:
        raise RuntimeError(
            f"readback mismatch for recipe {uid}: stored name "
            f"{stored.get('name')!r} != written name {recipe['name']!r}"
        )
    if photo is not None and stored.get("photo") != photo.filename:
        raise RuntimeError(
            f"readback mismatch for recipe {uid}: stored photo {stored.get('photo')!r} "
            f"!= uploaded {photo.filename!r}"
        )
    return {"created": created, "recipe": stored, "photo_source": photo_source}


@mcp.tool()
def create_meal_plans(meals: list[dict]) -> dict:
    """Create or update meal plan entries.

    Each entry accepts:
        date:       "YYYY-MM-DD" (normalised to midnight) or "YYYY-MM-DD HH:MM:SS"
        type:       0-3 or "Breakfast" | "Lunch" | "Dinner" | "Snack"
        name:       meal display name (required unless recipe_uid is given)
        recipe_uid: link to a recipe (optional; omit for a text-only meal)
        uid:        existing entry uid to update (optional; generated otherwise)
        order_flag: display order within the same date/type (default 0)
        deleted:    True to soft-delete an existing entry (requires uid)

    Soft-delete is the only removal path — Paprika has no true delete endpoint
    for meal plan entries. Deleted entries are excluded from the created count.

    Returns {"created": N, "deleted": N, "meals": [...]} where `meals` are the
    entries read back from the API after the write.
    """
    if not meals:
        raise ValueError("meals must contain at least one entry")

    entries: list[dict] = []
    created_uids: list[str] = []
    deleted_uids: list[str] = []

    # Validate everything before any network call.
    for index, meal in enumerate(meals):
        if not isinstance(meal, dict):
            raise ValueError(f"meals[{index}] must be an object")
        deleted = bool(meal.get("deleted", False))
        uid = (meal.get("uid") or "").strip()
        if deleted and not uid:
            raise ValueError(f"meals[{index}] has deleted=true but no uid to delete")
        if not uid:
            uid = str(uuid.uuid4()).upper()
        name = (meal.get("name") or "").strip()
        recipe_uid = meal.get("recipe_uid") or None
        if not name and not recipe_uid:
            raise ValueError(f"meals[{index}] requires name or recipe_uid")

        entries.append(
            {
                "uid": uid,
                "recipe_uid": recipe_uid,
                "date": _normalize_meal_date(meal.get("date")),
                "type": _normalize_meal_type(meal.get("type")),
                "name": name,
                "order_flag": int(meal.get("order_flag", 0)),
                "type_uid": meal.get("type_uid", ""),
                "scale": meal.get("scale"),
                "is_ingredient": bool(meal.get("is_ingredient", False)),
                "deleted": deleted,
            }
        )
        (deleted_uids if deleted else created_uids).append(uid)

    client = _client()

    # Fill in a display name from the linked recipe when only recipe_uid is given.
    for entry in entries:
        if entry["name"] or not entry["recipe_uid"]:
            continue
        recipe = _fetch_recipe(client, entry["recipe_uid"])
        if recipe:
            entry["name"] = recipe.get("name", "")

    client.create_meal_plans(entries)

    stored = {meal.get("uid"): meal for meal in client.list_meal_plans()}
    missing = [uid for uid in created_uids if uid not in stored]
    if missing:
        raise RuntimeError(f"meal plan entries missing after write: {', '.join(missing)}")

    readback = []
    for uid in created_uids:
        meal = stored[uid]
        meal["meal_type_name"] = MEAL_TYPES.get(meal.get("type"), "Unknown")
        readback.append(meal)
    return {"created": len(readback), "deleted": len(deleted_uids), "meals": readback}


@mcp.tool()
def delete_grocery_item(item_uid: str) -> dict:
    """Delete a grocery item by marking it purchased.

    This is a soft delete — the Paprika API has no true delete endpoint for
    grocery items, so the item is set to `purchased: true` (checked off) and
    remains retrievable via list_grocery_items(include_checked=True).

    Args:
        item_uid: UID of the grocery item to delete.

    Returns {"deleted": true, "item": {...}} with the item read back from the
    API after the write.
    """
    client = _client()

    item = next(
        (candidate for candidate in client.list_grocery_items() if candidate.get("uid") == item_uid),
        None,
    )
    if item is None:
        raise ValueError(f"grocery item {item_uid} not found")

    item["purchased"] = True
    client.update_grocery_item(item)

    stored = next(
        (candidate for candidate in client.list_grocery_items() if candidate.get("uid") == item_uid),
        None,
    )
    if stored is None:
        raise RuntimeError(f"grocery item {item_uid} could not be read back after the write")
    if not stored.get("purchased"):
        raise RuntimeError(f"grocery item {item_uid} is still unpurchased after the write")
    return {"deleted": True, "item": stored}


@mcp.tool()
def set_recipe_image(
    uid: str,
    image_url: str | None = None,
    image_base64: str | None = None,
    mime_type: str | None = None,
) -> dict:
    """Set or replace the photo on an existing recipe with an image you supply.

    Give exactly one source:
        - `image_url`: public http(s) URL pointing straight at a JPEG or PNG.
          The server downloads it. Prefer this; it keeps base64 out of the chat.
        - `image_base64` + `mime_type` (image/jpeg or image/png): the image
          inline. A data: URL prefix is tolerated.

    Free, no AI involved. Use regenerate_recipe_image for an AI photo.

    Returns {"recipe": {...}} read back from the API after the write, with the
    new `photo` filename and `photo_hash`.
    """
    client = _client()
    photo = _resolve_photo(client, image_url, image_base64, mime_type)
    if photo is None:
        raise ValueError("give image_url, or image_base64 with mime_type")

    recipe = _fetch_recipe(client, uid)
    if recipe is None:
        raise ValueError(f"recipe {uid} not found")
    stored = _write_recipe_photo(client, recipe, photo)
    return {"recipe": stored}


@mcp.tool()
def regenerate_recipe_image(uid: str, custom_instructions: str = "") -> dict:
    """Replace a recipe's photo with AI-generated food photography.

    Needs a Replicate API token (REPLICATE_API_TOKEN or `[replicate] api_token`
    in config.toml) and the `replicate` package (`pip install paprika-mcp[ai]`).
    Costs a fraction of a cent per image.

    Args:
        uid: Recipe to update.
        custom_instructions: Optional styling, e.g. "rustic, wooden table,
            darker lighting".

    Returns {"recipe": {...}} read back from the API after the write.
    """
    client = _client()
    recipe = _fetch_recipe(client, uid)
    if recipe is None:
        raise ValueError(f"recipe {uid} not found")
    photo = _generate_photo(client, recipe, custom_instructions)
    stored = _write_recipe_photo(client, recipe, photo)
    return {"recipe": stored}


@mcp.tool()
def delete_recipe(uid: str, confirm: bool = False) -> dict:
    """Move a recipe to the trash. Requires confirm=true.

    Call once without `confirm` to see what would be deleted, then again with
    `confirm=true` to do it. This is a soft delete (`in_trash=true`); Paprika
    has no true delete endpoint. Restore with upsert_recipe(uid, in_trash=False).

    Returns {"deleted": false, "confirm_required": true, "uid", "name"} on the
    preview call, or {"deleted": true, "uid", "name"} after the verified write.
    """
    client = _client()
    recipe = _fetch_recipe(client, uid)
    if recipe is None:
        raise ValueError(f"recipe {uid} not found")
    name = recipe.get("name", "")
    if recipe.get("in_trash"):
        return {"deleted": True, "already_in_trash": True, "uid": uid, "name": name}
    if not confirm:
        return {
            "deleted": False,
            "confirm_required": True,
            "uid": uid,
            "name": name,
            "message": f"Call delete_recipe again with confirm=true to move '{name}' to the trash.",
        }

    recipe["in_trash"] = True
    recipe["hash"] = _recipe_hash(recipe)
    client.upsert_recipe(uid, recipe)
    _recipe_cache.invalidate(uid)

    stored = _fetch_recipe(client, uid)
    if stored is None or not stored.get("in_trash"):
        raise RuntimeError(f"recipe {uid} is not in the trash after the write")
    return {"deleted": True, "uid": uid, "name": name}


# --- Search and filter over the full recipe collection ---

RECIPE_SUMMARY_FIELDS = (
    "uid",
    "name",
    "description",
    "servings",
    "prep_time",
    "cook_time",
    "total_time",
    "difficulty",
    "rating",
    "categories",
    "source",
    "photo_url",
)


def _parse_minutes(value: str | None) -> int | None:
    """Read "15 mins", "1 hour 30 minutes", "1h 20m", "45" etc. as minutes."""
    if not value:
        return None
    text = str(value).lower().strip()
    total = 0
    hours = re.search(r"(\d+(?:\.\d+)?)\s*(?:hours?|hrs?|h)\b", text)
    minutes = re.search(r"(\d+)\s*(?:minutes?|mins?|m)\b", text)
    if hours:
        total += int(round(float(hours.group(1)) * 60))
    if minutes:
        total += int(minutes.group(1))
    if not hours and not minutes:
        digits = re.search(r"\d+", text)
        if digits:
            total = int(digits.group(0))
    return total if total > 0 else None


def _summarize(recipe: dict) -> dict:
    summary = {field: recipe.get(field) for field in RECIPE_SUMMARY_FIELDS}
    lines = [line for line in (recipe.get("ingredients") or "").split("\n") if line.strip()]
    summary["ingredient_count"] = len(lines)
    summary["ingredients_preview"] = lines[:5]
    return summary


def _matches_text(recipe: dict, query: str, fields: tuple[str, ...]) -> bool:
    needle = query.lower()
    return any(needle in str(recipe.get(field) or "").lower() for field in fields)


@mcp.tool()
def browse_recipes(
    limit: int = 50,
    offset: int = 0,
    sort_by: str | None = None,
    sort_order: str = "asc",
    filter_query: str | None = None,
    include_fields: list[str] | None = None,
    exclude_fields: list[str] | None = None,
) -> dict:
    """Page through full recipe objects with optional filtering and sorting.

    Unlike list_recipes (which returns only {uid, hash} pairs) this returns the
    complete recipe objects from a local cache that is refreshed by hash, so
    the first call after a change fetches only the changed recipes.

    Args:
        limit: Max recipes to return (default 50, max 500).
        offset: Recipes to skip, for paging.
        sort_by: "name", "created", "prep_time", "cook_time" or "rating".
        sort_order: "asc" (default) or "desc".
        filter_query: Case-insensitive text match across name, ingredients,
            description and notes.
        include_fields: Only return these fields (uid is always included).
        exclude_fields: Drop these fields. include_fields wins if both given.

    Returns {"total", "matched", "returned", "offset", "has_more", "recipes"}.
    """
    limit = max(1, min(int(limit), 500))
    offset = max(0, int(offset))
    if sort_by not in (None, "name", "created", "prep_time", "cook_time", "rating"):
        raise ValueError("sort_by must be one of name, created, prep_time, cook_time, rating")
    if sort_order not in ("asc", "desc"):
        raise ValueError("sort_order must be asc or desc")

    recipes = _all_recipes()
    total = len(recipes)
    if filter_query:
        recipes = [
            recipe
            for recipe in recipes
            if _matches_text(recipe, filter_query, ("name", "ingredients", "description", "notes"))
        ]
    matched = len(recipes)

    if sort_by:
        reverse = sort_order == "desc"
        if sort_by == "name":
            recipes.sort(key=lambda r: (r.get("name") or "").lower(), reverse=reverse)
        elif sort_by == "created":
            recipes.sort(key=lambda r: r.get("created") or "", reverse=reverse)
        elif sort_by == "rating":
            recipes.sort(key=lambda r: r.get("rating") or 0, reverse=reverse)
        else:
            recipes.sort(key=lambda r: _parse_minutes(r.get(sort_by)) or 0, reverse=reverse)

    page = recipes[offset : offset + limit]
    if include_fields:
        wanted = set(include_fields) | {"uid"}
        page = [{k: v for k, v in recipe.items() if k in wanted} for recipe in page]
    elif exclude_fields:
        dropped = set(exclude_fields) - {"uid"}
        page = [{k: v for k, v in recipe.items() if k not in dropped} for recipe in page]

    return {
        "total": total,
        "matched": matched,
        "returned": len(page),
        "offset": offset,
        "has_more": offset + limit < matched,
        "recipes": page,
    }


@mcp.tool()
def search_recipes(query: str, search_fields: str = "all") -> list[dict]:
    """Find recipes whose name, ingredients or description contain `query`.

    Case-insensitive substring match. Exact name matches sort first, then
    names starting with the query, then everything else.

    Args:
        query: Text to look for.
        search_fields: "name", "ingredients", "description", or "all" (default).

    Returns recipe summaries (uid, name, times, categories, an ingredients
    preview, ...). Use get_recipe(uid) for the full recipe.
    """
    if not query or not query.strip():
        raise ValueError("query is required")
    if search_fields not in ("name", "ingredients", "description", "all"):
        raise ValueError("search_fields must be name, ingredients, description or all")
    fields = ("name", "ingredients", "description") if search_fields == "all" else (search_fields,)
    query = query.strip()
    needle = query.lower()

    matches = [recipe for recipe in _all_recipes() if _matches_text(recipe, query, fields)]

    def rank(recipe: dict) -> tuple[int, str]:
        name = (recipe.get("name") or "").lower()
        if name == needle:
            return (0, name)
        if name.startswith(needle):
            return (1, name)
        return (2, name)

    matches.sort(key=rank)
    return [_summarize(recipe) for recipe in matches]


@mcp.tool()
def filter_recipes_by_ingredient(ingredients: list[str], match_mode: str = "all") -> list[dict]:
    """Find recipes that use the given ingredients.

    Args:
        ingredients: Ingredient words to look for (case-insensitive substrings
            of the recipe's ingredient list), e.g. ["chicken", "lime"].
        match_mode: "all" (default) requires every ingredient; "any" requires
            at least one.

    Returns recipe summaries sorted by name.
    """
    terms = [term.strip().lower() for term in ingredients if term and term.strip()]
    if not terms:
        raise ValueError("ingredients must contain at least one non-empty term")
    if match_mode not in ("all", "any"):
        raise ValueError("match_mode must be all or any")
    combine = all if match_mode == "all" else any

    matches = []
    for recipe in _all_recipes():
        haystack = (recipe.get("ingredients") or "").lower()
        if haystack and combine(term in haystack for term in terms):
            matches.append(recipe)
    matches.sort(key=lambda r: (r.get("name") or "").lower())
    return [_summarize(recipe) for recipe in matches]


@mcp.tool()
def filter_recipes_by_time(
    max_prep_time: int | None = None,
    max_cook_time: int | None = None,
    max_total_time: int | None = None,
) -> list[dict]:
    """Find recipes that fit in a time budget.

    Times are parsed from the recipe's free-text fields ("15 mins", "1 hour
    30 minutes", ...). Recipes missing a field you constrain are skipped.
    Total time uses the recipe's `total_time` when set, else prep + cook.

    Args:
        max_prep_time: Max prep time in minutes.
        max_cook_time: Max cook time in minutes.
        max_total_time: Max total time in minutes.

    Returns recipe summaries sorted by total time, with `prep_minutes`,
    `cook_minutes` and `total_minutes` added.
    """
    if max_prep_time is None and max_cook_time is None and max_total_time is None:
        raise ValueError("give at least one of max_prep_time, max_cook_time, max_total_time")

    matches = []
    for recipe in _all_recipes():
        prep = _parse_minutes(recipe.get("prep_time"))
        cook = _parse_minutes(recipe.get("cook_time"))
        total = _parse_minutes(recipe.get("total_time"))
        if total is None and prep is not None and cook is not None:
            total = prep + cook
        if max_prep_time is not None and (prep is None or prep > max_prep_time):
            continue
        if max_cook_time is not None and (cook is None or cook > max_cook_time):
            continue
        if max_total_time is not None and (total is None or total > max_total_time):
            continue
        summary = _summarize(recipe)
        summary.update({"prep_minutes": prep, "cook_minutes": cook, "total_minutes": total})
        matches.append(summary)
    matches.sort(key=lambda s: (s["total_minutes"] if s["total_minutes"] is not None else 10**9, s["name"] or ""))
    return matches


def main() -> None:
    settings = get_settings()
    mcp.run(transport="http", host="127.0.0.1", port=settings.paprika_port)


if __name__ == "__main__":
    main()
