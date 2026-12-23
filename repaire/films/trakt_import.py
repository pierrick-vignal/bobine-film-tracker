"""Import a Trakt data export (zip or extracted folder).

Safe to run several times: a viewing is recognised by its title, episode and
date (Trakt has renumbered its history once, so its ids cannot be trusted), and
a rating changed here after the export is kept.

Command line: python -m repaire.films.trakt_import <export.zip or folder>
"""

import json
import re
import sys
import zipfile
from contextlib import closing
from pathlib import Path

from .. import database as db
from .library import now, save_title


def read_export(source) -> dict[str, list]:
    """Map each kind of data to its entries.

    Trakt splits long lists into numbered files ("ratings-movies-1", "-2"...):
    they are put back together under the name without its number.
    """
    files: dict[str, list] = {}

    def add(name: str, content: bytes) -> None:
        entries = json.loads(content)
        if isinstance(entries, list):  # the profile and settings files are not lists
            files.setdefault(re.sub(r"-\d{1,3}$", "", name), []).extend(entries)

    if isinstance(source, (str, Path)) and Path(source).is_dir():
        for path in Path(source).glob("*.json"):
            add(path.stem, path.read_bytes())
    else:
        with zipfile.ZipFile(source) as archive:
            for name in archive.namelist():
                if name.endswith(".json"):
                    add(Path(name).stem, archive.read(name))
    return files


def import_export(database, files: dict[str, list]) -> dict[str, int]:
    if not files.keys() & {"watched-history", "watched-movies", "watched-shows",
                           "ratings-movies", "ratings-shows", "lists-watchlist"}:
        raise ValueError("No Trakt data in these files.")
    known: dict[tuple[str, int], int] = {}

    def title_id(entry: dict) -> int:
        media_type = "movie" if "movie" in entry else "show"
        item = entry[media_type]
        key = (media_type, item["ids"]["trakt"])
        if key not in known:
            row = database.execute(
                "SELECT id FROM titles WHERE media_type = ? AND (trakt_id = ? OR tmdb_id = ?)",
                (*key, item["ids"].get("tmdb")),
            ).fetchone()
            known[key] = row["id"] if row else save_title(database, {
                "media_type": media_type,
                "trakt_id": item["ids"]["trakt"],
                "tmdb_id": item["ids"].get("tmdb"),
                "title": item["title"] or "Untitled",
                "original_title": item["title"],
                "year": item.get("year"),
            })
        return known[key]

    def add_watch(title, season, number, watched_at, source_id) -> int:
        return database.execute(
            """INSERT OR IGNORE INTO watches (title_id, season, number, watched_at, source_id)
               SELECT :title, :season, :number, :watched_at, :source_id
               WHERE NOT EXISTS (SELECT 1 FROM watches WHERE title_id = :title
                   AND season IS :season AND number IS :number AND watched_at = :watched_at)""",
            {"title": title, "season": season, "number": number,
             "watched_at": watched_at, "source_id": source_id},
        ).rowcount

    counts = {"watches": 0, "ratings": 0, "watchlist": 0}

    for entry in files.get("watched-history", []):
        episode = entry.get("episode", {})
        counts["watches"] += add_watch(
            title_id(entry), episode.get("season"), episode.get("number"),
            entry["watched_at"], f"trakt:{entry['id']}",
        )

    # The summaries can hold viewings that are missing from the history files.
    for entry in files.get("watched-movies", []):
        title = title_id(entry)
        if not database.execute("SELECT 1 FROM watches WHERE title_id = ?", (title,)).fetchone():
            counts["watches"] += add_watch(
                title, None, None, entry["last_watched_at"], f"trakt-movie:{title}")
    for entry in files.get("watched-shows", []):
        title = title_id(entry)
        seen = {tuple(row) for row in database.execute(
            "SELECT season, number FROM watches WHERE title_id = ?", (title,))}
        for season in entry.get("seasons", []):
            for episode in season["episodes"]:
                place = (season["number"], episode["number"])
                if place not in seen:
                    counts["watches"] += add_watch(
                        title, *place, episode.get("last_watched_at") or entry["last_watched_at"],
                        f"trakt-episode:{title}:{place[0]}:{place[1]}")

    for name in ("ratings-movies", "ratings-shows", "ratings-seasons"):
        for entry in files.get(name, []):
            season = entry["season"]["number"] if name == "ratings-seasons" else -1
            counts["ratings"] += database.execute(
                """INSERT INTO ratings VALUES (?, ?, ?, ?)
                   ON CONFLICT DO UPDATE SET rating = excluded.rating, rated_at = excluded.rated_at
                   WHERE excluded.rated_at > ratings.rated_at""",
                (title_id(entry), season, entry["rating"], entry["rated_at"]),
            ).rowcount

    # Trakt limits the size of free lists, so mine were split: merge them all.
    for name, entries in files.items():
        if name == "lists-watchlist" or name.startswith("lists-list-"):
            for entry in entries:
                if "movie" in entry or "show" in entry:
                    counts["watchlist"] += database.execute(
                        "INSERT OR IGNORE INTO watchlist VALUES (?, ?)",
                        (title_id(entry), entry.get("listed_at") or now()),
                    ).rowcount

    for entry in files.get("hidden-recommendations", []):
        media_type = "movie" if "movie" in entry else "show"
        tmdb_id = entry.get(media_type, {}).get("ids", {}).get("tmdb")
        if tmdb_id:
            database.execute("INSERT OR IGNORE INTO dismissed VALUES (?, ?)", (media_type, tmdb_id))

    counts["titles"] = len(known)
    return counts


if __name__ == "__main__":
    db.initialise()
    with closing(db.connect()) as connection, connection:
        print(import_export(connection, read_export(sys.argv[1])))
