"""Per-user recipe search index for the hosted server, filled in the background.

Paprika lists recipes only as ``{uid, hash}`` stubs, so searching means
fetching every recipe once. Paprika also throttles: it answers a burst of
about 10 requests, then stalls further ones, and sustains roughly one request
per second, shared with the user's own tool calls. A 1,600-recipe library
therefore takes about 40 minutes to index, which can't happen inside a tool
call. So:

- A search never waits on indexing. It returns whatever is indexed now, plus
  how many recipes are still pending.
- A per-user background worker fetches new or changed recipes one at a time at
  ``fetch_interval`` seconds apart. A stalled or rate-limited fetch gives up
  after ``fetch_timeout`` seconds, waits ``stall_backoff`` seconds, and is
  retried later.
- With an ``IndexStore`` and an account ID, the index is loaded from storage on
  first use. The first few recipes in each worker run are saved immediately;
  later saves are batched. A restarted server then fetches only what changed.
- Users are kept in memory, least recently used evicted past ``max_users``.
"""

from __future__ import annotations

import hashlib
import logging
import threading
import time
from collections import OrderedDict, deque
from dataclasses import dataclass, field
from typing import Callable

from .client import PaprikaAuthError, PaprikaClient
from .index_store import IndexStore
from .recipe_index import SUMMARY_FIELDS

logger = logging.getLogger(__name__)

CACHED_FIELDS = SUMMARY_FIELDS + ("total_time",)
STUB_TTL_SECONDS = 30.0
FETCH_INTERVAL_SECONDS = 1.5  # under Paprika's ~1/s, leaving room for the user's own calls
STUB_LIST_TIMEOUT_SECONDS = 10.0
FETCH_TIMEOUT_SECONDS = 8.0
STALL_BACKOFF_SECONDS = 15.0
CHECKPOINT_EVERY = 25
EARLY_CHECKPOINTS = 10
MAX_ATTEMPTS = 5
MAX_USERS = 50
TOUCH_EVERY_SECONDS = 24 * 3600  # re-save an unchanged index so its storage expiry tracks last use

Fetch = Callable[[PaprikaClient, str, float], dict]


def _default_fetch(client: PaprikaClient, uid: str, timeout: float) -> dict:
    return client.get_recipe(uid, timeout=timeout)


@dataclass
class _UserIndex:
    account: str | None
    recipes: dict[str, dict] = field(default_factory=dict)  # uid -> summary (+ "hash", "_ingredients")
    stub_hashes: dict[str, str | None] = field(default_factory=dict)
    queue: deque[str] = field(default_factory=deque)
    attempts: dict[str, int] = field(default_factory=dict)
    in_flight: str | None = None
    client: PaprikaClient | None = None
    worker: threading.Thread | None = None
    loaded: bool = False
    stubs_checked_at: float | None = None
    saved_at: float | None = None
    stopped: bool = False
    lock: threading.Lock = field(default_factory=threading.Lock)  # guards the fields above
    refresh_lock: threading.Lock = field(default_factory=threading.Lock)  # one refresh at a time


@dataclass
class RefreshResult:
    recipes: list[dict]
    pending: int  # recipes known to exist but not indexed yet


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
        store: IndexStore | None = None,
        max_users: int = MAX_USERS,
        stub_ttl_seconds: float = STUB_TTL_SECONDS,
        fetch_interval: float = FETCH_INTERVAL_SECONDS,
        fetch_timeout: float = FETCH_TIMEOUT_SECONDS,
        stall_backoff: float = STALL_BACKOFF_SECONDS,
        checkpoint_every: int = CHECKPOINT_EVERY,
        clock: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], None] = time.sleep,
        fetch: Fetch = _default_fetch,
        background: bool = True,
        reload_store_on_refresh: bool = False,
    ) -> None:
        self._store = store
        self._users: OrderedDict[str, _UserIndex] = OrderedDict()
        self._users_lock = threading.Lock()
        self._max_users = max_users
        self._stub_ttl = stub_ttl_seconds
        self._interval = fetch_interval
        self._timeout = fetch_timeout
        self._backoff = stall_backoff
        self._checkpoint_every = checkpoint_every
        self._clock = clock
        self._sleep = sleep
        self._fetch = fetch
        self._background = background
        self._reload_store_on_refresh = reload_store_on_refresh

    @property
    def external_index(self) -> bool:
        return self._reload_store_on_refresh

    # --- Users ---

    def _user(self, key: str, account: str | None) -> _UserIndex:
        with self._users_lock:
            index = self._users.get(key)
            if index is None:
                index = self._users[key] = _UserIndex(account=account)
            self._users.move_to_end(key)
            while len(self._users) > self._max_users:
                _, evicted = self._users.popitem(last=False)
                evicted.stopped = True
            return index

    def forget(self, key: str, account: str | None) -> None:
        """Stop indexing and drop this user's index from memory and storage."""
        with self._users_lock:
            index = self._users.pop(key, None)
        if index is not None:
            index.stopped = True
        if self._store is not None and account:
            self._store.delete(account)

    # --- Search-time refresh ---

    def refresh(self, client: PaprikaClient, key: str, account: str | None = None) -> RefreshResult:
        """Sync this user's stubs and start background indexing; never waits on it.

        ``account`` enables persistence: the index is loaded from and saved to
        the store under that ID. Without it the index lives only in memory.
        """
        index = self._user(key, account)
        with index.refresh_lock:
            if not index.loaded or self._reload_store_on_refresh:
                index.loaded = True
                stored = self._load(index)
                if stored is not None:
                    with index.lock:
                        index.recipes = stored
                        if self._reload_store_on_refresh and index.stub_hashes:
                            index.queue = deque(
                                uid for uid, stub_hash in index.stub_hashes.items()
                                if index.recipes.get(uid, {}).get("hash") != stub_hash
                            )

            if self._reload_store_on_refresh and account and hasattr(self._store, "load_progress"):
                pending = self._store.load_progress(account)
                with index.lock:
                    return RefreshResult(list(index.recipes.values()), pending)

            now = self._clock()
            with index.lock:
                index.client = client  # the newest token wins
            if index.stubs_checked_at is None or now - index.stubs_checked_at >= self._stub_ttl:
                try:
                    listed = client.list_recipes(timeout=STUB_LIST_TIMEOUT_SECONDS)
                except PaprikaAuthError:
                    raise
                except Exception as exc:  # Paprika stalling or down: search what we have
                    if index.stubs_checked_at is None and not index.recipes:
                        raise RuntimeError(
                            "Paprika is rate-limiting requests right now; try the search again in a minute."
                        ) from exc
                    logger.warning("recipe index %s: stub sync failed (%s)", self._label(index), type(exc).__name__)
                    listed = None
            else:
                listed = None
            if listed is not None:
                stubs = {s["uid"]: s.get("hash") for s in listed if s.get("uid")}
                with index.lock:
                    removed = [uid for uid in index.recipes if uid not in stubs]
                    for uid in removed:
                        del index.recipes[uid]
                    index.stub_hashes = stubs
                    index.queue = deque(
                        uid for uid, stub_hash in stubs.items()
                        if index.recipes.get(uid, {}).get("hash") != stub_hash
                        and uid != index.in_flight
                        and index.attempts.get(uid, 0) < MAX_ATTEMPTS  # gave up on it this session
                    )
                    nothing_to_fetch = not index.queue and index.in_flight is None
                index.stubs_checked_at = now
                if removed and nothing_to_fetch and not self._reload_store_on_refresh:
                    self._save(index)
            self._ensure_worker(index)
            with index.lock:
                pending = len(index.queue) + (1 if index.in_flight else 0)
                idle_with_data = index.worker is None and bool(index.recipes)
                result = RefreshResult(list(index.recipes.values()), pending)
            if not self._reload_store_on_refresh and idle_with_data and (
                index.saved_at is None or now - index.saved_at >= TOUCH_EVERY_SECONDS
            ):
                self._save(index)  # bumps the storage expiry; the worker's saves do the same
            return result

    # --- Background worker ---

    def _ensure_worker(self, index: _UserIndex) -> None:
        with index.lock:
            if not index.queue or index.worker is not None or index.stopped or not self._background:
                return
            index.worker = threading.Thread(target=self._run, args=(index,), daemon=True, name="recipe-indexer")
            index.worker.start()

    def run_until_idle(self, key: str) -> None:
        """Index everything pending in the calling thread (used by tests)."""
        with self._users_lock:
            index = self._users.get(key)
        if index is not None:
            self._run(index)

    def _run(self, index: _UserIndex) -> None:
        unsaved = 0
        fetched_in_run = 0
        try:
            while not index.stopped:
                with index.lock:
                    if not index.queue:
                        if index.worker is threading.current_thread():
                            index.worker = None  # under the lock, so a refresh can start a new one
                        break
                    uid = index.queue.popleft()
                    index.in_flight = uid
                    client = index.client
                    stub_hash = index.stub_hashes.get(uid)
                started = self._clock()
                try:
                    recipe = self._fetch(client, uid, self._timeout)  # type: ignore[arg-type]
                except PaprikaAuthError:
                    with index.lock:
                        index.queue.appendleft(uid)
                        index.in_flight = None
                    logger.warning("recipe index %s: Paprika token rejected; pausing", self._label(index))
                    break  # resumes on the user's next search, with a fresh token
                except Exception as exc:  # stall (timeout), 429, transient error
                    with index.lock:
                        index.in_flight = None
                        index.attempts[uid] = index.attempts.get(uid, 0) + 1
                        if index.attempts[uid] < MAX_ATTEMPTS:
                            index.queue.append(uid)
                    logger.warning(
                        "recipe index %s: fetch failed (%s); backing off", self._label(index), type(exc).__name__
                    )
                    self._sleep(self._backoff)
                    continue
                with index.lock:
                    index.in_flight = None
                    index.attempts.pop(uid, None)
                    if uid in index.stub_hashes:  # skip recipes deleted meanwhile
                        index.recipes[uid] = _summarize(recipe, stub_hash)
                        unsaved += 1
                        fetched_in_run += 1
                if unsaved and (fetched_in_run <= EARLY_CHECKPOINTS or unsaved >= self._checkpoint_every):
                    if self._save(index):
                        unsaved = 0
                self._sleep(max(0.0, self._interval - (self._clock() - started)))
        finally:
            if unsaved:
                self._save(index)
            with index.lock:
                if index.worker is threading.current_thread():
                    index.worker = None

    # --- Storage ---

    def _label(self, index: _UserIndex) -> str:
        return index.account[:8] if index.account else "memory"

    def _load(self, index: _UserIndex) -> dict[str, dict] | None:
        if self._store is None or not index.account:
            return None
        try:
            return self._store.load(index.account)
        except Exception as exc:
            logger.warning("recipe index %s: load failed (%s)", self._label(index), type(exc).__name__)
            return None

    def _save(self, index: _UserIndex) -> bool:
        if self._store is None or not index.account or index.stopped:
            return False
        with index.lock:
            snapshot = dict(index.recipes)
        try:
            self._store.save(index.account, snapshot)
            index.saved_at = self._clock()
            logger.info("recipe index %s: saved %d recipes", self._label(index), len(snapshot))
            return True
        except Exception as exc:
            logger.warning("recipe index %s: save failed (%s)", self._label(index), type(exc).__name__)
            return False
