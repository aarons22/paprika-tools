"""Encrypted, per-account storage for recipe search indexes.

The hosted server keeps each user's recipe index (recipe summaries plus
ingredient text) in Cloudflare KV, so a restart doesn't mean refetching every
recipe from Paprika at its ~1 request/second limit.

- Values are zlib-compressed JSON encrypted with Fernet. Each account gets its
  own key, derived from the server secret and an account ID. The account ID is
  an HMAC of the Paprika email under the server secret, so neither the KV key
  names nor the values reveal who a user is, and data in KV alone can't be
  decrypted.
- Whoever holds the server secret (the operator) can decrypt any user's index.
  The README and the login page say so.
- Every write sets a KV expiration, so an index nobody uses disappears after
  ``ttl_seconds``.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import threading
import zlib
from typing import Any, Protocol

import httpx
from cryptography.fernet import Fernet, InvalidToken

INDEX_TTL_SECONDS = 90 * 24 * 3600
KV_API = "https://api.cloudflare.com/client/v4/accounts/{account}/storage/kv/namespaces/{namespace}/values/{key}"
FORMAT_VERSION = 1


def account_id(secret: str, email: str) -> str:
    """Stable, non-reversible (without the secret) ID for a Paprika account."""
    return hmac.new(secret.encode(), f"account:{email.strip().casefold()}".encode(), hashlib.sha256).hexdigest()


class IndexStore(Protocol):
    def load(self, account: str) -> dict[str, dict] | None: ...
    def save(self, account: str, recipes: dict[str, dict]) -> None: ...
    def delete(self, account: str) -> None: ...


class _Cipher:
    def __init__(self, secret: str) -> None:
        self._root = hashlib.sha256(f"recipe-index:{secret}".encode()).digest()

    def _fernet(self, account: str) -> Fernet:
        key = hmac.new(self._root, account.encode(), hashlib.sha256).digest()
        return Fernet(base64.urlsafe_b64encode(key))

    def encrypt(self, account: str, recipes: dict[str, dict]) -> bytes:
        raw = json.dumps({"v": FORMAT_VERSION, "recipes": recipes}, separators=(",", ":")).encode()
        return self._fernet(account).encrypt(zlib.compress(raw))

    def decrypt(self, account: str, blob: bytes) -> dict[str, dict] | None:
        try:
            body: dict[str, Any] = json.loads(zlib.decompress(self._fernet(account).decrypt(blob)))
        except (InvalidToken, ValueError, zlib.error):
            return None  # wrong secret or corrupt: treat as absent and rebuild
        if body.get("v") != FORMAT_VERSION or not isinstance(body.get("recipes"), dict):
            return None
        return body["recipes"]


class MemoryIndexStore:
    """Encrypted in-process store, for self-hosting without KV and for tests."""

    def __init__(self, secret: str) -> None:
        self._cipher = _Cipher(secret)
        self._blobs: dict[str, bytes] = {}
        self._lock = threading.Lock()

    def load(self, account: str) -> dict[str, dict] | None:
        with self._lock:
            blob = self._blobs.get(account)
        return self._cipher.decrypt(account, blob) if blob else None

    def save(self, account: str, recipes: dict[str, dict]) -> None:
        blob = self._cipher.encrypt(account, recipes)
        with self._lock:
            self._blobs[account] = blob

    def delete(self, account: str) -> None:
        with self._lock:
            self._blobs.pop(account, None)


class CloudflareKVIndexStore:
    """Encrypted indexes in a Cloudflare KV namespace, one value per account."""

    def __init__(
        self,
        *,
        secret: str,
        cf_account_id: str,
        namespace_id: str,
        api_token: str,
        ttl_seconds: int = INDEX_TTL_SECONDS,
        http: httpx.Client | None = None,
    ) -> None:
        self._cipher = _Cipher(secret)
        self._cf_account = cf_account_id
        self._namespace = namespace_id
        self._ttl = ttl_seconds
        self._http = http or httpx.Client(timeout=20, headers={"Authorization": f"Bearer {api_token}"})

    def _url(self, account: str) -> str:
        return KV_API.format(account=self._cf_account, namespace=self._namespace, key=f"recipe-index-v1-{account}")

    def load(self, account: str) -> dict[str, dict] | None:
        response = self._http.get(self._url(account))
        if response.status_code == 404:
            return None
        response.raise_for_status()
        return self._cipher.decrypt(account, response.content)

    def save(self, account: str, recipes: dict[str, dict]) -> None:
        response = self._http.put(
            self._url(account),
            params={"expiration_ttl": self._ttl},
            content=self._cipher.encrypt(account, recipes),
            headers={"Content-Type": "application/octet-stream"},
        )
        response.raise_for_status()

    def delete(self, account: str) -> None:
        response = self._http.delete(self._url(account))
        if response.status_code != 404:
            response.raise_for_status()
