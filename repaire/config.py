"""Names, paths and local settings shared by every app of the hub."""

import json
import os
from pathlib import Path

HUB_NAME = "Repaire"
FILMS_NAME = "Bobine"
MONEY_NAME = "Coffre"
FILMS_PATH = "/bobine"

HOST = "127.0.0.1"
PORT = 8484

PACKAGE_DIR = Path(__file__).parent


def data_dir() -> Path:
    path = Path(os.environ.get("REPAIRE_DATA", PACKAGE_DIR.parent / "data"))
    path.mkdir(parents=True, exist_ok=True)
    return path


def read_settings() -> dict:
    path = data_dir() / "settings.json"
    return json.loads(path.read_text("utf-8")) if path.exists() else {}


def save_setting(name: str, value: str) -> None:
    settings = read_settings() | {name: value}
    (data_dir() / "settings.json").write_text(json.dumps(settings, indent=2), "utf-8")


def tmdb_key() -> str:
    return os.environ.get("TMDB_API_KEY") or read_settings().get("tmdb_key", "")
