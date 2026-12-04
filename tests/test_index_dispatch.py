import asyncio
import base64
import hashlib
import hmac
import json
import unittest
from unittest.mock import patch

import httpx
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from paprika_mcp.index_dispatch import IndexDispatcher
from paprika_mcp.index_store import MemoryIndexStore


class IndexDispatcherTests(unittest.TestCase):
    def test_start_sends_signed_request_with_encrypted_token(self):
        secret = "i" * 40
        account = "a" * 64
        seen = []

        def handle(request):
            body = request.content
            key = hashlib.sha256(f"recipe-dispatch-v1:{secret}".encode()).digest()
            expected = hmac.new(key, body, hashlib.sha256).hexdigest()
            self.assertEqual(request.headers["X-Index-Signature"], expected)
            payload = json.loads(body)
            self.assertEqual((request.url.path, payload["account"]), ("/start", account))
            self.assertNotIn(b"PAPRIKA-TOKEN", body)
            sealed = base64.urlsafe_b64decode(payload["token"] + "==")
            aes_key = hashlib.sha256(f"recipe-token-v1:{secret}".encode()).digest()
            token = AESGCM(aes_key).decrypt(sealed[:12], sealed[12:], account.encode()).decode()
            seen.append(token)
            return httpx.Response(200, json={"queued": True})

        client = httpx.AsyncClient(transport=httpx.MockTransport(handle))
        dispatcher = IndexDispatcher(url="https://index.example", secret=secret, store=MemoryIndexStore(secret))
        with patch("paprika_mcp.index_dispatch.httpx.AsyncClient", return_value=client):
            asyncio.run(dispatcher.start(account, "PAPRIKA-TOKEN"))
        self.assertEqual(seen, ["PAPRIKA-TOKEN"])


if __name__ == "__main__":
    unittest.main()
