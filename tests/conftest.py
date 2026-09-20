"""A fake Paprika API behind httpx.MockTransport, so tests never touch the network."""

from __future__ import annotations

import base64
import gzip
import json
import re
from pathlib import Path

import pytest

from paprika_mcp import client as client_module
from paprika_mcp import server
from paprika_mcp.client import PaprikaClient
from paprika_mcp.recipe_cache import RecipeCache

import httpx

PNG_BYTES = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNkYPhfDwAChwGA60e6kgAAAABJRU5ErkJggg=="
)
JPEG_BYTES = b"\xff\xd8\xff\xe0" + b"\x00" * 32 + b"\xff\xd9"


def make_recipe(uid: str, name: str, **fields) -> dict:
    recipe = {
        "uid": uid,
        "name": name,
        "ingredients": "",
        "directions": "",
        "description": "",
        "notes": "",
        "nutritional_info": "",
        "servings": "",
        "difficulty": "",
        "prep_time": "",
        "cook_time": "",
        "total_time": "",
        "rating": 0,
        "categories": [],
        "source": "",
        "source_url": "",
        "image_url": "",
        "photo": "",
        "photo_hash": "",
        "photo_large": None,
        "photo_url": None,
        "created": "2026-01-01 00:00:00",
        "on_favorites": False,
        "on_grocery_list": None,
        "in_trash": False,
        "is_pinned": False,
        "scale": None,
        "hash": "hash-" + uid,
    }
    recipe.update(fields)
    return recipe


class FakePaprika:
    """In-memory stand-in for the parts of the Paprika API the tools use."""

    def __init__(self) -> None:
        self.recipes: dict[str, dict] = {}
        self.uploads: list[dict] = []  # one entry per recipe POST: {uid, recipe, photo}
        self.images: dict[str, tuple[int, bytes, str]] = {}  # url -> (status, body, content-type)
        self.requests: list[httpx.Request] = []

    def add(self, recipe: dict) -> dict:
        self.recipes[recipe["uid"]] = recipe
        return recipe

    def handler(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        url = str(request.url)
        path = request.url.path

        if url in self.images:
            status, body, content_type = self.images[url]
            return httpx.Response(status, content=body, headers={"content-type": content_type})
        if not url.startswith(client_module.BASE_URL):
            return httpx.Response(404, content=b"no such host in the fake")

        if path == "/api/v1/account/login/":
            return httpx.Response(200, json={"result": {"token": "test-token"}})
        if request.headers.get("Authorization") != "Bearer test-token":
            return httpx.Response(401, json={"error": "unauthorized"})

        if path == "/api/v2/sync/recipes/":
            pairs = [{"uid": r["uid"], "hash": r["hash"]} for r in self.recipes.values()]
            return httpx.Response(200, json={"result": pairs})

        match = re.fullmatch(r"/api/v2/sync/recipe/([^/]+)/", path)
        if match:
            uid = match.group(1)
            if request.method == "GET":
                if uid not in self.recipes:
                    return httpx.Response(200, json={"error": {"code": 0, "message": "Recipe not found."}})
                return httpx.Response(200, json={"result": self.recipes[uid]})
            recipe, photo = _parse_recipe_upload(request)
            self.uploads.append({"uid": uid, "recipe": recipe, "photo": photo})
            self.recipes[uid] = recipe
            return httpx.Response(200, json={"result": True})

        return httpx.Response(404, content=f"unhandled {path}".encode())


def _parse_recipe_upload(request: httpx.Request) -> tuple[dict, dict | None]:
    """Pull the gzipped recipe JSON and any photo out of a multipart body."""
    content_type = request.headers["content-type"]
    boundary = content_type.split("boundary=")[1].encode()
    recipe = None
    photo = None
    for part in request.content.split(b"--" + boundary):
        if b"\r\n\r\n" not in part:
            continue
        head, body = part.split(b"\r\n\r\n", 1)
        body = body.rsplit(b"\r\n", 1)[0]
        head_text = head.decode(errors="replace")
        if 'name="data"' in head_text:
            recipe = json.loads(gzip.decompress(body))
        elif 'name="photo_upload"' in head_text:
            filename = re.search(r'filename="([^"]+)"', head_text).group(1)
            mime = re.search(r"Content-Type: (\S+)", head_text).group(1)
            photo = {"filename": filename, "mime_type": mime, "data": body}
    assert recipe is not None, "multipart body had no data field"
    return recipe, photo


@pytest.fixture
def fake() -> FakePaprika:
    return FakePaprika()


@pytest.fixture
def client(fake: FakePaprika, monkeypatch: pytest.MonkeyPatch) -> PaprikaClient:
    monkeypatch.setattr(client_module, "MIN_REQUEST_INTERVAL", 0)
    return PaprikaClient(
        email="u@example.com",
        password="secret",
        transport=httpx.MockTransport(fake.handler),
    )


@pytest.fixture
def tools(client: PaprikaClient, tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """The server module wired to the fake API and a temp recipe cache."""
    monkeypatch.setattr(server, "_client", lambda: client)
    monkeypatch.setattr(server, "_recipe_cache", RecipeCache(tmp_path / "recipes_cache.json"))
    monkeypatch.setattr(server, "_image_generator", lambda: None)
    return server
