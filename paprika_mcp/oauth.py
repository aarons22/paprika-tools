"""Stateless OAuth authorization server that turns a Paprika login into an MCP token.

claude.ai custom connectors authenticate with OAuth only, so the remote server acts
as its own tiny authorization server:

1. The client registers dynamically (RFC 7591) and is sent to ``/login``.
2. The user enters their Paprika email/password on that page. The server exchanges
   them for a Paprika bearer token and immediately discards the password.
3. The Paprika token is sealed (encrypted + authenticated) into the authorization
   code, and then into the access/refresh tokens handed back to the client.
4. On every MCP request the access token is unsealed to recover that user's
   Paprika token.

OAuth artifacts (client_id, login transaction, authorization code, access and
refresh tokens) are Fernet blobs sealed with ``PAPRIKA_MCP_SECRET``. When the
durable index Worker is enabled, it separately keeps an encrypted Paprika token
in Cloudflare R2 for daily sync checks, for up to 90 days after connection.

Sign-in attempts are rate limited (per client IP, per email, and globally) so
``/login`` can't be used to test stolen Paprika passwords in bulk.

Accepted limitations of the stateless design (fine for a personal server):
- An authorization code can be replayed until it expires (5 minutes). PKCE means a
  replay also needs the original code_verifier.
- Tokens can't be revoked individually; rotate ``PAPRIKA_MCP_SECRET`` to revoke all.
"""

from __future__ import annotations

import base64
import hashlib
import html
import json
import time
import zlib
from collections import deque
from typing import Any, Awaitable, Callable

import anyio
import httpx
from cryptography.fernet import Fernet, InvalidToken
from mcp.server.auth.provider import (
    AuthorizationCode,
    AuthorizationParams,
    RefreshToken,
    TokenError,
    construct_redirect_uri,
)
from mcp.shared.auth import OAuthClientInformationFull, OAuthToken
from pydantic import AnyHttpUrl
from starlette.requests import Request
from starlette.responses import HTMLResponse, RedirectResponse, Response
from starlette.routing import Route

from fastmcp.server.auth.auth import (
    AccessToken,
    ClientRegistrationOptions,
    OAuthProvider,
)

from .client import PaprikaClient
from .index_store import INDEX_TTL_SECONDS, account_id

LOGIN_PATH = "/login"

TXN_TTL_SECONDS = 15 * 60
AUTH_CODE_TTL_SECONDS = 5 * 60
ACCESS_TOKEN_TTL_SECONDS = 7 * 24 * 60 * 60
REFRESH_TOKEN_TTL_SECONDS = 365 * 24 * 60 * 60

PAPRIKA_TOKEN_CLAIM = "paprika_token"
# HMAC of the Paprika email under the server secret; keys the stored recipe index.
ACCOUNT_CLAIM = "paprika_account"

# Sign-in attempt limits (sliding windows). Kept in memory, so they reset when an
# instance restarts; good enough to stop bulk credential testing.
LOGIN_LIMIT_WINDOW_SECONDS = 15 * 60
LOGIN_LIMIT_PER_IP = 10          # attempts per IP per window
LOGIN_LIMIT_PER_EMAIL = 5        # failed attempts per email per window
LOGIN_LIMIT_GLOBAL = 120         # attempts across all callers per window


class LoginRateLimiter:
    """Sliding-window counters for sign-in attempts.

    ``X-Forwarded-For`` can be spoofed, so the per-IP cap alone isn't enough;
    the global cap bounds total traffic to Paprika regardless of the claimed IP,
    and the per-email cap stops guessing one account's password.
    """

    def __init__(
        self,
        *,
        window: float = LOGIN_LIMIT_WINDOW_SECONDS,
        per_ip: int = LOGIN_LIMIT_PER_IP,
        per_email: int = LOGIN_LIMIT_PER_EMAIL,
        global_limit: int = LOGIN_LIMIT_GLOBAL,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._window = window
        self._per_ip = per_ip
        self._per_email = per_email
        self._global_limit = global_limit
        self._clock = clock
        self._ip_hits: dict[str, deque[float]] = {}
        self._email_failures: dict[str, deque[float]] = {}
        self._global_hits: deque[float] = deque()

    def _prune(self, hits: deque[float], now: float) -> deque[float]:
        while hits and hits[0] <= now - self._window:
            hits.popleft()
        return hits

    def _bucket(self, table: dict[str, deque[float]], key: str, now: float) -> deque[float]:
        hits = self._prune(table.setdefault(key, deque()), now)
        if len(table) > 10_000:  # bound memory: drop keys with no recent activity
            for stale in [k for k, v in table.items() if not self._prune(v, now)]:
                del table[stale]
            hits = table.setdefault(key, hits)
        return hits

    def allow_attempt(self, ip: str, email: str) -> bool:
        """Record an attempt and return False if any limit is already reached."""
        now = self._clock()
        ip_hits = self._bucket(self._ip_hits, ip, now)
        email_failures = self._bucket(self._email_failures, email.lower(), now)
        self._prune(self._global_hits, now)
        if (
            len(ip_hits) >= self._per_ip
            or len(email_failures) >= self._per_email
            or len(self._global_hits) >= self._global_limit
        ):
            return False
        ip_hits.append(now)
        self._global_hits.append(now)
        return True

    def record_failure(self, email: str) -> None:
        now = self._clock()
        self._bucket(self._email_failures, email.lower(), now).append(now)


def _client_ip(request: Request) -> str:
    forwarded = request.headers.get("x-forwarded-for")
    if forwarded:
        return forwarded.split(",")[0].strip()
    return request.client.host if request.client else "unknown"


class TokenSealer:
    """Seal/unseal JSON payloads with a typed, expiring Fernet envelope."""

    def __init__(self, secret: str) -> None:
        if not secret or len(secret) < 32:
            raise ValueError("PAPRIKA_MCP_SECRET must be at least 32 characters")
        # Derive a Fernet key from any sufficiently long secret string.
        key = base64.urlsafe_b64encode(hashlib.sha256(secret.encode()).digest())
        self._fernet = Fernet(key)

    def seal(self, kind: str, payload: dict[str, Any], ttl: int | None) -> str:
        body = {"k": kind, "p": payload, "exp": int(time.time()) + ttl if ttl else None}
        raw = zlib.compress(json.dumps(body, separators=(",", ":")).encode())
        return self._fernet.encrypt(raw).decode()

    def unseal(self, kind: str, token: str) -> tuple[dict[str, Any], int | None] | None:
        """Return (payload, expires_at) if the token is valid, of this kind, and unexpired."""
        try:
            body = json.loads(zlib.decompress(self._fernet.decrypt(token.encode())))
        except (InvalidToken, ValueError, zlib.error):
            return None
        if body.get("k") != kind:
            return None
        exp = body.get("exp")
        if exp is not None and exp < time.time():
            return None
        return body["p"], exp


class PaprikaOAuthProvider(OAuthProvider):
    """OAuth provider whose "identity provider" is a Paprika email/password login."""

    def __init__(
        self, *, base_url: AnyHttpUrl | str, secret: str, stores_recipe_index: bool = False,
        start_index: Callable[[str, str], Awaitable[None]] | None = None,
    ) -> None:
        """``stores_recipe_index``: the server persists an encrypted recipe index, so
        the sign-in page discloses it and requires the user's consent."""
        super().__init__(
            base_url=base_url,
            client_registration_options=ClientRegistrationOptions(enabled=True),
        )
        self._sealer = TokenSealer(secret)
        self._secret = secret
        self._login_limiter = LoginRateLimiter()
        self._stores_index = stores_recipe_index
        self._start_index = start_index

    # --- Client registration (client_id *is* the sealed client metadata) ---

    async def register_client(self, client_info: OAuthClientInformationFull) -> None:
        metadata = client_info.model_dump(mode="json", exclude={"client_id"}, exclude_none=True)
        # The SDK's registration handler returns this same object, so replacing the
        # client_id here is what the client receives.
        client_info.client_id = self._sealer.seal("client", metadata, ttl=None)

    async def get_client(self, client_id: str) -> OAuthClientInformationFull | None:
        opened = self._sealer.unseal("client", client_id)
        if opened is None:
            return None
        metadata, _ = opened
        return OAuthClientInformationFull.model_validate({**metadata, "client_id": client_id})

    # --- Authorization: hand off to the Paprika login page ---

    async def authorize(
        self, client: OAuthClientInformationFull, params: AuthorizationParams
    ) -> str:
        scopes = params.scopes or []
        if client.scope:
            allowed = set(client.scope.split())
            scopes = [s for s in scopes if s in allowed]
        txn = self._sealer.seal(
            "txn",
            {
                "client_id": client.client_id,
                "redirect_uri": str(params.redirect_uri),
                "redirect_uri_provided_explicitly": params.redirect_uri_provided_explicitly,
                "state": params.state,
                "code_challenge": params.code_challenge,
                "scopes": scopes,
                "resource": params.resource,
            },
            ttl=TXN_TTL_SECONDS,
        )
        return construct_redirect_uri(self._login_url(), txn=txn)

    def _login_url(self) -> str:
        return str(self.base_url).rstrip("/") + LOGIN_PATH

    def get_routes(self, mcp_path: str | None = None) -> list[Route]:
        routes = super().get_routes(mcp_path)
        routes.append(Route(LOGIN_PATH, self._login_endpoint, methods=["GET", "POST"]))
        return routes

    async def _login_endpoint(self, request: Request) -> Response:
        if request.method == "GET":
            txn = request.query_params.get("txn", "")
            if self._sealer.unseal("txn", txn) is None:
                return _error_page("This sign-in link is invalid or has expired. Start again from Claude.")
            return _login_page(txn, stores_index=self._stores_index, durable_index=self._start_index is not None)

        form = await request.form()
        txn = str(form.get("txn", ""))
        email = str(form.get("email", "")).strip()
        password = str(form.get("password", ""))
        opened = self._sealer.unseal("txn", txn)
        if opened is None:
            return _error_page("This sign-in link is invalid or has expired. Start again from Claude.")
        params, _ = opened
        page = {"stores_index": self._stores_index, "durable_index": self._start_index is not None}
        if not email or not password:
            return _login_page(txn, email=email, error="Enter your Paprika email and password.", **page)
        if self._stores_index and form.get("consent") != "yes":
            return _login_page(txn, email=email, error="Tick the box to agree before connecting.", **page)

        if not self._login_limiter.allow_attempt(_client_ip(request), email):
            return _login_page(
                txn,
                email=email,
                error="Too many sign-in attempts. Wait a few minutes and try again.",
                status_code=429,
                **page,
            )

        try:
            paprika_token = await anyio.to_thread.run_sync(PaprikaClient.login, email, password)
        except httpx.HTTPStatusError as exc:
            if exc.response.status_code in (400, 401, 403):
                self._login_limiter.record_failure(email)
                return _login_page(txn, email=email, error="Paprika didn't accept that email and password.", **page)
            return _login_page(txn, email=email, error="Paprika sign-in failed. Try again in a moment.", **page)
        except (httpx.HTTPError, KeyError, ValueError):
            return _login_page(txn, email=email, error="Paprika sign-in failed. Try again in a moment.", **page)

        code = self._sealer.seal(
            "code",
            {
                "paprika_token": paprika_token,
                "account": account_id(self._secret, email),
                "client_id": params["client_id"],
                "redirect_uri": params["redirect_uri"],
                "redirect_uri_provided_explicitly": params["redirect_uri_provided_explicitly"],
                "code_challenge": params["code_challenge"],
                "scopes": params["scopes"],
                "resource": params["resource"],
            },
            ttl=AUTH_CODE_TTL_SECONDS,
        )
        redirect = construct_redirect_uri(params["redirect_uri"], code=code, state=params["state"])
        return RedirectResponse(redirect, status_code=302)

    # --- Authorization code ---

    async def load_authorization_code(
        self, client: OAuthClientInformationFull, authorization_code: str
    ) -> AuthorizationCode | None:
        opened = self._sealer.unseal("code", authorization_code)
        if opened is None:
            return None
        data, exp = opened
        if data["client_id"] != client.client_id or not data.get("account"):
            return None
        return AuthorizationCode(
            code=authorization_code,
            client_id=data["client_id"],
            redirect_uri=AnyHttpUrl(data["redirect_uri"]),
            redirect_uri_provided_explicitly=data["redirect_uri_provided_explicitly"],
            code_challenge=data["code_challenge"],
            scopes=data["scopes"],
            resource=data.get("resource"),
            expires_at=float(exp or 0),
        )

    async def exchange_authorization_code(
        self, client: OAuthClientInformationFull, authorization_code: AuthorizationCode
    ) -> OAuthToken:
        opened = self._sealer.unseal("code", authorization_code.code)
        if opened is None:
            raise TokenError("invalid_grant", "Authorization code is invalid or expired.")
        data, _ = opened
        if self._start_index is not None:
            try:
                await self._start_index(data["account"], data["paprika_token"])
            except Exception as exc:
                raise TokenError("server_error", "Could not start recipe indexing; reconnect and try again.") from exc
        return self._issue_tokens(
            client_id=data["client_id"],
            scopes=authorization_code.scopes,
            paprika_token=data["paprika_token"],
            account=data["account"],
            resource=data.get("resource"),
        )

    # --- Refresh token ---

    async def load_refresh_token(
        self, client: OAuthClientInformationFull, refresh_token: str
    ) -> RefreshToken | None:
        opened = self._sealer.unseal("refresh", refresh_token)
        if opened is None:
            return None
        data, exp = opened
        if data["client_id"] != client.client_id or not data.get("account"):
            return None
        return RefreshToken(
            token=refresh_token,
            client_id=data["client_id"],
            scopes=data["scopes"],
            expires_at=exp,
            resource=data.get("resource"),
        )

    async def exchange_refresh_token(
        self,
        client: OAuthClientInformationFull,
        refresh_token: RefreshToken,
        scopes: list[str],
    ) -> OAuthToken:
        opened = self._sealer.unseal("refresh", refresh_token.token)
        if opened is None:
            raise TokenError("invalid_grant", "Refresh token is invalid or expired.")
        data, _ = opened
        if not set(scopes).issubset(data["scopes"]):
            raise TokenError("invalid_scope", "Requested scopes exceed the original grant.")
        return self._issue_tokens(
            client_id=data["client_id"],
            scopes=scopes or data["scopes"],
            paprika_token=data["paprika_token"],
            account=data["account"],
            resource=data.get("resource"),
        )

    # --- Access token ---

    async def load_access_token(self, token: str) -> AccessToken | None:  # type: ignore[override]
        opened = self._sealer.unseal("access", token)
        if opened is None:
            return None
        data, exp = opened
        if not data.get("account"):
            return None
        return AccessToken(
            token=token,
            client_id=data["client_id"],
            scopes=data["scopes"],
            expires_at=exp,
            resource=data.get("resource"),
            claims={PAPRIKA_TOKEN_CLAIM: data["paprika_token"], ACCOUNT_CLAIM: data["account"]},
        )

    async def revoke_token(self, token: AccessToken | RefreshToken) -> None:
        # Stateless tokens can't be revoked individually; rotate PAPRIKA_MCP_SECRET instead.
        return None

    def _issue_tokens(
        self,
        *,
        client_id: str,
        scopes: list[str],
        paprika_token: str,
        account: str,
        resource: str | None,
    ) -> OAuthToken:
        payload = {
            "client_id": client_id,
            "scopes": scopes,
            "paprika_token": paprika_token,
            "account": account,
            "resource": resource,
        }
        return OAuthToken(
            access_token=self._sealer.seal("access", payload, ttl=ACCESS_TOKEN_TTL_SECONDS),
            token_type="Bearer",
            expires_in=ACCESS_TOKEN_TTL_SECONDS,
            refresh_token=self._sealer.seal("refresh", payload, ttl=REFRESH_TOKEN_TTL_SECONDS),
            scope=" ".join(scopes) if scopes else None,
        )


# --- Login page HTML ---

_PAGE = """<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Connect Paprika</title>
<style>
  body {{ font-family: -apple-system, system-ui, sans-serif; background: #f6f4f1; color: #222;
         display: flex; min-height: 100vh; align-items: center; justify-content: center; margin: 0; }}
  main {{ background: #fff; padding: 2rem; border-radius: 12px; width: min(360px, 90vw);
          box-shadow: 0 2px 12px rgba(0,0,0,.08); }}
  h1 {{ font-size: 1.25rem; margin: 0 0 .5rem; }}
  p {{ color: #555; font-size: .9rem; line-height: 1.4; }}
  label {{ display: block; font-size: .85rem; margin: 1rem 0 .25rem; }}
  input {{ width: 100%; box-sizing: border-box; padding: .6rem; font-size: 1rem;
           border: 1px solid #ccc; border-radius: 6px; }}
  button {{ margin-top: 1.25rem; width: 100%; padding: .7rem; font-size: 1rem; border: 0;
            border-radius: 6px; background: #c0392b; color: #fff; cursor: pointer; }}
  .error {{ color: #b00020; font-size: .9rem; }}
  .notice {{ background: #faf6ef; border: 1px solid #eadfcd; border-radius: 8px; padding: .25rem .9rem; margin: 1rem 0; }}
  .notice p {{ margin: .6rem 0; font-size: .85rem; }}
  .consent {{ display: flex; gap: .5rem; align-items: flex-start; font-size: .85rem; color: #333; margin-top: 1rem; }}
  .consent input {{ width: auto; margin-top: .15rem; }}
</style>
</head>
<body><main>{body}</main></body>
</html>"""


_INDEX_DAYS = INDEX_TTL_SECONDS // 86400

_STORAGE_NOTICE = f"""
  <p><strong>Your recipes are stored, encrypted, on this server's storage.</strong> To make recipe
  search fast, the server keeps an index of your recipes (names, categories, ratings, times and
  ingredient text) in Cloudflare storage run by this server's operator, not by Paprika.</p>
  <p>It's encrypted with a key tied to your account and this server's secret key, so the stored data
  can't be read on its own. The server's operator holds that key and could decrypt it.</p>
  <p>It's deleted {_INDEX_DAYS} days after its last successful sync, or right away if you ask Claude to delete your
  stored data.</p>"""

_DURABLE_NOTICE = """
  <p>An encrypted copy of your Paprika token is kept in Cloudflare storage. A daily job uses it
  to check for recipe changes and update the index. It stops working 90 days after connection
  and is removed by the next daily cleanup.
  The server operator can decrypt it. Deleting your stored data stops the job and removes
  the token and index. Disconnecting the connector alone does not delete stored data.</p>"""

_STORAGE_CONSENT = """
  <label class="consent"><input type="checkbox" name="consent" value="yes" required>
  <span>I understand this connector is unofficial, and I agree to an encrypted index of my recipes
  being stored on this server's storage, not Paprika's.</span></label>"""

_DURABLE_CONSENT = """
  <label class="consent"><input type="checkbox" name="consent" value="yes" required>
  <span>I agree to an encrypted recipe index and a copy of my Paprika token being stored in
  Cloudflare for daily recipe sync, stopping after 90 days and removed by the next daily cleanup.</span></label>"""


def _login_page(
    txn: str,
    *,
    email: str = "",
    error: str | None = None,
    status_code: int | None = None,
    stores_index: bool = False,
    durable_index: bool = False,
) -> HTMLResponse:
    error_html = f'<p class="error">{html.escape(error)}</p>' if error else ""
    body = f"""
<h1>Connect your Paprika account</h1>
<div class="notice">
  <p><strong>Unofficial.</strong> This connector isn't made, endorsed or supported by Paprika. It uses
  Paprika's undocumented API, which may change or break at any time.</p>
  <p>Your password is sent to Paprika once to get an access token, then discarded. It isn't stored.</p>{_STORAGE_NOTICE if stores_index else ""}{_DURABLE_NOTICE if durable_index else ""}
</div>
{error_html}
<form method="post" action="{LOGIN_PATH}">
  <input type="hidden" name="txn" value="{html.escape(txn)}">
  <label for="email">Paprika email</label>
  <input id="email" name="email" type="email" autocomplete="username" required value="{html.escape(email)}">
  <label for="password">Password</label>
  <input id="password" name="password" type="password" autocomplete="current-password" required>{_DURABLE_CONSENT if durable_index else (_STORAGE_CONSENT if stores_index else "")}
  <button type="submit">Connect</button>
</form>"""
    if status_code is None:
        status_code = 400 if error else 200
    return HTMLResponse(_PAGE.format(body=body), status_code=status_code)


def _error_page(message: str) -> HTMLResponse:
    body = f"<h1>Can't connect Paprika</h1><p>{html.escape(message)}</p>"
    return HTMLResponse(_PAGE.format(body=body), status_code=400)
