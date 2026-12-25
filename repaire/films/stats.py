"""Figures for the statistics page.

Most of my history was entered in one go when I joined Trakt, so its dates say
little about when I really watched things: nothing here is counted by viewing date.
"""

import sqlite3
from collections import defaultdict

from .filters import GENRES, KINDS

MINIMUM_FILMS = 3  # before a director enters the ranking
MINIMUM_ROLES = 4  # the same for actors, who are more numerous
MINIMUM_RATINGS = 5  # before a quarter or a genre gets an average
MINIMUM_VOTES = 200  # before a public rating is worth comparing with mine
HIDDEN_VOTES = 1000  # up to this many votes, few people know the title
LANGUAGES = {
    "en": "English", "fr": "French", "ja": "Japanese", "ko": "Korean", "zh": "Chinese",
    "cn": "Cantonese", "es": "Spanish", "it": "Italian", "de": "German", "pt": "Portuguese",
    "ru": "Russian", "da": "Danish", "sv": "Swedish", "no": "Norwegian", "nl": "Dutch",
    "pl": "Polish", "tr": "Turkish", "hi": "Hindi", "ar": "Arabic", "th": "Thai", "fi": "Finnish",
    "is": "Icelandic", "he": "Hebrew", "te": "Telugu", "id": "Indonesian", "uk": "Ukrainian",
}
LENGTHS = ((90, "Under 1h30"), (120, "1h30 to 2h"), (150, "2h to 2h30"),
           (float("inf"), "Over 2h30"))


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


def minutes_by_title(database: sqlite3.Connection) -> dict[int, int]:
    """Films, episodes seen one by one, and whole series marked in one click."""
    return dict(database.execute(
        """
        SELECT title_id, SUM(minutes) FROM (
            SELECT w.title_id, t.runtime AS minutes
            FROM watches w JOIN titles t ON t.id = w.title_id
            WHERE t.media_type = 'movie'
            UNION ALL
            SELECT w.title_id, e.runtime FROM watches w JOIN episodes e
            ON e.title_id = w.title_id AND e.season = w.season AND e.number = w.number
            UNION ALL
            SELECT w.title_id, e.runtime FROM watches w JOIN titles t ON t.id = w.title_id
            JOIN episodes e ON e.title_id = w.title_id
            WHERE t.media_type = 'show' AND w.season IS NULL AND e.season > 0
              AND e.air_date <= date(w.watched_at)
        ) WHERE minutes IS NOT NULL GROUP BY title_id
        """
    ).fetchall())


def minutes_watched(database: sqlite3.Connection) -> int:
    return sum(minutes_by_title(database).values())


def episodes_watched(database: sqlite3.Connection) -> int:
    return database.execute(
        """
        SELECT (SELECT COUNT(*) FROM watches WHERE season IS NOT NULL)
             + (SELECT COUNT(*) FROM watches w JOIN titles t ON t.id = w.title_id
                JOIN episodes e ON e.title_id = w.title_id
                WHERE t.media_type = 'show' AND w.season IS NULL AND e.season > 0
                  AND e.air_date <= date(w.watched_at))
        """
    ).fetchone()[0]


def watchlist_minutes(database: sqlite3.Connection) -> int:
    """Time needed to see the whole watchlist: films, and the episodes already out."""
    return database.execute(
        """
        SELECT COALESCE(SUM(CASE media_type WHEN 'movie' THEN runtime ELSE (
            SELECT SUM(e.runtime) FROM episodes e WHERE e.title_id = library.id
            AND e.season > 0 AND e.air_date <= date('now')) END), 0)
        FROM library WHERE status = 'planned'
        """
    ).fetchone()[0]


def longest_series(seen: list[dict]) -> list[dict]:
    rows = sorted((row for row in seen if row["media_type"] == "show" and row["minutes"]),
                  key=lambda row: -row["minutes"])[:12]
    return [{"id": row["id"], "label": row["title"], "count": row["minutes"] // 60,
             "average": row["rating"], "share": row["minutes"] / rows[0]["minutes"]}
            for row in rows]


def gaps_by_genre(compared: list[dict]) -> list[dict]:
    """Where I am kinder or harsher than the public, on the same titles."""
    genres = defaultdict(list)
    for row in compared:
        for genre in genres_of(row):
            genres[genre].append(row["gap"])
    rows = [{"label": genre, "count": len(values), "gap": average(values)}
            for genre, values in genres.items() if len(values) >= MINIMUM_RATINGS]
    largest = max((abs(row["gap"]) for row in rows), default=0) or 1
    return sorted((row | {"share": abs(row["gap"]) / largest} for row in rows),
                  key=lambda row: -row["gap"])


def genres_of(row) -> list[str]:
    position = 1 if row["media_type"] == "movie" else 2
    return [genre[0] for genre in GENRES.values()
            if f",{genre[position]}," in (row["genre_ids"] or "")]


def quarter(day: str) -> str:
    return f"{day[:4]} Q{(int(day[5:7]) + 2) // 3}"


def statistics(database: sqlite3.Connection) -> dict:
    minutes = minutes_by_title(database)
    seen = [dict(row) | {"minutes": minutes.get(row["id"], 0)}
            for row in database.execute("SELECT * FROM library WHERE status = 'seen'")]
    planned = database.execute("SELECT COUNT(*) FROM library WHERE status = 'planned'").fetchone()
    rated = [row for row in seen if row["rating"]]
    histogram = [sum(row["rating"] == value for row in rated) for value in range(1, 11)]
    by_quarter = defaultdict(list)
    for row in database.execute("SELECT rating, rated_at FROM ratings WHERE season = -1"):
        by_quarter[quarter(row["rated_at"])].append(row["rating"])
    compared = [row | {"gap": row["rating"] - row["community_rating"]} for row in rated
                if row["community_rating"] and (row["community_votes"] or 0) >= MINIMUM_VOTES]
    films = [row for row in seen if row["media_type"] == "movie"]
    lengths = table(grouped(films, lambda row: [
        next(position for position, (limit, _) in enumerate(LENGTHS) if row["runtime"] < limit)
    ] if row["runtime"] else []), lambda row: row["label"])
    return {
        "hours": sum(minutes.values()) // 60,
        "film_hours": sum(row["minutes"] for row in films) // 60,
        "episodes": episodes_watched(database),
        "planned": planned[0],
        "planned_hours": watchlist_minutes(database) // 60,
        "films": len(films),
        "series": len(seen) - len(films),
        "rated": len(rated),
        "tens": histogram[-1],
        "agreement": average([abs(row["gap"]) <= 1 for row in compared]),
        "average": average([row["rating"] for row in rated]),
        "public": average([row["community_rating"] for row in rated if row["community_rating"]]),
        "genre_gaps": gaps_by_genre(compared),
        "histogram": [{"value": value, "count": count, "share": count / (max(histogram) or 1)}
                      for value, count in enumerate(histogram, 1)],
        "quarters": [{"label": label, "count": len(values), "average": average(values)}
                     for label, values in sorted(by_quarter.items())
                     if len(values) >= MINIMUM_RATINGS],
        "kinds": table(grouped(seen, lambda row: [KINDS[row["kind"]]]), lambda row: -row["count"]),
        "genres": table(grouped(seen, genres_of), lambda row: -row["count"], 12),
        "decades": table(grouped(seen, lambda row: [f"{row['year'] // 10 * 10}s"] if row["year"]
                                 else []), lambda row: row["label"]),
        "directors": favourites(films, "directors", MINIMUM_FILMS),
        "actors": favourites(seen, "actors", MINIMUM_ROLES),
        "languages": table(grouped(seen, lambda row: [
            LANGUAGES.get(row["original_language"], row["original_language"].upper())
        ] if row["original_language"] else []), lambda row: -row["count"], 8),
        "lengths": [row | {"label": LENGTHS[row["label"]][1]} for row in lengths],
        "longest": longest_series(seen),
        # Widest gap first, both ways
        "higher": sorted((row for row in compared if row["gap"] > 0),
                         key=lambda row: -row["gap"])[:20],
        "lower": sorted((row for row in compared if row["gap"] < 0),
                        key=lambda row: row["gap"])[:20],
        "hidden": sorted((row for row in rated if row["rating"] >= 8
                          and 0 < (row["community_votes"] or 0) <= HIDDEN_VOTES),
                         key=lambda row: (-row["rating"], row["community_votes"]))[:20],
    }
