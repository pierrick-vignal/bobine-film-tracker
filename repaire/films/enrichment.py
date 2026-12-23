"""Background task that fills posters, descriptions and episodes from TMDB."""

import threading
from concurrent.futures import ThreadPoolExecutor, as_completed
from contextlib import closing
from datetime import UTC, datetime, timedelta

from .. import config
from .. import database as db
from . import tmdb
from .library import now, save_details

progress = {"running": False, "done": 0, "total": 0, "error": ""}
lock = threading.Lock()


def outdated_titles(database) -> list:
    """Series are refreshed weekly (new episodes), films monthly."""
    current = datetime.now(UTC)
    return database.execute(
        """
        SELECT id, media_type, tmdb_id FROM library
        WHERE status != 'untracked' AND tmdb_id IS NOT NULL
          AND (details_updated_at IS NULL
               OR details_updated_at < CASE media_type WHEN 'show' THEN ? ELSE ? END)
        ORDER BY details_updated_at IS NOT NULL, last_watched_at DESC
        """,
        ((current - timedelta(days=7)).isoformat(), (current - timedelta(days=30)).isoformat()),
    ).fetchall()


def run() -> None:
    try:
        with closing(db.connect()) as database, ThreadPoolExecutor(6) as pool:
            rows = outdated_titles(database)
            progress["total"] = len(rows)
            tasks = {pool.submit(tmdb.details, row["media_type"], row["tmdb_id"]): row
                     for row in rows}
            for task in as_completed(tasks):
                row = tasks[task]
                try:
                    fields, episodes, related = task.result()
                    with database:
                        save_details(database, row["id"], fields, episodes, related)
                except tmdb.TmdbError as error:
                    if error.status != 404:
                        pool.shutdown(wait=False, cancel_futures=True)
                        progress["error"] = str(error)
                        return
                    with database:  # gone from TMDB: do not ask again every time
                        database.execute("UPDATE titles SET details_updated_at = ? WHERE id = ?",
                                         (now(), row["id"]))
                progress["done"] += 1
    except Exception as error:
        progress["error"] = f"The update stopped: {error}"
        raise
    finally:
        progress["running"] = False


def start() -> None:
    with lock:
        if progress["running"] or not config.tmdb_key():
            return
        progress.update(running=True, done=0, total=0, error="")
    threading.Thread(target=run, daemon=True).start()
