import base64
import hashlib
import importlib
import json
import os
import secrets
import time
import unittest
from unittest.mock import patch
from urllib.parse import parse_qs, urlparse

from starlette.testclient import TestClient

from paprika_mcp.index_store import account_id
from paprika_mcp.oauth import ACCOUNT_CLAIM, LoginRateLimiter, PaprikaOAuthProvider, TokenSealer

SECRET = "x" * 48
BASE_URL = "http://localhost"
REDIRECT_URI = "https://claude.ai/api/mcp/auth_callback"


class TokenSealerTests(unittest.TestCase):
    def test_round_trip(self):
        sealer = TokenSealer(SECRET)
        token = sealer.seal("access", {"a": 1}, ttl=60)
        payload, exp = sealer.unseal("access", token)
        self.assertEqual(payload, {"a": 1})
        self.assertGreater(exp, time.time())

    def test_rejects_wrong_kind_expired_tampered_and_other_key(self):
        sealer = TokenSealer(SECRET)
        token = sealer.seal("access", {"a": 1}, ttl=60)
        self.assertIsNone(sealer.unseal("refresh", token))
        self.assertIsNone(TokenSealer("y" * 48).unseal("access", token))
        self.assertIsNone(sealer.unseal("access", token[:-4] + "AAAA"))
        expired = sealer.seal("access", {"a": 1}, ttl=-1)
        self.assertIsNone(sealer.unseal("access", expired))

    def test_requires_long_secret(self):
        with self.assertRaises(ValueError):
            TokenSealer("short")


class LoginRateLimiterTests(unittest.TestCase):
    def setUp(self):
        self.now = 0.0
        self.limiter = LoginRateLimiter(
            window=60, per_ip=3, per_email=2, global_limit=5, clock=lambda: self.now
        )

    def test_per_ip_limit_and_window_expiry(self):
        for _ in range(3):
            self.assertTrue(self.limiter.allow_attempt("1.1.1.1", f"{_}@x.com"))
        self.assertFalse(self.limiter.allow_attempt("1.1.1.1", "new@x.com"))
        self.assertTrue(self.limiter.allow_attempt("2.2.2.2", "new@x.com"))
        self.now = 61
        self.assertTrue(self.limiter.allow_attempt("1.1.1.1", "new@x.com"))

    def test_per_email_failures_across_ips(self):
        self.limiter.record_failure("Victim@x.com")
        self.limiter.record_failure("victim@x.com")
        self.assertFalse(self.limiter.allow_attempt("9.9.9.9", "VICTIM@x.com"))
        self.assertTrue(self.limiter.allow_attempt("9.9.9.9", "other@x.com"))

    def test_global_limit_despite_rotating_ips(self):
        for i in range(5):
            self.assertTrue(self.limiter.allow_attempt(f"10.0.0.{i}", f"{i}@x.com"))
        self.assertFalse(self.limiter.allow_attempt("10.0.0.99", "z@x.com"))


def _pkce():
    verifier = secrets.token_urlsafe(48)
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
    return verifier, challenge


def _mcp_call(client, token, method, params, req_id, session_id=None):
    headers = {
        "Authorization": f"Bearer {token}",
        "Accept": "application/json, text/event-stream",
        "Content-Type": "application/json",
    }
    if session_id:
        headers["mcp-session-id"] = session_id
    body = {"jsonrpc": "2.0", "method": method, "params": params}
    if req_id is not None:
        body["id"] = req_id
    return client.post("/mcp", headers=headers, content=json.dumps(body))


def _sse_json(response):
    for line in response.text.splitlines():
        if line.startswith("data:"):
            return json.loads(line[5:])
    return response.json()


class RemoteOAuthFlowTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        with patch.dict(os.environ, {"PAPRIKA_MCP_SECRET": SECRET, "PAPRIKA_MCP_BASE_URL": BASE_URL}):
            import paprika_mcp.remote as remote

            cls.remote = importlib.reload(remote)

    def test_full_flow_reaches_tool_with_users_paprika_token(self):
        app = self.remote.mcp.http_app()
        with TestClient(app, base_url=BASE_URL, follow_redirects=False) as client:
            # Unauthenticated MCP requests are challenged.
            unauth = client.post("/mcp", json={"jsonrpc": "2.0", "id": 1, "method": "ping"})
            self.assertEqual(unauth.status_code, 401)
            self.assertIn("www-authenticate", {k.lower() for k in unauth.headers})

            # Dynamic client registration.
            reg = client.post(
                "/register",
                json={
                    "redirect_uris": [REDIRECT_URI],
                    "token_endpoint_auth_method": "none",
                    "grant_types": ["authorization_code", "refresh_token"],
                    "response_types": ["code"],
                    "client_name": "test",
                },
            )
            self.assertEqual(reg.status_code, 201, reg.text)
            client_id = reg.json()["client_id"]

            # Authorize -> redirected to the Paprika login page.
            verifier, challenge = _pkce()
            auth = client.get(
                "/authorize",
                params={
                    "response_type": "code",
                    "client_id": client_id,
                    "redirect_uri": REDIRECT_URI,
                    "code_challenge": challenge,
                    "code_challenge_method": "S256",
                    "state": "xyz",
                },
            )
            self.assertEqual(auth.status_code, 302, auth.text)
            login_url = urlparse(auth.headers["location"])
            self.assertEqual(login_url.path, "/login")
            txn = parse_qs(login_url.query)["txn"][0]
            self.assertEqual(client.get("/login", params={"txn": txn}).status_code, 200)

            # Log in (Paprika call mocked) -> redirected back with a code.
            with patch("paprika_mcp.oauth.PaprikaClient.login", return_value="PAPRIKA-TOKEN") as login:
                done = client.post("/login", data={"txn": txn, "email": "a@b.c", "password": "pw"})
            login.assert_called_once_with("a@b.c", "pw")
            self.assertEqual(done.status_code, 302, done.text)
            callback = urlparse(done.headers["location"])
            self.assertTrue(done.headers["location"].startswith(REDIRECT_URI))
            query = parse_qs(callback.query)
            self.assertEqual(query["state"], ["xyz"])

            # Token exchange with PKCE; a wrong verifier is rejected.
            token_req = {
                "grant_type": "authorization_code",
                "code": query["code"][0],
                "redirect_uri": REDIRECT_URI,
                "client_id": client_id,
            }
            bad = client.post("/token", data={**token_req, "code_verifier": "wrong" * 10})
            self.assertEqual(bad.json()["error"], "invalid_grant")
            started = []

            async def start_index(account, token):
                started.append((account, token))

            with patch.object(self.remote.auth, "_start_index", start_index):
                tok = client.post("/token", data={**token_req, "code_verifier": verifier})
            self.assertEqual(tok.status_code, 200, tok.text)
            tokens = tok.json()
            self.assertNotIn("PAPRIKA-TOKEN", json.dumps(tokens))
            self.assertEqual(started, [(account_id(SECRET, "a@b.c"), "PAPRIKA-TOKEN")])

            # Refresh works too.
            refreshed = client.post(
                "/token",
                data={"grant_type": "refresh_token", "refresh_token": tokens["refresh_token"], "client_id": client_id},
            )
            self.assertEqual(refreshed.status_code, 200, refreshed.text)
            access = refreshed.json()["access_token"]

            # Authenticated tool call gets a client built from this user's Paprika token.
            init = _mcp_call(
                client,
                access,
                "initialize",
                {"protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "t", "version": "1"}},
                1,
            )
            self.assertEqual(init.status_code, 200, init.text)
            session_id = init.headers.get("mcp-session-id")
            _mcp_call(client, access, "notifications/initialized", {}, None, session_id)

            seen = {}

            def fake_status(self):
                seen["token"] = self._token
                return {"recipes": 3}

            with patch("paprika_mcp.client.PaprikaClient.get_sync_status", fake_status):
                call = _mcp_call(
                    client, access, "tools/call", {"name": "get_sync_status", "arguments": {}}, 2, session_id
                )
            self.assertEqual(call.status_code, 200, call.text)
            result = _sse_json(call)["result"]
            self.assertFalse(result.get("isError"), result)
            self.assertEqual(seen["token"], "PAPRIKA-TOKEN")

    def test_bad_login_rerenders_form(self):
        import httpx

        app = self.remote.mcp.http_app()
        sealer = self.remote.auth._sealer
        txn = sealer.seal(
            "txn",
            {
                "client_id": "c",
                "redirect_uri": REDIRECT_URI,
                "redirect_uri_provided_explicitly": True,
                "state": None,
                "code_challenge": "x",
                "scopes": [],
                "resource": None,
            },
            ttl=60,
        )
        err = httpx.HTTPStatusError("nope", request=httpx.Request("POST", "http://x"), response=httpx.Response(401))
        with TestClient(app, base_url=BASE_URL, follow_redirects=False) as client:
            with patch("paprika_mcp.oauth.PaprikaClient.login", side_effect=err):
                resp = client.post("/login", data={"txn": txn, "email": "a@b.c", "password": "bad"})
        self.assertEqual(resp.status_code, 400)
        self.assertIn("didn&#x27;t accept", resp.text)
        self.assertNotIn('value="bad"', resp.text)  # password is never echoed back


    def test_login_is_rate_limited(self):
        import httpx

        app = self.remote.mcp.http_app()
        txn = self.remote.auth._sealer.seal(
            "txn",
            {
                "client_id": "c",
                "redirect_uri": REDIRECT_URI,
                "redirect_uri_provided_explicitly": True,
                "state": None,
                "code_challenge": "x",
                "scopes": [],
                "resource": None,
            },
            ttl=60,
        )
        err = httpx.HTTPStatusError("nope", request=httpx.Request("POST", "http://x"), response=httpx.Response(401))
        self.remote.auth._login_limiter = LoginRateLimiter(per_ip=100, per_email=2, global_limit=100)
        with TestClient(app, base_url=BASE_URL, follow_redirects=False) as client:
            with patch("paprika_mcp.oauth.PaprikaClient.login", side_effect=err) as login:
                codes = [
                    client.post("/login", data={"txn": txn, "email": "a@b.c", "password": "bad"}).status_code
                    for _ in range(3)
                ]
        self.assertEqual(codes, [400, 400, 429])
        self.assertEqual(login.call_count, 2)  # the blocked attempt never reaches Paprika
        self.remote.auth._login_limiter = LoginRateLimiter()


class StorageConsentTests(unittest.TestCase):
    """With a stored recipe index, sign-in discloses it and requires consent."""

    def setUp(self):
        from starlette.applications import Starlette

        self.provider = PaprikaOAuthProvider(base_url=BASE_URL, secret=SECRET, stores_recipe_index=True)
        self.app = Starlette(routes=self.provider.get_routes())
        self.txn = self.provider._sealer.seal(
            "txn",
            {
                "client_id": "c",
                "redirect_uri": REDIRECT_URI,
                "redirect_uri_provided_explicitly": True,
                "state": "s",
                "code_challenge": "x",
                "scopes": [],
                "resource": None,
            },
            ttl=60,
        )

    def test_page_discloses_storage_and_requires_consent(self):
        with TestClient(self.app, base_url=BASE_URL, follow_redirects=False) as client:
            page = client.get("/login", params={"txn": self.txn}).text
            self.assertIn("Unofficial", page)
            self.assertIn("encrypted index of your recipes", page)
            self.assertIn("How your data is handled", page)
            self.assertIn('name="consent"', page)
            with patch("paprika_mcp.oauth.PaprikaClient.login", return_value="TOK") as login:
                refused = client.post("/login", data={"txn": self.txn, "email": "Me@x.com", "password": "pw"})
                self.assertEqual(refused.status_code, 400)
                self.assertIn("Tick the box", refused.text)
                login.assert_not_called()
                done = client.post(
                    "/login", data={"txn": self.txn, "email": "Me@x.com", "password": "pw", "consent": "yes"}
                )
        self.assertEqual(done.status_code, 302, done.text)
        code = parse_qs(urlparse(done.headers["location"]).query)["code"][0]
        payload, _ = self.provider._sealer.unseal("code", code)
        self.assertEqual(payload["account"], account_id(SECRET, "me@x.com"))

    def test_access_token_carries_account_claim(self):
        import asyncio

        tokens = self.provider._issue_tokens(
            client_id="c", scopes=[], paprika_token="TOK", account="ACCT", resource=None
        )
        access = asyncio.run(self.provider.load_access_token(tokens.access_token))
        self.assertEqual(access.claims[ACCOUNT_CLAIM], "ACCT")

    def test_tokens_without_account_are_rejected(self):
        import asyncio

        payload = {"client_id": "c", "scopes": [], "paprika_token": "TOK", "resource": None}
        access = self.provider._sealer.seal("access", payload, ttl=60)
        self.assertIsNone(asyncio.run(self.provider.load_access_token(access)))
        refresh = self.provider._sealer.seal("refresh", payload, ttl=60)
        client = type("Client", (), {"client_id": "c"})()
        self.assertIsNone(asyncio.run(self.provider.load_refresh_token(client, refresh)))

    def test_no_storage_means_no_consent_box(self):
        plain = PaprikaOAuthProvider(base_url=BASE_URL, secret=SECRET)
        app = __import__("starlette.applications", fromlist=["Starlette"]).Starlette(routes=plain.get_routes())
        txn = plain._sealer.seal("txn", {"client_id": "c"}, ttl=60)
        with TestClient(app, base_url=BASE_URL) as client:
            page = client.get("/login", params={"txn": txn}).text
        self.assertIn("Unofficial", page)
        self.assertNotIn('name="consent"', page)


if __name__ == "__main__":
    unittest.main()
