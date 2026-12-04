"""FastMCP Cloud / Horizon entrypoint: ``paprika_remote.py:mcp``.

Lives at the repo root so the ``paprika_mcp`` package is importable when the
host loads this file directly. See ``paprika_mcp/remote.py`` for the server.
"""

from paprika_mcp.remote import mcp

__all__ = ["mcp"]

if __name__ == "__main__":
    mcp.run(transport="http", host="127.0.0.1", port=8000)
