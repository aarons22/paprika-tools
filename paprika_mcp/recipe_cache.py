"""In-memory, per-user recipe summaries for search on the hosted server.

Paprika lists recipes only as ``{uid, hash}`` stubs, so searching means
fetching every recipe once. The local server keeps that index on disk; the
hosted server can't (it stores nothing per user), so it keeps one index per
user in memory instead:

- Keyed by a SHA-256 of the user's Paprika token, so the token itself isn't kept
  as a key. Recipe data never touches disk and is lost on restart.
- Hash-aware: only new or changed recipes are fetched; removed ones are dropped.
- Time-boxed: a refresh fetches for at most ``budget_seconds`` and reports how
  many recipes are still pending, so a large library fills in over a few calls
  instead of one call exceeding the client's timeout.
- Bounded: the least recently used users are evicted past ``max_users``.
"""

from __future__ import annotations

import hashlib
import threading
import time
from collections import OrderedDict
from concurrent.futures import FIRST_COMPLETED, Future, ThreadPoolExecutor, wait
from dataclasses import dataclass, field
from typing import Callable

from .client import PaprikaClient
from .recipe_index import SUMMARY_FIELDS, _fetch_recipe_with_retry

CACHED_FIELDS = SUMMARY_FIELDS + ("total_time",)
DEFAULT_BUDGET_SECONDS = 20.0
STUB_TTL_SECONDS = 30.0
FETCH_WORKERS = 4
MAX_USERS = 50


@dataclass
class _UserIndex:
    recipes: dict[str, dict] = field(default_factory=dict)  # uid -> summary (+ "hash", "_ingredients")
    stubs_checked_at: float | None = None  # None until the first refresh
    pending: int = 0
    lock: threading.Lock = field(default_factory=threading.Lock)


@dataclass
class RefreshResult:
    recipes: list[dict]
    pending: int  # recipes known to exist but not indexed yet
    fetched: int  # recipes fetched during this refresh


def cache_key(paprika_token: str) -> str:
    return hashlib.sha256(paprika_token.encode()).hexdigest()


def _summarize(recipe: dict, stub_hash: str | None) -> dict:
    summary = {key: recipe.get(key) for key in CACHED_FIELDS}
    summary["hash"] = stub_hash
    summary["_ingredients"] = str(recipe.get("ingredients") or "").casefold()
    return summary


class RecipeCache:
    def __init__(
        self,
        *,
        max_users: int = MAX_USERS,
        budget_seconds: float = DEFAULT_BUDGET_SECONDS,
        stub_ttl_seconds: float = STUB_TTL_SECONDS,
        workers: int = FETCH_WORKERS,
        clock: Callable[[], float] = time.monotonic,
        fetch: Callable[[PaprikaClient, str], dict] = _fetch_recipe_with_retry,
    ) -> None:
        self._users: OrderedDict[str, _UserIndex] = OrderedDict()
        self._users_lock = threading.Lock()
        self._max_users = max_users
        self._budget = budget_seconds
        self._stub_ttl = stub_ttl_seconds
        self._workers = workers
        self._clock = clock
        self._fetch = fetch

    def _user(self, key: str) -> _UserIndex:
        with self._users_lock:
            index = self._users.get(key)
            if index is None:
                index = self._users[key] = _UserIndex()
            self._users.move_to_end(key)
            while len(self._users) > self._max_users:
                self._users.popitem(last=False)
            return index

    def refresh(self, client: PaprikaClient, key: str) -> RefreshResult:
        """Bring this user's index up to date, within the time budget."""
        index = self._user(key)
        with index.lock:  # one refresh per user at a time; others wait, then reuse it
            now = self._clock()
            if (
                index.stubs_checked_at is not None
                and index.pending == 0
                and now - index.stubs_checked_at < self._stub_ttl
            ):
                return RefreshResult(list(index.recipes.values()), 0, 0)

            stubs = {s["uid"]: s.get("hash") for s in client.list_recipes() if s.get("uid")}
            index.stubs_checked_at = now
            for uid in [u for u in index.recipes if u not in stubs]:
                del index.recipes[uid]
            todo = [
                uid for uid, stub_hash in stubs.items()
                if index.recipes.get(uid, {}).get("hash") != stub_hash
            ]
            fetched = self._fetch_within_budget(client, index, todo, stubs, deadline=now + self._budget)
            index.pending = len(todo) - fetched
            return RefreshResult(list(index.recipes.values()), index.pending, fetched)

    def _fetch_within_budget(
        self,
        client: PaprikaClient,
        index: _UserIndex,
        todo: list[str],
        stubs: dict[str, str | None],
        deadline: float,
    ) -> int:
        if not todo:
            return 0
        fetched = 0
        queue = iter(todo)
        pool = ThreadPoolExecutor(max_workers=self._workers)
        try:
            running: dict[Future, str] = {}

            def submit_next() -> None:
                uid = next(queue, None)
                if uid is not None:
                    running[pool.submit(self._fetch, client, uid)] = uid

            for _ in range(self._workers):
                submit_next()
            while running:
                done, _ = wait(running, timeout=max(deadline - self._clock(), 0), return_when=FIRST_COMPLETED)
                if not done:  # out of time; unfinished fetches are discarded
                    break
                for future in done:
                    uid = running.pop(future)
                    try:
                        recipe = future.result()
                    except Exception:
                        continue  # retried on the next refresh
                    index.recipes[uid] = _summarize(recipe, stubs.get(uid))
                    fetched += 1
                if self._clock() < deadline:
                    for _ in range(len(done)):
                        submit_next()
        finally:
            # Don't wait on in-flight fetches (a 429 retry can sleep for seconds);
            # their results are dropped and refetched on the next refresh.
            pool.shutdown(wait=False, cancel_futures=True)
        return fetched
