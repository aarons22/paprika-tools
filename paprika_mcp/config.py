from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, Optional

try:
    import tomllib as toml
except ModuleNotFoundError:  # Python < 3.11
    import tomli as toml

CONFIG_DIR = Path.home() / "Library" / "Application Support" / "paprika-mcp"
CONFIG_FILE = CONFIG_DIR / "config.toml"
TOKEN_CACHE_FILE = CONFIG_DIR / ".paprika_token.json"
RECIPE_CACHE_FILE = CONFIG_DIR / "recipes_cache.json"


@dataclass
class Settings:
    paprika_email: str
    paprika_password: str
    paprika_port: int = 8000
    # Optional. Enables the AI image tools when set (env REPLICATE_API_TOKEN
    # or `[replicate] api_token` in config.toml).
    replicate_api_token: Optional[str] = None


def ensure_config_dir() -> None:
    CONFIG_DIR.mkdir(parents=True, exist_ok=True)


def load_config_file() -> Dict[str, Any]:
    if not CONFIG_FILE.exists():
        return {}
    data = toml.loads(CONFIG_FILE.read_text())
    return data if isinstance(data, dict) else {}


def save_config(email: str, password: str, port: int) -> None:
    ensure_config_dir()
    lines = ["[paprika]", f"email = \"{email}\"", f"password = \"{password}\"", f"port = {port}"]
    CONFIG_FILE.write_text("\n".join(lines) + "\n")
    CONFIG_FILE.chmod(0o600)


def get_settings(overrides: Optional[Dict[str, str]] = None) -> Settings:
    data = load_config_file()
    paprika = data.get("paprika", {}) if isinstance(data.get("paprika"), dict) else {}

    email = paprika.get("email")
    password = paprika.get("password")
    port = paprika.get("port", 8000)

    import os

    replicate = data.get("replicate", {}) if isinstance(data.get("replicate"), dict) else {}
    replicate_token = replicate.get("api_token") or None

    email = os.getenv("PAPRIKA_EMAIL", email)
    password = os.getenv("PAPRIKA_PASSWORD", password)
    replicate_token = os.getenv("REPLICATE_API_TOKEN", replicate_token) or None
    env_port = os.getenv("PAPRIKA_PORT")
    if env_port:
        port = env_port

    if overrides:
        email = overrides.get("email", email)
        password = overrides.get("password", password)
        if "port" in overrides and overrides["port"] is not None:
            port = overrides["port"]

    if not email or not password:
        raise ValueError("Missing Paprika credentials. Run 'paprika-mcp setup'.")

    try:
        port = int(port)
    except Exception as exc:
        raise ValueError(f"Invalid port: {port}") from exc

    return Settings(
        paprika_email=email,
        paprika_password=password,
        paprika_port=port,
        replicate_api_token=replicate_token,
    )


def token_cache_path() -> Path:
    ensure_config_dir()
    return TOKEN_CACHE_FILE


def recipe_cache_path() -> Path:
    ensure_config_dir()
    return RECIPE_CACHE_FILE
