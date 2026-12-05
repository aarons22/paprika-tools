"""Server icon shared by the local and remote MCP servers."""

from __future__ import annotations

import base64
from importlib.resources import files

from mcp.types import Icon


def server_icons() -> list[Icon]:
    """The Paprika app icon as an inline data URI, so no route has to serve it."""
    data = files("paprika_mcp").joinpath("assets/icon.png").read_bytes()
    src = "data:image/png;base64," + base64.b64encode(data).decode("ascii")
    return [Icon(src=src, mimeType="image/png", sizes=["256x256"])]
