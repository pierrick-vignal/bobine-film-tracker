"""Reads and writes on the personal library."""

import sqlite3
from datetime import UTC, date, datetime, timedelta

from .filters import Filters

PAGE_SIZE = 200
CALENDAR_MINIMUM = 6  # only follow series I rated at least this much
CANDIDATE_FIELDS = (
    "media_type", "tmdb_id", "title", "original_title", "year", "overview", "poster_path",
    "backdrop_path", "genre_ids", "original_language", "community_rating", "community_votes",
    "release_date", "is_anime",
)


def now() -> str:
    return datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%S.000Z")


def save_title(database: sqlite3.Connection, fields: dict) -> int:
    """Insert or update a title, matched on its TMDB id, then its Trakt id."""
    row = None
    for name in ("tmdb_id", "trakt_id"):
        if row is None and fields.get(name):
            row = database.execute(
                f"SELECT id FROM titles WHERE media_type = ? AND {name} = ?",
                (fields["media_type"], fields[name]),
            ).fetchone()
    if row:
        update_title(database, row["id"], fields)
        return row["id"]
    names = ", ".join(fields)
    values = ", ".join(f":{name}" for name in fields)
    return database.execute(f"INSERT INTO titles ({names}) VALUES ({values})", fields).lastrowid


def update_title(database, title_id: int, fields: dict) -> None:
    assignments = ", ".join(f"{name} = :{name}" for name in fields)
    database.execute(
        f"UPDATE titles SET {assignments} WHERE id = :row_id", fields | {"row_id": title_id}
    )


def save_details(database, title_id: int, fields: dict, episodes=(), related=()) -> None:
    update_title(database, title_id, fields | {"details_updated_at": now()})
    if episodes:
        database.execute("DELETE FROM episodes WHERE title_id = ?", (title_id,))
        database.executemany(
            """INSERT OR REPLACE INTO episodes (title_id, season, number, name, air_date, runtime)
               VALUES (:title_id, :season, :number, :name, :air_date, :runtime)""",
            [episode | {"title_id": title_id} for episode in episodes],
        )
    if related:
        names = ", ".join(CANDIDATE_FIELDS)
        values = ", ".join(f":{name}" for name in CANDIDATE_FIELDS)
        database.executemany(
            f"INSERT OR REPLACE INTO candidates ({names}) VALUES ({values})", related)
        database.execute("DELETE FROM related WHERE title_id = ?", (title_id,))
        database.executemany(
            "INSERT OR IGNORE INTO related VALUES (?, ?, ?, ?)",
            [(title_id, item["media_type"], item["tmdb_id"], position)
             for position, item in enumerate(related)],
        )


def get_title(database, title_id: int) -> sqlite3.Row | None:
    return database.execute("SELECT * FROM library WHERE id = ?", (title_id,)).fetchone()


def search_library(database, filters: Filters, planned: bool = False,
                   page_size: int = PAGE_SIZE):
    """Return one page of seen (or planned) titles and the total number of matches."""
    clauses, values = filters.library_clauses()
    where = " AND ".join(["planned_at IS NOT NULL" if planned else "status = 'seen'", *clauses])
    order = filters.library_order("planned_at" if planned else "last_watched_at")
    total = database.execute(f"SELECT COUNT(*) FROM library WHERE {where}", values).fetchone()[0]
    rows = database.execute(
        f"SELECT * FROM library WHERE {where} ORDER BY {order} LIMIT ? OFFSET ?",
        [*values, page_size, (filters.page - 1) * page_size],
    ).fetchall()
    return [dict(row) for row in rows], total


def add_my_data(database, titles: list[dict]) -> list[dict]:
    """Add my rating and status to titles that come from TMDB."""
    mine = {
        (row["media_type"], row["tmdb_id"]): row
        for row in database.execute(
            # The library comes last to win: a dismissed title may be in it too, or not.
            """SELECT media_type, tmdb_id, NULL AS rating, 'dismissed' AS status, NULL AS planned_at
               FROM dismissed
               UNION ALL SELECT media_type, tmdb_id, rating, status, planned_at FROM library""")
    }
    for title in titles:
        row = mine.get((title["media_type"], title["tmdb_id"]))
        title["rating"] = row["rating"] if row else None
        title["status"] = row["status"] if row else "untracked"
        title["planned"] = bool(row and row["planned_at"])
    return titles


def upcoming(database, days=90) -> list[dict]:
    """New episodes of the series I liked, one entry per series, season and day."""
    return [dict(row) for row in database.execute(
        """
        SELECT l.id, l.title, l.media_type, l.poster_path, l.rating, e.air_date AS day, e.season,
               MIN(e.number) AS first, MAX(e.number) AS last
        FROM episodes e JOIN library l ON l.id = e.title_id
        WHERE l.rating >= ? AND e.season > 0 AND e.air_date BETWEEN ? AND ?
        GROUP BY l.id, e.season, e.air_date
        ORDER BY day, l.rating DESC, l.title
        """,
        (CALENDAR_MINIMUM, date.today().isoformat(),
         (date.today() + timedelta(days=days)).isoformat()),
    )]


def next_releases(database, limit=12) -> list[dict]:
    """The next date only, for each series."""
    first: dict[int, dict] = {}
    for row in upcoming(database):
        first.setdefault(row["id"], row)
    return list(first.values())[:limit]


def recent_watches(database, limit=20) -> list[dict]:
    """Latest titles watched, one line per title."""
    return [dict(row) for row in database.execute(
        "SELECT * FROM library WHERE plays > 0 ORDER BY last_watched_at DESC LIMIT ?", (limit,)
    )]


def seasons(database, title_id: int) -> list[dict]:
    groups: dict[int, dict] = {}
    for row in database.execute(
        """
        SELECT e.*, r.rating FROM episodes e
        LEFT JOIN ratings r ON r.title_id = e.title_id AND r.season = e.season
        WHERE e.title_id = ? ORDER BY e.season = 0, e.season, e.number
        """,
        (title_id,),
    ):
        group = groups.setdefault(
            row["season"], {"number": row["season"], "rating": row["rating"], "episodes": []})
        group["episodes"].append(row)
    return list(groups.values())


def aired_seasons(database, title_id: int) -> list[dict]:
    """The seasons already out, and whether I saw at least a part of each."""
    return [dict(row) for row in database.execute(
        """
        WITH aired AS (
            SELECT season AS number, MIN(air_date) AS first FROM episodes
            WHERE title_id = :title AND season > 0 AND air_date <= date('now') GROUP BY season
        )
        SELECT number, EXISTS (
            SELECT 1 FROM watches w WHERE w.title_id = :title AND (
                w.season = aired.number
                OR w.season IS NULL AND aired.first <= date(w.watched_at))) AS seen
        FROM aired ORDER BY number
        """,
        {"title": title_id},
    )]


def set_seasons(database, title_id: int, chosen: set[int]) -> None:
    """Keep only these seasons as seen. Those that do not change keep their viewings."""
    seasons = aired_seasons(database, title_id)
    before = {season["number"] for season in seasons if season["seen"]}
    chosen = chosen & {season["number"] for season in seasons}
    if not chosen or chosen == before:  # seen nothing at all: the "Watched" button does that
        return
    # A viewing of the whole series becomes one viewing for each episode.
    database.execute(
        """INSERT INTO watches (title_id, season, number, watched_at)
           SELECT w.title_id, e.season, e.number, w.watched_at
           FROM watches w JOIN episodes e ON e.title_id = w.title_id
           WHERE w.title_id = ? AND w.season IS NULL AND e.season > 0
             AND e.air_date <= date(w.watched_at)""", (title_id,))
    database.execute("DELETE FROM watches WHERE title_id = ? AND season IS NULL", (title_id,))
    database.executemany("DELETE FROM watches WHERE title_id = ? AND season = ?",
                         [(title_id, season) for season in before - chosen])
    database.executemany(
        """INSERT INTO watches (title_id, season, number, watched_at)
           SELECT title_id, season, number, ? FROM episodes
           WHERE title_id = ? AND season = ? AND air_date <= date('now')""",
        [(now(), title_id, season) for season in chosen - before])


def mark_seen(database, title_id: int) -> None:
    """Add a viewing today. A series is seen as a whole, like a film."""
    database.execute(
        "INSERT INTO watches (title_id, watched_at) VALUES (?, ?)", (title_id, now()))
    database.execute("DELETE FROM watchlist WHERE title_id = ?", (title_id,))
    bring_back(database, title_id)


def bring_back(database, title_id: int) -> int:
    """Forget that I was not interested, and tell whether I was not."""
    return database.execute(
        """DELETE FROM dismissed WHERE (media_type, tmdb_id) =
           (SELECT media_type, tmdb_id FROM titles WHERE id = ?)""", (title_id,)).rowcount


def toggle_dismissed(database, title_id: int) -> None:
    """Not interested: the title also leaves the watchlist."""
    planned = database.execute(
        "DELETE FROM watchlist WHERE title_id = ?", (title_id,)).rowcount
    if not bring_back(database, title_id) or planned:
        database.execute(
            """INSERT INTO dismissed SELECT media_type, tmdb_id FROM titles
               WHERE id = ? AND tmdb_id IS NOT NULL""", (title_id,))


def toggle_seen(database, title_id: int) -> None:
    """Unmarking also removes the rating: a rated title is a seen title."""
    if get_title(database, title_id)["status"] == "seen":
        database.execute("DELETE FROM watches WHERE title_id = ?", (title_id,))
        database.execute("DELETE FROM ratings WHERE title_id = ?", (title_id,))
    else:
        mark_seen(database, title_id)


def rate(database, title_id: int, rating: int) -> None:
    """Rate a title, or remove the rating when it is the current one."""
    title = get_title(database, title_id)
    if title["rating"] == rating:
        database.execute("DELETE FROM ratings WHERE title_id = ? AND season = -1", (title_id,))
        return
    if not title["plays"]:
        mark_seen(database, title_id)
    database.execute(
        "INSERT OR REPLACE INTO ratings VALUES (?, -1, ?, ?)", (title_id, rating, now()))


def toggle_watchlist(database, title_id: int) -> None:
    removed = database.execute(
        "DELETE FROM watchlist WHERE title_id = ?", (title_id,)).rowcount
    if not removed:
        database.execute("INSERT INTO watchlist VALUES (?, ?)", (title_id, now()))
        bring_back(database, title_id)


def totals(database) -> dict[str, int]:
    rows = database.execute(
        "SELECT media_type, COUNT(*) FROM library WHERE status = 'seen' GROUP BY media_type")
    counts = {row[0]: row[1] for row in rows}
    return {"movies": counts.get("movie", 0), "shows": counts.get("show", 0)}
