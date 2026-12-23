"""Figures for the statistics page.

Most of my history was entered in one go when I joined Trakt, so its dates say
little about when I really watched things: nothing here is counted by viewing date.
"""

import sqlite3
from collections import defaultdict

from .filters import GENRES, KINDS

MINIMUM_FILMS = 3  # before a director enters the ranking
MINIMUM_ROLES = 4  # the same for actors, who are more numerous
MINIMUM_RATINGS = 5  # before a quarter gets an average


def average(values: list[float]) -> float | None:
    return sum(values) / len(values) if values else None


def grouped(rows, keys) -> dict:
    """Count titles and average my ratings for each key a title belongs to."""
    counts, ratings = defaultdict(int), defaultdict(list)
    for row in rows:
        for key in keys(row):
            counts[key] += 1
            if row["rating"]:
                ratings[key].append(row["rating"])
    return {key: {"count": counts[key], "average": average(ratings[key])} for key in counts}


def table(groups: dict, order, limit: int | None = None) -> list[dict]:
    rows = [{"label": label} | values for label, values in groups.items()]
    rows = sorted(rows, key=order)[:limit]
    largest = max((row["count"] for row in rows), default=1)
    return [row | {"share": row["count"] / largest} for row in rows]


def favourites(rows: list[dict], column: str, minimum: int) -> list[dict]:
    """People whose titles I rate best.

    Averages are pulled towards my overall one, so that a few good titles do
    not beat a long and steady list.
    """
    overall = average([row["rating"] for row in rows if row["rating"]]) or 0
    people = grouped(rows, lambda row: [name for name in (row[column] or "").split(", ") if name])
    people = {name: values for name, values in people.items()
              if values["count"] >= minimum and values["average"]}

    def score(row: dict) -> float:
        return (row["average"] * row["count"] + overall * 5) / (row["count"] + 5)

    return table(people, lambda row: -score(row), 12)


def minutes_watched(database: sqlite3.Connection) -> int:
    """Films, episodes seen one by one, and whole series marked in one click."""
    return database.execute(
        """
        SELECT COALESCE(SUM(minutes), 0) FROM (
            SELECT t.runtime AS minutes FROM watches w JOIN titles t ON t.id = w.title_id
            WHERE t.media_type = 'movie'
            UNION ALL
            SELECT e.runtime FROM watches w JOIN episodes e
            ON e.title_id = w.title_id AND e.season = w.season AND e.number = w.number
            UNION ALL
            SELECT e.runtime FROM watches w JOIN titles t ON t.id = w.title_id
            JOIN episodes e ON e.title_id = w.title_id
            WHERE t.media_type = 'show' AND w.season IS NULL AND e.season > 0
              AND e.air_date <= date(w.watched_at)
        )
        """
    ).fetchone()[0]


def genres_of(row) -> list[str]:
    position = 1 if row["media_type"] == "movie" else 2
    return [genre[0] for genre in GENRES.values()
            if f",{genre[position]}," in (row["genre_ids"] or "")]


def quarter(day: str) -> str:
    return f"{day[:4]} Q{(int(day[5:7]) + 2) // 3}"


def statistics(database: sqlite3.Connection) -> dict:
    seen = [dict(row) for row in database.execute("SELECT * FROM library WHERE status = 'seen'")]
    rated = [row for row in seen if row["rating"]]
    histogram = [sum(row["rating"] == value for row in rated) for value in range(1, 11)]
    by_quarter = defaultdict(list)
    for row in database.execute("SELECT rating, rated_at FROM ratings WHERE season = -1"):
        by_quarter[quarter(row["rated_at"])].append(row["rating"])
    gaps = sorted(
        (row | {"gap": row["rating"] - row["community_rating"]} for row in rated
         if row["community_rating"] and (row["community_votes"] or 0) >= 200),
        key=lambda row: row["gap"])
    return {
        "hours": minutes_watched(database) // 60,
        "films": sum(row["media_type"] == "movie" for row in seen),
        "series": sum(row["media_type"] == "show" for row in seen),
        "average": average([row["rating"] for row in rated]),
        "public": average([row["community_rating"] for row in rated if row["community_rating"]]),
        "histogram": [{"value": value, "count": count, "share": count / (max(histogram) or 1)}
                      for value, count in enumerate(histogram, 1)],
        "quarters": [{"label": label, "count": len(values), "average": average(values)}
                     for label, values in sorted(by_quarter.items())
                     if len(values) >= MINIMUM_RATINGS],
        "kinds": table(grouped(seen, lambda row: [KINDS[row["kind"]]]), lambda row: -row["count"]),
        "genres": table(grouped(seen, genres_of), lambda row: -row["count"], 12),
        "decades": table(grouped(seen, lambda row: [f"{row['year'] // 10 * 10}s"] if row["year"]
                                 else []), lambda row: row["label"]),
        "directors": favourites([row for row in seen if row["media_type"] == "movie"],
                                "directors", MINIMUM_FILMS),
        "actors": favourites(seen, "actors", MINIMUM_ROLES),
        "higher": gaps[::-1][:8],
        "lower": gaps[:8],
    }
