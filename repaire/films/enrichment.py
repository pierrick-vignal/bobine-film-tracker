"""Background task that fills posters, descriptions and episodes from TMDB."""

import threading
from concurrent.futures import ThreadPoolExecutor, as_completed
from contextlib import closing
from contextvars import copy_context
from datetime import UTC, datetime, timedelta
from pathlib import Path

from .. import config
from .. import database as db
from . import tmdb
from .library import now, save_details

states: dict[Path, dict] = {}  # one per data folder
lock = threading.Lock()
one_at_a_time = threading.Lock()  # TMDB limits the requests of a whole server
stopping = threading.Event()


def progress() -> dict:
    return states.setdefault(
        config.data_dir(), {"running": False, "done": 0, "total": 0, "error": ""})


def outdated_titles(database) -> list:
    """Series are refreshed weekly (new episodes), films monthly."""
    current = datetime.now(UTC)
    return database.execute(
        """
        SELECT id, media_type, tmdb_id FROM library
        WHERE status IN ('seen', 'planned') AND tmdb_id IS NOT NULL
          AND (details_updated_at IS NULL
               OR details_updated_at < CASE media_type WHEN 'show' THEN ? ELSE ? END)
        ORDER BY details_updated_at IS NOT NULL, last_watched_at DESC
        """,
        ((current - timedelta(days=7)).isoformat(), (current - timedelta(days=30)).isoformat()),
    ).fetchall()


def run() -> None:
    try:
        with one_at_a_time, closing(db.connect()) as database:
            # Look again after each round: an import may have added titles meanwhile.
            while (rows := outdated_titles(database)) and refresh(database, rows):
                pass
    except Exception as error:
        progress()["error"] = f"The update stopped: {error}"
        raise
    finally:
        progress()["running"] = False


def refresh(database, rows: list) -> bool:
    """Update these titles. Tell whether it went to the end."""
    state = progress()
    state["total"] += len(rows)
    with ThreadPoolExecutor(6) as pool:
        tasks = {pool.submit(tmdb.details, row["media_type"], row["tmdb_id"]): row
                 for row in rows}
        for task in as_completed(tasks):
            row = tasks[task]
            if stopping.is_set():
                pool.shutdown(wait=False, cancel_futures=True)
                return False
            try:
                fields, episodes, related = task.result()
                with database:
                    save_details(database, row["id"], fields, episodes, related)
            except tmdb.TmdbError as error:
                if error.status != 404:
                    pool.shutdown(wait=False, cancel_futures=True)
                    state["error"] = str(error)
                    return False
                with database:  # gone from TMDB: do not ask again every time
                    database.execute("UPDATE titles SET details_updated_at = ? WHERE id = ?",
                                     (now(), row["id"]))
            state["done"] += 1
    return True


def start() -> None:
    with lock:
        if progress()["running"] or not config.tmdb_key():
            return
        progress().update(running=True, done=0, total=0, error="")
        stopping.clear()
    threading.Thread(target=copy_context().run, args=(run,), daemon=True).start()
