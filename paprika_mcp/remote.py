"""Remote (hosted) Paprika MCP server for FastMCP Cloud / claude.ai connectors.

Hosted entrypoint: ``paprika_remote.py:mcp`` (repo root), which imports this module.

No Paprika credentials live on the server. Each user signs in through the OAuth
login page served by ``PaprikaOAuthProvider``; their Paprika token travels inside
the sealed access token and is recovered per request.

Required environment:
- ``PAPRIKA_MCP_SECRET``: at least 32 random characters, used to seal OAuth tokens.
- ``PAPRIKA_MCP_BASE_URL``: this server's public URL, e.g. https://paprika-mcp.fastmcp.app
"""

import os

from fastmcp import FastMCP
from fastmcp.server.dependencies import get_access_token

from .client import PaprikaClient
from .oauth import PAPRIKA_TOKEN_CLAIM, PaprikaOAuthProvider

auth = PaprikaOAuthProvider(
    base_url=os.environ.get("PAPRIKA_MCP_BASE_URL", "http://localhost:8000"),
    secret=os.environ["PAPRIKA_MCP_SECRET"],
)

mcp = FastMCP("Unofficial Paprika MCP", auth=auth)


def _client() -> PaprikaClient:
    access_token = get_access_token()
    paprika_token = (access_token.claims or {}).get(PAPRIKA_TOKEN_CLAIM) if access_token else None
    if not paprika_token:
        raise RuntimeError("Not signed in to Paprika; reconnect the Paprika connector.")
    return PaprikaClient(token=paprika_token)


@mcp.tool()
def get_sync_status() -> dict:
    """Get sync status counters for all Paprika resource types.

    Returns change counters (not total counts) that increment on each
    modification, e.g. recipes, categories, grocery lists, meals.
    """
    return _client().get_sync_status()


if __name__ == "__main__":
    mcp.run(transport="http", host="127.0.0.1", port=8000)
