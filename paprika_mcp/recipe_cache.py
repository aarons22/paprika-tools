"""Local cache of full recipe objects, refreshed by hash.

Paprika's list endpoint only returns {uid, hash} pairs, and every full recipe
is a separate request paced at MIN_REQUEST_INTERVAL. Search and filter tools
need every recipe, so this cache keeps the last full copy of each one on disk
and only re-fetches recipes whose hash changed since the previous refresh.
The first refresh is slow (one request per recipe); later ones are usually a
single request.
"""

from __future__ import annotations

import json
import logging
import threading
from pathlib import Path

from .client import PaprikaClient

logger = logging.getLogger(__name__)


class RecipeCache:
    def __init__(self, path: Path | None = None) -> None:
        self._path = path
        self._lock = threading.Lock()
        self._entries: dict[str, dict] | None = None  # uid -> {"hash": ..., "recipe": {...}}

    # --- persistence ---

    def _load(self) -> dict[str, dict]:
        if self._entries is not None:
            return self._entries
        entries: dict[str, dict] = {}
        if self._path and self._path.exists():
            try:
                raw = json.loads(self._path.read_text())
                if isinstance(raw, dict):
                    entries = {
                        uid: entry
                        for uid, entry in raw.items()
                        if isinstance(entry, dict) and "hash" in entry and "recipe" in entry
                    }
            except Exception as exc:
                logger.warning("ignoring unreadable recipe cache %s: %s", self._path, exc)
        self._entries = entries
        return entries

    def _save(self) -> None:
        if not self._path or self._entries is None:
            return
        try:
            self._path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self._path.with_suffix(".tmp")
            tmp.write_text(json.dumps(self._entries))
            tmp.replace(self._path)
            self._path.chmod(0o600)
        except Exception as exc:
            logger.warning("could not write recipe cache %s: %s", self._path, exc)

    # --- public API ---

    def all_recipes(self, client: PaprikaClient, include_trash: bool = False) -> list[dict]:
        """Return every recipe, fetching only the ones whose hash changed."""
        with self._lock:
            entries = self._load()
            pairs = client.list_recipes()
            live_uids = set()
            fetched = 0
            for pair in pairs:
                uid = pair.get("uid")
                if not uid:
                    continue
                live_uids.add(uid)
                cached = entries.get(uid)
                if cached and cached.get("hash") == pair.get("hash"):
                    continue
                recipe = client.get_recipe(uid)
                entries[uid] = {"hash": pair.get("hash"), "recipe": recipe}
                fetched += 1
            for uid in list(entries):
                if uid not in live_uids:
                    del entries[uid]
            if fetched:
                logger.info("recipe cache: fetched %d changed of %d recipes", fetched, len(pairs))
            self._save()
            recipes = [entry["recipe"] for entry in entries.values()]
        if not include_trash:
            recipes = [recipe for recipe in recipes if not recipe.get("in_trash")]
        return recipes

    def invalidate(self, uid: str) -> None:
        """Forget one recipe so the next refresh re-fetches it."""
        with self._lock:
            entries = self._load()
            if entries.pop(uid, None) is not None:
                self._save()

    def clear(self) -> None:
        with self._lock:
            self._entries = {}
            self._save()
