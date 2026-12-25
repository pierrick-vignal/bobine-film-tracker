"""Streaming availability, remembered between visits."""

import sqlite3

from . import tmdb


def only_streaming(database: sqlite3.Connection, titles: list[dict]) -> list[dict]:
    """Keep the titles that can be streamed in at least one country.

    A yes is trusted for a month, a no for three days: titles do arrive.
    """
    titles = [title for title in titles if title["tmdb_id"]]
    known = {(row["media_type"], row["tmdb_id"]): row["streaming"] for row in database.execute(
        """SELECT * FROM availability WHERE checked_at >
           datetime('now', CASE WHEN streaming THEN '-30 days' ELSE '-3 days' END)""")}
    unknown = [title for title in titles
               if (title["media_type"], title["tmdb_id"]) not in known]
    for title, found in zip(unknown, tmdb.on_streaming(unknown)):
        key = (title["media_type"], title["tmdb_id"])
        known[key] = found
        database.execute(
            "INSERT OR REPLACE INTO availability VALUES (?, ?, ?, datetime('now'))", (*key, found))
    database.commit()  # keep the answers, and let others write while the next ones load
    return [title for title in titles if known[title["media_type"], title["tmdb_id"]]]
