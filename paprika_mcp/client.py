import base64
import gzip
import hashlib
import json
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional

import httpx

from .photos import to_jpeg, to_thumbnail

BASE_URL = "https://www.paprikaapp.com/api"


class PaprikaAuthError(RuntimeError):
    """Raised when a token-only client's Paprika token is rejected."""


class PaprikaClient:
    """HTTP client for the Paprika Recipe Manager API.

    Construct with ``email``/``password`` (local mode: logs in on demand and
    re-authenticates on 401) or with ``token`` alone (remote mode: uses a
    pre-issued Paprika token and never sees credentials).
    """

    def __init__(
        self,
        email: str | None = None,
        password: str | None = None,
        token_cache_path: Path | None = None,
        token: str | None = None,
    ) -> None:
        if token is None and not (email and password):
            raise ValueError("PaprikaClient needs either email/password or a token")
        self.email = email
        self.password = password
        self._token: Optional[str] = token
        self._token_cache_path = token_cache_path
        if token is None:
            self._load_cached_token()

    @property
    def _has_credentials(self) -> bool:
        return bool(self.email and self.password)

    @staticmethod
    def login(email: str, password: str) -> str:
        """Exchange Paprika credentials for a bearer token (V1 Basic Auth + form data)."""
        credentials = base64.b64encode(f"{email}:{password}".encode()).decode()
        response = httpx.post(
            f"{BASE_URL}/v1/account/login/",
            headers={
                "Authorization": f"Basic {credentials}",
                "Content-Type": "application/x-www-form-urlencoded",
            },
            data={"email": email, "password": password},
            timeout=30,
        )
        response.raise_for_status()
        return response.json()["result"]["token"]

    def _load_cached_token(self) -> None:
        if not self._token_cache_path:
            return
        try:
            if not self._token_cache_path.exists():
                return
            data = json.loads(self._token_cache_path.read_text())
            token = data.get("token") if isinstance(data, dict) else None
            if token:
                self._token = token
        except Exception:
            # Ignore cache errors; we'll re-authenticate.
            self._token = None

    def _save_cached_token(self, token: str) -> None:
        if not self._token_cache_path:
            return
        try:
            self._token_cache_path.parent.mkdir(parents=True, exist_ok=True)
            self._token_cache_path.write_text(json.dumps({"token": token}))
            self._token_cache_path.chmod(0o600)
        except Exception:
            # Best-effort cache; auth still works without it.
            return

    def _authenticate(self) -> str:
        """Obtain a bearer token using the stored email/password."""
        if not self._has_credentials:
            raise PaprikaAuthError(
                "Paprika session expired or was revoked; reconnect the Paprika connector."
            )
        self._token = self.login(self.email, self.password)  # type: ignore[arg-type]
        self._save_cached_token(self._token)
        return self._token

    def _get_token(self) -> str:
        if not self._token:
            self._authenticate()
        return self._token  # type: ignore[return-value]

    def _request(self, method: str, path: str, *, timeout: float = 30, **kwargs) -> dict:
        """Make an authenticated request, retrying once on 401."""
        token = self._get_token()
        response = httpx.request(
            method,
            f"{BASE_URL}{path}",
            headers={"Authorization": f"Bearer {token}"},
            timeout=timeout,
            **kwargs,
        )
        if response.status_code == 401:
            self._token = None
            token = self._authenticate()
            response = httpx.request(
                method,
                f"{BASE_URL}{path}",
                headers={"Authorization": f"Bearer {token}"},
                timeout=timeout,
                **kwargs,
            )
        response.raise_for_status()

        content = response.content
        if content[:2] == b"\x1f\x8b":
            content = gzip.decompress(content)
        return json.loads(content)

    def _post_gzip_array(self, path: str, items: list[dict]) -> dict:
        """POST a gzip-compressed JSON array as Paprika multipart data."""
        payload = gzip.compress(json.dumps(items).encode("utf-8"))
        return self._request("POST", path, files={"data": ("data", payload)})

    def _post_gzip_object(self, path: str, item: dict) -> dict:
        """POST one gzip-compressed JSON object as Paprika multipart data."""
        payload = gzip.compress(json.dumps(item).encode("utf-8"))
        return self._request("POST", path, files={"data": ("data", payload)})

    # --- Public API methods ---

    def get_sync_status(self) -> dict:
        """Return change counters for all Paprika resource types."""
        return self._request("GET", "/v2/sync/status/")["result"]

    def list_recipes(self, *, timeout: float = 30) -> list:
        """Return lightweight list of {uid, hash} pairs for all recipes."""
        return self._request("GET", "/v2/sync/recipes/", timeout=timeout)["result"]

    def get_recipe(self, uid: str, *, timeout: float = 30) -> dict:
        """Return full details for a single recipe by UID."""
        return self._request("GET", f"/v2/sync/recipe/{uid}/", timeout=timeout)["result"]

    def create_recipe(
        self, name: str, ingredients: str = "", directions: str = "",
        description: str = "", notes: str = "", servings: str = "",
        prep_time: str = "", cook_time: str = "", categories: list[str] | None = None,
        cookbook_uid: str | None = None, source: str = "", source_url: str = "",
    ) -> dict:
        """Create a complete recipe record using Paprika's individual sync endpoint."""
        if not name.strip():
            raise ValueError("name must not be empty")
        uid = str(uuid.uuid4()).upper()
        recipe = {
            "uid": uid, "name": name.strip(), "ingredients": ingredients,
            "directions": directions, "description": description, "notes": notes,
            "nutritional_info": "", "servings": servings, "servings_min": None,
            "servings_max": None, "difficulty": "", "prep_time": prep_time,
            "prep_minutes": None, "cook_time": cook_time, "cook_minutes": None,
            "total_time": "", "total_minutes": None, "nutrition": None,
            "metadata_version": None, "rating": 0, "categories": categories or [],
            "cookbook_uid": cookbook_uid, "source": source, "source_url": source_url,
            "image_url": "", "photo": "", "photo_hash": "",
            "photo_large": None, "photo_url": None,
            "hash": hashlib.sha256(uuid.uuid4().bytes).hexdigest(),
            "created": datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S"),
            "on_favorites": False, "on_grocery_list": None,
            "in_trash": False, "is_pinned": False, "scale": None,
        }
        response = self._post_gzip_object(f"/v2/sync/recipe/{uid}/", recipe)
        if response.get("result") is not True:
            raise RuntimeError(f"Paprika did not accept recipe creation: {response!r}")
        return {"result": True, "recipe": recipe}

    def update_recipe(self, uid: str, changes: dict) -> dict:
        """Patch editable fields while preserving the full existing recipe record."""
        editable = {
            "name", "ingredients", "directions", "description", "notes",
            "nutritional_info", "servings", "servings_min", "servings_max",
            "difficulty", "prep_time", "prep_minutes", "cook_time",
            "cook_minutes", "total_time", "total_minutes", "nutrition",
            "metadata_version", "rating", "categories", "cookbook_uid",
            "source", "source_url", "image_url", "on_favorites", "is_pinned",
            "scale", "in_trash",
        }
        if not changes or set(changes) - editable:
            raise ValueError(f"changes must contain only editable recipe fields: {', '.join(sorted(editable))}")
        recipe = self.get_recipe(uid)
        if not recipe:
            raise ValueError(f"recipe {uid!r} was not found")
        if "name" in changes and not str(changes["name"] or "").strip():
            raise ValueError("name must not be empty")
        recipe = {**recipe, **changes}
        recipe["hash"] = hashlib.sha256(uuid.uuid4().bytes).hexdigest()
        response = self._post_gzip_object(f"/v2/sync/recipe/{uid}/", recipe)
        if response.get("result") is not True:
            raise RuntimeError(f"Paprika did not accept recipe update: {response!r}")
        return {"result": True, "recipe": recipe}

    def set_recipe_photo(self, uid: str, image: bytes) -> dict:
        """Make the given image a recipe's main photo, the way the Paprika app does.

        The full image (JPEG, at most 2048px) is added to the recipe's photo
        gallery (``/v2/sync/photo/{photo_uid}/``). The recipe's ``photo`` becomes
        a 280px square thumbnail and ``photo_large`` names the gallery file, so
        the app shows the gallery badge and opens the full image on tap.
        Existing gallery photos are kept; an identical one is reused.
        """
        full = to_jpeg(image)
        thumb = to_thumbnail(full)
        recipe = self.get_recipe(uid)
        if not recipe:
            raise ValueError(f"recipe {uid!r} was not found")

        existing = [p for p in self._request("GET", "/v2/sync/photos/")["result"]
                    if p.get("recipe_uid") == uid]
        full_hash = hashlib.sha256(full).hexdigest().upper()
        # Reuse an identical gallery photo, e.g. one left by a call that timed out
        # before the recipe update, so retries don't add duplicates.
        gallery = next((p for p in existing if p.get("hash") == full_hash), None)
        if gallery is None:
            photo_uid = str(uuid.uuid4()).upper()
            gallery = {
                "uid": photo_uid,
                "filename": f"{photo_uid}.jpg",
                "recipe_uid": uid,
                "order_flag": len(existing),
                "name": str(len(existing) + 1),
                "hash": full_hash,
            }
            response = self._request(
                "POST", f"/v2/sync/photo/{photo_uid}/", timeout=60,
                files={"data": ("data", gzip.compress(json.dumps(gallery).encode("utf-8"))),
                       "photo_upload": (gallery["filename"], full, "image/jpeg")},
            )
            if response.get("result") is not True:
                raise RuntimeError(f"Paprika did not accept the gallery photo: {response!r}")
            existing.append(gallery)

        thumb_name = f"{str(uuid.uuid4()).upper()}.jpg"
        recipe = {
            **recipe,
            "photo": thumb_name,
            "photo_hash": hashlib.sha256(thumb).hexdigest().upper(),
            "photo_large": gallery["filename"],
            "hash": hashlib.sha256(uuid.uuid4().bytes).hexdigest(),
        }
        recipe.pop("photo_url", None)
        response = self._request(
            "POST", f"/v2/sync/recipe/{uid}/", timeout=60,
            files={"data": ("data", gzip.compress(json.dumps(recipe).encode("utf-8"))),
                   "photo_upload": (thumb_name, thumb, "image/jpeg")},
        )
        if response.get("result") is not True:
            raise RuntimeError(f"Paprika did not accept the recipe photo: {response!r}")
        return {"result": True, "uid": uid, "name": recipe.get("name"),
                "photo": thumb_name, "photo_large": gallery["filename"],
                "gallery_photos": len(existing)}

    def list_cookbooks(self) -> list[dict]:
        """Return cookbooks, including their UIDs and default status."""
        return self._request("GET", "/v3/sync/cookbooks/")["result"]

    def create_cookbook(self, name: str, order_flag: int = 0) -> dict:
        """Create a cookbook and return its generated UID and sync result."""
        if not name.strip():
            raise ValueError("name must not be empty")
        cookbook = {
            "uid": str(uuid.uuid4()),
            "name": name.strip(),
            "order_flag": order_flag,
            "is_default": False,
            "shared_uid": None,
            "owner_uid": None,
            "shared_name": None,
            "created": datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S"),
        }
        response = self._post_gzip_array("/v3/sync/cookbooks/", [cookbook])
        if response.get("result") is not True:
            raise RuntimeError(f"Paprika did not accept cookbook creation: {response!r}")
        return {"result": response.get("result"), "cookbook": cookbook}

    def list_categories(self) -> list:
        """Return all recipe categories."""
        return self._request("GET", "/v2/sync/categories/")["result"]

    def list_pantry_locations(self) -> list[dict]:
        """Return Paprika 4 pantry locations."""
        return self._request("GET", "/v3/sync/pantrylocations/")["result"]

    def list_pantry_items(self) -> list[dict]:
        """Return pantry items, including location and stock metadata."""
        return self._request("GET", "/v3/sync/pantry/")["result"]

    def save_pantry_items(self, items: list[dict]) -> dict:
        """Create, update or delete pantry items in one request.

        Each dict must be a complete pantry record (Paprika replaces the whole
        item). Set ``deleted: True`` on a record to delete it.
        """
        if not items:
            return {"result": True}
        response = self._post_gzip_array("/v3/sync/pantry/", items)
        if response.get("result") is not True:
            raise RuntimeError(f"Paprika did not accept the pantry change: {response!r}")
        return response

    def list_saved_searches(self) -> list[dict]:
        """Return Paprika 4 saved advanced searches."""
        return self._request("GET", "/v3/sync/recipesearches/")["result"]

    def save_saved_search(
        self,
        name: str,
        rules: dict,
        sort_order: int = 0,
        order_flag: int = 0,
        uid: str | None = None,
    ) -> dict:
        """Create or update a saved advanced search."""
        if not name.strip():
            raise ValueError("name must not be empty")
        if not isinstance(rules, dict) or rules.get("match") not in ("all", "any") or not isinstance(rules.get("nodes"), list):
            raise ValueError("rules must contain match ('all' or 'any') and nodes (list)")
        search = {
            "uid": uid or str(uuid.uuid4()).upper(),
            "name": name.strip(),
            "order_flag": order_flag,
            "sort_order": sort_order,
            "rules": json.dumps(rules),
        }
        response = self._post_gzip_array("/v3/sync/recipesearches/", [search])
        if response.get("result") is not True:
            raise RuntimeError(f"Paprika did not accept saved search: {response!r}")
        return {"result": True, "saved_search": search}

    def list_grocery_lists(self) -> list:
        """Return all grocery lists."""
        return self._request("GET", "/v2/sync/grocerylists/")["result"]

    def list_grocery_items(self) -> list:
        """Return all grocery items across all lists."""
        return self._request("GET", "/v2/sync/groceries/")["result"]

    def list_meal_plans(self) -> list:
        """Return all meal plan entries."""
        return self._request("GET", "/v2/sync/meals/")["result"]

    def list_meal_types(self) -> list[dict]:
        """Return the account's meal types (Breakfast, Lunch, Dinner, Snacks, custom ones)."""
        return self._request("GET", "/v2/sync/mealtypes/")["result"]

    def save_meal_plans(self, meals: list[dict]) -> dict:
        """Create, update or soft-delete meal plan entries in one request.

        Each dict must be a complete meal record (Paprika replaces the whole
        entry). Set ``deleted: True`` on a record to remove it from the plan.
        """
        if not meals:
            return {"result": True}
        response = self._post_gzip_array("/v2/sync/meals/", meals)
        if response.get("result") is not True:
            raise RuntimeError(f"Paprika did not accept the meal plan change: {response!r}")
        return response

    def list_menus(self) -> list:
        """Return all saved menus."""
        return self._request("GET", "/v2/sync/menus/")["result"]

    def list_menu_items(self) -> list:
        """Return all items across all saved menus."""
        return self._request("GET", "/v2/sync/menuitems/")["result"]

    def create_menu(
        self,
        name: str,
        days: int,
        notes: str = "",
        order_flag: int = 0,
    ) -> dict:
        """Create a saved menu and return its generated fields."""
        if days < 1:
            raise ValueError("days must be at least 1")
        menu = {
            "uid": str(uuid.uuid4()).upper(),
            "name": name,
            "notes": notes,
            "days": days,
            "order_flag": order_flag,
            "deleted": False,
        }
        response = self._post_gzip_array("/v2/sync/menus/", [menu])
        return {"result": response.get("result"), "menu": menu}

    def create_menu_item(
        self,
        menu_uid: str,
        name: str,
        day: int,
        recipe_uid: str | None = None,
        order_flag: int = 0,
        type_uid: str = "",
        scale: str | None = None,
        is_ingredient: bool = False,
    ) -> dict:
        """Create an item in a saved menu and return its generated fields."""
        if day < 1:
            raise ValueError("day must be at least 1")
        item = {
            "uid": str(uuid.uuid4()).upper(),
            "menu_uid": menu_uid,
            "recipe_uid": recipe_uid,
            "name": name,
            "day": day,
            "order_flag": order_flag,
            "type_uid": type_uid,
            "scale": scale,
            "is_ingredient": is_ingredient,
            "deleted": False,
        }
        response = self._post_gzip_array("/v2/sync/menuitems/", [item])
        return {"result": response.get("result"), "menu_item": item}

    def create_grocery_item(
        self,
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
        """Create a new grocery item on the specified list."""
        item = {
            "uid": str(uuid.uuid4()).upper(),
            "recipe_uid": recipe_uid,
            "name": name,
            "order_flag": order_flag,
            "purchased": purchased,
            "aisle": "",
            "ingredient": ingredient if ingredient is not None else name.lower(),
            "recipe": None,
            "instruction": instruction or "",
            "quantity": quantity or "",
            "separate": separate,
            "list_uid": list_uid,
        }
        return self._post_gzip_array("/v2/sync/groceries/", [item])

    def save_grocery_items(self, items: list[dict]) -> dict:
        """Create or update grocery items in one request.

        Each dict must be a complete grocery record (Paprika replaces the whole
        item), so updates should start from the record returned by
        ``list_grocery_items``.
        """
        if not items:
            return {"result": True}
        return self._post_gzip_array("/v2/sync/groceries/", items)
