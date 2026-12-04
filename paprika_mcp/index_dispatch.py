"""Authenticated bridge from OAuth completion to the durable index Workflow."""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import time

import anyio
import httpx
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from .index_store import IndexStore


class IndexDispatcher:
    def __init__(self, *, url: str, secret: str, store: IndexStore) -> None:
        if not url.startswith("https://"):
            raise ValueError("PAPRIKA_MCP_INDEX_WORKER_URL must use HTTPS")
        self._url = url.rstrip("/")
        self._secret = secret
        self._store = store

    def _seal_token(self, account: str, token: str) -> str:
        key = hashlib.sha256(f"recipe-token-v1:{self._secret}".encode()).digest()
        nonce = os.urandom(12)
        ciphertext = AESGCM(key).encrypt(nonce, token.encode(), account.encode())
        return base64.urlsafe_b64encode(nonce + ciphertext).decode().rstrip("=")

    async def _post(self, path: str, payload: dict) -> None:
        body = json.dumps({**payload, "timestamp": int(time.time())}, separators=(",", ":")).encode()
        key = hashlib.sha256(f"recipe-dispatch-v1:{self._secret}".encode()).digest()
        signature = hmac.new(key, body, hashlib.sha256).hexdigest()
        async with httpx.AsyncClient(timeout=15) as client:
            response = await client.post(
                f"{self._url}{path}", content=body,
                headers={"Content-Type": "application/json", "X-Index-Signature": signature},
            )
            response.raise_for_status()

    async def start(self, account: str, token: str) -> None:
        # Convert a pre-Workflow Fernet checkpoint before the Worker reads it.
        stored = await anyio.to_thread.run_sync(self._store.load, account)
        if stored is not None:
            await anyio.to_thread.run_sync(self._store.save, account, stored)
        await self._post("/start", {"account": account, "token": self._seal_token(account, token)})

    async def delete(self, account: str) -> None:
        await self._post("/delete", {"account": account})
