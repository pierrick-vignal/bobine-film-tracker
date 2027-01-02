"""Names, paths and local settings shared by every app of the hub."""

import json
import os
import threading
from contextvars import ContextVar
from functools import cache
from pathlib import Path

import httpx

HUB_NAME = "Repaire"
FILMS_NAME = "Bobine"
MONEY_NAME = "Coffre"
FILMS_PATH = "/bobine"
MONEY_PATH = "/coffre"

GUEST = "guest"  # folder shared by the visitors without an account
OWNER = "1"  # the folder of the first account

HOST = "127.0.0.1"
PORT = 8484

PACKAGE_DIR = Path(__file__).parent

# Shared by every client: loading the certificates takes a third of a second each time.
TLS = httpx.create_ssl_context()


# Windows refuses to swap a file that another thread is reading.
settings_lock = threading.RLock()


# Folder of the person signed in, when the app is online with an account for each person.
account_dir: ContextVar[Path | None] = ContextVar("account_dir", default=None)


def online() -> bool:
    """REPAIRE_HOST is the public name of the server, such as bobine.example.com."""
    return bool(os.environ.get("REPAIRE_HOST"))


def guest() -> bool:
    """Online, a visitor without an account: they look around and save nothing."""
    folder = account_dir.get()
    return folder is not None and folder.name == GUEST


def owner() -> bool:
    """The person who runs the app. Online, theirs is the first account created."""
    folder = account_dir.get()
    return folder is None or folder.name == OWNER


@cache
def made(path: Path) -> Path:
    """Create the folder once: the disk of a host is on a network, where each call counts."""
    path.mkdir(parents=True, exist_ok=True)
    return path


def root_dir() -> Path:
    return made(Path(os.environ.get("REPAIRE_DATA", PACKAGE_DIR.parent / "data")))


def data_dir() -> Path:
    return made(account_dir.get() or root_dir())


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
