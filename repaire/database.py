"""SQLite connection, schema creation and rolling backups."""

import logging
import sqlite3
import threading
from collections.abc import Iterator
from contextlib import closing, contextmanager
from datetime import date, datetime
from pathlib import Path
from typing import Annotated

from fastapi import Depends

from .config import PACKAGE_DIR, data_dir, online, read_settings

BACKUPS_KEPT = 7
IDLE_KEPT = 2  # connections, for each database

idle: dict[Path, list[sqlite3.Connection]] = {}  # by file: nobody gets the data of another account
idle_lock = threading.Lock()


def connect(path: Path | None = None) -> sqlite3.Connection:
    connection = sqlite3.connect(
        path or data_dir() / "repaire.db", check_same_thread=False, timeout=30
    )
    connection.row_factory = sqlite3.Row
    connection.execute("PRAGMA foreign_keys = ON")
    return connection


@contextmanager
def kept(path: Path, schema: str = "") -> Iterator[sqlite3.Connection]:
    """A connection that commits on success and rolls back on error.

    Online it stays open for the next request: the disk of the host is on a network, where opening
    a database takes longer than reading it. So never replace its file while the app runs.
    """
    with idle_lock:
        connection = idle[path].pop() if idle.get(path) else None
    if connection is None:
        connection = connect(path)
        connection.executescript(schema)
    try:
        with connection:
            yield connection
        with idle_lock:
            if online() and len(idle.setdefault(path, [])) < IDLE_KEPT:
                idle[path].append(connection)
                connection = None
    finally:
        if connection:
            connection.close()


def close_kept() -> None:
    with idle_lock:
        for connections in idle.values():
            while connections:
                connections.pop().close()


def get_database() -> Iterator[sqlite3.Connection]:
    """FastAPI dependency: commit on success, roll back on error."""
    with kept(data_dir() / "repaire.db") as connection:
        yield connection


Database = Annotated[sqlite3.Connection, Depends(get_database)]


def initialise() -> None:
    with closing(connect()) as connection, connection:
        connection.execute("PRAGMA journal_mode = WAL")
        for name in ("films/schema.sql", "films/views.sql", "money/schema.sql"):
            connection.executescript((PACKAGE_DIR / name).read_text("utf-8"))
        # A database made before these columns existed does not get them from the schema.
        columns = {column["name"] for column in connection.execute("PRAGMA table_info(accounts)")}
        for name in ("referral", "referral_mine", "referral_friend", "referral_terms",
                     "referral_page", "referral_picks"):
            if name not in columns:
                connection.execute(
                    f"ALTER TABLE accounts ADD COLUMN {name} TEXT NOT NULL DEFAULT ''")
        if "referral_rank" not in columns:
            connection.execute("ALTER TABLE accounts ADD COLUMN referral_rank INTEGER")
        columns = {row["name"] for row in connection.execute("PRAGMA table_info(month_lines)")}
        for name in {"color", "emoji"} - columns:
            connection.execute(
                f"ALTER TABLE month_lines ADD COLUMN {name} TEXT NOT NULL DEFAULT ''")
    if online():
        # Keep it open from now on: on a network disk, two first users of a database block each
        # other for the whole timeout, and the first page of a person waited for that.
        with kept(data_dir() / "repaire.db") as connection:
            connection.execute("SELECT count(*) FROM accounts").fetchone()


def copy_to(target: Path) -> None:
    """Write a complete copy, then swap it in, so a copy is never half written."""
    temporary = target.with_suffix(".tmp")
    with closing(connect()) as source, closing(sqlite3.connect(temporary)) as copy:
        source.backup(copy)
    temporary.replace(target)


def holdings(path: Path) -> list[int]:
    """How many titles and accounts a database holds. A damaged one holds nothing."""
    counts = []
    for table in ("titles", "accounts"):
        try:
            with closing(sqlite3.connect(path)) as connection:
                counts += connection.execute(f"SELECT count(*) FROM {table}").fetchone()
        except sqlite3.DatabaseError:  # also an older copy, made before this table existed
            counts.append(0)
    return counts


def copy_outside(folder: str) -> None:
    """Refresh the copy kept in the folder chosen in the settings, if any."""
    if not folder or not Path(folder).is_dir():
        return
    target = Path(folder) / "repaire-backup.db"
    # A database started again from nothing must not replace the copy that could restore it.
    if target.exists() and any(old > new for old, new in zip(
            holdings(target), holdings(data_dir() / "repaire.db"))):
        target.replace(target.with_name(f"repaire-backup-{datetime.now():%Y-%m-%d-%H%M%S}.db"))
    copy_to(target)


def backup() -> None:
    """Refresh every copy. A full disk or a locked file must not keep the app from starting."""
    for copy in (lambda: copy_outside(read_settings().get("backup_folder") or ""), copy_daily):
        try:
            copy()
        except (OSError, sqlite3.Error):
            logging.exception("A backup failed")


def copy_daily() -> None:
    """Keep one copy of the database per day, for the last few days of use."""
    folder = data_dir() / "backups"
    folder.mkdir(exist_ok=True)
    target = folder / f"repaire-{date.today().isoformat()}.db"
    if not target.exists():
        copy_to(target)
    for old in sorted(folder.glob("repaire-*.db"))[:-BACKUPS_KEPT]:
        old.unlink()
