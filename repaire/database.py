"""SQLite connection, schema creation and rolling backups."""

import sqlite3
from collections.abc import Iterator
from contextlib import closing
from datetime import date
from pathlib import Path

from .config import PACKAGE_DIR, data_dir, read_settings

BACKUPS_KEPT = 7


def connect() -> sqlite3.Connection:
    connection = sqlite3.connect(
        data_dir() / "repaire.db", check_same_thread=False, timeout=30
    )
    connection.row_factory = sqlite3.Row
    connection.execute("PRAGMA foreign_keys = ON")
    return connection


def get_database() -> Iterator[sqlite3.Connection]:
    """FastAPI dependency: commit on success, roll back on error."""
    with closing(connect()) as connection, connection:
        yield connection


def initialise() -> None:
    folder = PACKAGE_DIR / "films"
    with closing(connect()) as connection, connection:
        connection.execute("PRAGMA journal_mode = WAL")
        for name in ("schema.sql", "views.sql"):
            connection.executescript((folder / name).read_text("utf-8"))


def copy_to(target: Path) -> None:
    """Write a complete copy, then swap it in, so a copy is never half written."""
    temporary = target.with_suffix(".tmp")
    with closing(connect()) as source, closing(sqlite3.connect(temporary)) as copy:
        source.backup(copy)
    temporary.replace(target)


def copy_outside() -> None:
    """Refresh the copy kept in the folder chosen in the settings, if any."""
    folder = read_settings().get("backup_folder")
    if folder and Path(folder).is_dir():
        copy_to(Path(folder) / "repaire-backup.db")


def backup() -> None:
    """Keep one copy of the database per day, for the last few days of use."""
    copy_outside()
    folder = data_dir() / "backups"
    folder.mkdir(exist_ok=True)
    target = folder / f"repaire-{date.today().isoformat()}.db"
    if not target.exists():
        copy_to(target)
    for old in sorted(folder.glob("repaire-*.db"))[:-BACKUPS_KEPT]:
        old.unlink()
