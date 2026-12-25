"""Personal recommendations, learnt from my own ratings.

Each title is described by a few numbers:
- neighbours: how I rated the titles that TMDB relates to it
- genres: how I usually rate its genres
- public: its public rating, pulled towards the average when votes are few
- whether it is a series, whether it is an anime

A ridge regression on the titles I rated gives the weight of each number. When
describing a rated title, its own rating is left out, otherwise the model would
be learning from the answer.

Check on real data: python -m repaire.films.recommendations
"""

import random
from collections import defaultdict
from contextlib import closing
from math import log1p, sqrt

from .. import database as db
from .filters import kind_of

NEIGHBOUR_SHRINKAGE = 1.5  # weight of "I don't know" against related ratings
GENRE_SHRINKAGE = 8
PUBLIC_VOTES = 500
RIDGE = 3.0
MINIMUM_RATINGS = 20
MINIMUM_VOTES = 150
DAYS_IN_CINEMAS = 120  # films reach French homes after about four months

cache: dict = {"signature": None, "taste": None, "weights": [], "titles": []}


def genre_list(row) -> list[str]:
    return [genre for genre in (row["genre_ids"] or "").split(",") if genre]


class Taste:
    """Everything known about my ratings, ready to describe any title."""

    def __init__(self, rated: dict, links: dict):
        # rated: (media_type, tmdb_id) -> row with a rating. links: key -> {key: closeness}
        self.rated, self.links = rated, links
        self.mean = sum(row["rating"] for row in rated.values()) / len(rated)
        public = [row["community_rating"] for row in rated.values() if row["community_rating"]]
        self.public_mean = sum(public) / len(public) if public else 7.0
        self.genre_sums, self.genre_counts = defaultdict(float), defaultdict(int)
        for row in rated.values():
            for genre in genre_list(row):
                self.genre_sums[genre] += row["rating"] - self.mean
                self.genre_counts[genre] += 1

    def neighbours(self, key) -> list[tuple[float, tuple]]:
        """Contribution of each related title I rated, best first."""
        return sorted(
            (((self.rated[other]["rating"] - self.mean) * closeness, other)
             for other, closeness in self.links.get(key, {}).items()
             if other in self.rated and other != key), reverse=True)

    def describe(self, key, row) -> list[float]:
        own = self.rated[key]["rating"] - self.mean if key in self.rated else None
        related = self.neighbours(key)
        weight = sum(self.links[key][other] for _, other in related) if related else 0
        neighbours = sum(value for value, _ in related) / (weight + NEIGHBOUR_SHRINKAGE)
        genres = []
        for genre in genre_list(row):
            total, count = self.genre_sums[genre], self.genre_counts[genre]
            if own is not None:
                total, count = total - own, count - 1
            genres.append(total / (count + GENRE_SHRINKAGE))
        votes = row["community_votes"] or 0
        public = ((row["community_rating"] or self.public_mean) - self.public_mean) \
            * votes / (votes + PUBLIC_VOTES)
        return [1.0, neighbours, sum(genres) / len(genres) if genres else 0.0, public,
                float(row["media_type"] == "show"), float(row["is_anime"])]


def solve(matrix: list[list[float]], target: list[float]) -> list[float]:
    """Gaussian elimination with pivoting, enough for six unknowns."""
    size = len(target)
    rows = [line[:] + [value] for line, value in zip(matrix, target)]
    for column in range(size):
        pivot = max(range(column, size), key=lambda index: abs(rows[index][column]))
        rows[column], rows[pivot] = rows[pivot], rows[column]
        for index in range(size):
            if index != column:
                factor = rows[index][column] / rows[column][column]
                rows[index] = [a - factor * b for a, b in zip(rows[index], rows[column])]
    return [rows[index][size] / rows[index][index] for index in range(size)]


def fit(taste: Taste) -> list[float]:
    features = [taste.describe(key, row) for key, row in taste.rated.items()]
    target = [row["rating"] - taste.mean for row in taste.rated.values()]
    size = len(features[0])
    matrix = [[sum(line[i] * line[j] for line in features) + (RIDGE if i == j and i else 0)
               for j in range(size)] for i in range(size)]
    # A tiny diagonal keeps the system solvable when a column is constant.
    for index in range(size):
        matrix[index][index] += 1e-6
    return solve(matrix, [sum(line[i] * value for line, value in zip(features, target))
                          for i in range(size)])


def predict(taste: Taste, weights: list[float], key, row) -> float:
    value = taste.mean + sum(a * b for a, b in zip(weights, taste.describe(key, row)))
    return min(max(value, 1.0), 10.0)


def load(database) -> tuple[dict, dict]:
    rated = {(row["media_type"], row["tmdb_id"]): row for row in database.execute(
        "SELECT * FROM library WHERE rating IS NOT NULL AND tmdb_id IS NOT NULL")}
    links: dict = defaultdict(dict)
    for row in database.execute(
        """SELECT t.media_type AS source_type, t.tmdb_id AS source_id, r.media_type, r.tmdb_id,
                  r.position FROM related r JOIN titles t ON t.id = r.title_id"""
    ):
        source, other = (row["source_type"], row["source_id"]), (row["media_type"], row["tmdb_id"])
        closeness = 1 / (1 + row["position"] / 10)
        links[source][other] = links[other][source] = max(
            closeness, links[other].get(source, 0))
    return rated, links


def mix_kinds(found: list[dict], rated: dict) -> list[dict]:
    """Alternate films, series, anime and so on, the kinds I watch most coming more often.

    Sorting on the score alone would only show the kind I rate most generously.
    """
    counts, ranks = defaultdict(int), defaultdict(int)
    for row in rated.values():
        counts[kind_of(row)] += 1
    for title in sorted(found, key=lambda item: item["score"], reverse=True):
        kind = kind_of(title)
        title["place"] = (ranks[kind] + 0.5) / sqrt(counts[kind] + 1)
        ranks[kind] += 1
    return sorted(found, key=lambda item: item["place"])


def learn(database) -> dict:
    """Fit the model and rank unseen titles, only when the library has changed."""
    signature = tuple(database.execute(
        """SELECT (SELECT COUNT(*) || '-' || TOTAL(rating) || '-' || MAX(rated_at) FROM ratings),
                  (SELECT COUNT(*) || '-' || TOTAL(title_id) || '-' || MAX(id) FROM watches),
                  (SELECT COUNT(*) || '-' || TOTAL(title_id) FROM watchlist),
                  (SELECT COUNT(*) FROM related), (SELECT COUNT(*) FROM dismissed)"""
    ).fetchone())
    if cache["signature"] == signature:
        return cache

    rated, links = load(database)
    taste, weights, found = None, [], []
    if len(rated) >= MINIMUM_RATINGS:
        taste = Taste(rated, links)
        weights = fit(taste)
        for row in database.execute(
            """
            SELECT c.*, EXISTS (SELECT 1 FROM library l WHERE l.media_type = c.media_type
                                AND l.tmdb_id = c.tmdb_id AND l.status = 'planned') AS planned
            FROM candidates c
            WHERE c.community_votes >= ? AND c.poster_path IS NOT NULL
              AND c.release_date <= date('now',
                  CASE c.media_type WHEN 'movie' THEN ? ELSE '0 days' END)
              AND NOT EXISTS (SELECT 1 FROM dismissed d
                              WHERE d.media_type = c.media_type AND d.tmdb_id = c.tmdb_id)
              AND NOT EXISTS (SELECT 1 FROM library l WHERE l.media_type = c.media_type
                              AND l.tmdb_id = c.tmdb_id AND l.status = 'seen')
            """,
            (MINIMUM_VOTES, f"-{DAYS_IN_CINEMAS} days"),
        ):
            key = (row["media_type"], row["tmdb_id"])
            liked = sum(value > 0 for value, _ in taste.neighbours(key))
            if liked:
                expected = predict(taste, weights, key, row)
                # Agreement between several liked titles breaks near ties.
                found.append(dict(row) | {
                    "status": "planned" if row["planned"] else "untracked",
                    "expected": expected, "score": expected + 0.15 * log1p(liked)})
        found = mix_kinds(found, rated)
    cache.update(signature=signature, taste=taste, weights=weights, titles=found)
    return cache


def recommend(database) -> list[dict]:
    """Unseen titles, best first."""
    return learn(database)["titles"]


def add_estimates(database, titles: list[dict]) -> list[dict]:
    """Add the rating I would give to every title I have not rated."""
    model = learn(database)
    if model["taste"]:
        for title in titles:
            if not title.get("rating"):
                key = (title["media_type"], title["tmdb_id"])
                title["expected"] = predict(model["taste"], model["weights"], key, title)
    return titles


def evaluate(database, folds: int = 10) -> dict[str, float]:
    """Mean absolute error on ratings hidden from the model, against baselines."""
    rated, links = load(database)
    keys = list(rated)
    random.Random(0).shuffle(keys)
    errors: dict[str, list[float]] = {"model": [], "my average": [], "public rating": []}
    pairs = []
    for fold in range(folds):
        hidden = set(keys[fold::folds])
        taste = Taste({key: row for key, row in rated.items() if key not in hidden}, links)
        weights = fit(taste)
        for key in hidden:
            row, truth = rated[key], rated[key]["rating"]
            expected = predict(taste, weights, key, row)
            pairs.append((expected, truth))
            errors["model"].append(abs(expected - truth))
            errors["my average"].append(abs(taste.mean - truth))
            errors["public rating"].append(abs((row["community_rating"] or taste.mean) - truth))
    results = {name: sum(values) / len(values) for name, values in errors.items()}
    count = len(pairs)
    mean_x, mean_y = (sum(pair[i] for pair in pairs) / count for i in (0, 1))
    covariance = sum((x - mean_x) * (y - mean_y) for x, y in pairs)
    spread = sqrt(sum((x - mean_x) ** 2 for x, _ in pairs)
                  * sum((y - mean_y) ** 2 for _, y in pairs))
    best = sorted(pairs, reverse=True)[:count // 5]
    return results | {
        "correlation": covariance / spread,
        "average rating, top 20 % predicted": sum(y for _, y in best) / len(best),
        "average rating, all": mean_y,
        "titles": count,
    }


if __name__ == "__main__":
    db.initialise()
    with closing(db.connect()) as connection:
        if len(load(connection)[0]) < MINIMUM_RATINGS:
            raise SystemExit(f"Rate at least {MINIMUM_RATINGS} titles first.")
        for name, value in evaluate(connection).items():
            print(f"{name}: {value:.2f}")
