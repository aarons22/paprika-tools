"""Local hash-aware index for cookbook browsing over Paprika's recipe sync API."""

import json
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

import httpx

from .client import PaprikaClient

SUMMARY_FIELDS = (
    "uid", "name", "cookbook_uid", "categories", "rating", "source", "created",
    "prep_minutes", "cook_minutes", "total_minutes", "servings_min", "servings_max",
    "on_favorites", "is_pinned", "in_trash",
)


def _read_index(path: Path) -> dict[str, dict]:
    try:
        data = json.loads(path.read_text())
        if data.get("version") == 1 and isinstance(data.get("recipes"), dict):
            return data["recipes"]
    except (OSError, ValueError, TypeError, AttributeError):
        pass
    return {}


def _write_index(path: Path, recipes: dict[str, dict]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(".tmp")
    temporary.write_text(json.dumps({"version": 1, "recipes": recipes}))
    temporary.chmod(0o600)
    temporary.replace(path)


def _fetch_recipe_with_retry(client: PaprikaClient, uid: str) -> dict:
    for attempt in range(4):
        try:
            return client.get_recipe(uid)
        except httpx.HTTPStatusError as exc:
            if exc.response.status_code != 429 or attempt == 3:
                raise
            retry_after = exc.response.headers.get("Retry-After")
            try:
                delay = max(float(retry_after), 1.0) if retry_after else 1.5 * (attempt + 1)
            except ValueError:
                delay = 1.5 * (attempt + 1)
            time.sleep(min(delay, 10.0))
    raise RuntimeError("unreachable")


def sync_recipe_index(client: PaprikaClient, path: Path) -> tuple[list[dict], int]:
    """Fetch only changed recipes; return indexed summaries and fetch count.

    The first call fetches all recipe details because Paprika's list endpoint
    returns only uid/hash stubs. Subsequent calls reuse unchanged summaries.
    """
    stubs = client.list_recipes()
    cached = _read_index(path)
    current = {row["uid"]: row for row in stubs}
    updated = {uid: cached[uid] for uid, stub in current.items()
               if uid in cached and cached[uid].get("hash") == stub.get("hash")}
    missing = [stub for uid, stub in current.items() if uid not in updated]
    errors = []
    if missing:
        client._get_token()
        with ThreadPoolExecutor(max_workers=4) as pool:
            futures = {pool.submit(_fetch_recipe_with_retry, client, stub["uid"]): stub for stub in missing}
            for future in as_completed(futures):
                stub = futures[future]
                try:
                    recipe = future.result()
                except Exception as exc:
                    detail = str(exc.response.status_code) if isinstance(exc, httpx.HTTPStatusError) else type(exc).__name__
                    errors.append(f"{stub['uid']}: {detail}")
                    continue
                updated[stub["uid"]] = {
                    **{key: recipe.get(key) for key in SUMMARY_FIELDS},
                    "hash": stub.get("hash"),
                }
    _write_index(path, updated)
    if errors:
        raise RuntimeError(
            f"Could not index {len(errors)} of {len(missing)} changed recipes; "
            "successful results were cached, so retry to finish. "
            f"First error: {errors[0]}"
        )
    return list(updated.values()), len(missing)
