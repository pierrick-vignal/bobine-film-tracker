"""Names, paths and local settings shared by every app of the hub."""

import json
import os
import threading
from pathlib import Path

HUB_NAME = "Repaire"
FILMS_NAME = "Bobine"
MONEY_NAME = "Coffre"
FILMS_PATH = "/bobine"
MONEY_PATH = "/coffre"

HOST = "127.0.0.1"
PORT = 8484

PACKAGE_DIR = Path(__file__).parent


# Windows refuses to swap a file that another thread is reading.
settings_lock = threading.RLock()


def data_dir() -> Path:
    path = Path(os.environ.get("REPAIRE_DATA", PACKAGE_DIR.parent / "data"))
    path.mkdir(parents=True, exist_ok=True)
    return path


def read_settings() -> dict:
    path = data_dir() / "settings.json"
    with settings_lock:
        try:
            return json.loads(path.read_text("utf-8")) if path.exists() else {}
        except ValueError:  # damaged: set it aside, so that the app still starts
            path.replace(path.with_suffix(".damaged"))
            return {}


def save_setting(name: str, value: str | dict) -> None:
    """Write a complete file, then swap it in, so the settings are never half written."""
    path = data_dir() / "settings.json"
    temporary = path.with_suffix(".tmp")
    with settings_lock:
        temporary.write_text(json.dumps(read_settings() | {name: value}, indent=2), "utf-8")
        temporary.replace(path)


def tmdb_key() -> str:
    return os.environ.get("TMDB_API_KEY") or read_settings().get("tmdb_key", "")
