"""Personal recommendations, learnt from my own ratings.

Each title is described by:
- neighbours: how I rated the titles that TMDB relates to it
- public: its public rating, pulled towards the average when votes are few
- whether it is a series, whether it is an anime, its year, its number of votes
- its genres, its language and its decade, one yes/no column for each

Titles marked "not interested" have no rating to learn from. They only lower
the place of similar titles among the recommendations, not their estimate.

A ridge regression on the titles I rated gives the weight of each column. When
describing a rated title, its own rating is left out, otherwise the model would
be learning from the answer.

The first version of the model, with the genres summed up in one number, is
kept. To use it again, add "rating_model": "simple" to data/settings.json.

Check on real data: python -m repaire.films.recommendations
"""

import random
from collections import Counter, defaultdict
from contextlib import closing
from math import log1p, sqrt, sumprod
from pathlib import Path
from statistics import median

from .. import config
from .. import database as db
from .filters import kind_of

NEIGHBOUR_SHRINKAGE = 1.5  # weight of "I don't know" against related ratings
GENRE_SHRINKAGE = 8
PUBLIC_VOTES = 500
RIDGE = 3.0
PROFILE_RIDGE = 30.0  # chosen by cross-validation
RARE_TRAIT = 3  # a genre, language or decade rated less often says too little
MINIMUM_RATINGS = 20
MINIMUM_VOTES = 150
DISMISSED_WEIGHT = 2.0  # points lost, at most, by a title like those I turn down
DAYS_IN_CINEMAS = 120  # films reach French homes after about four months

caches: dict[Path, dict] = {}  # one per data folder
CACHES_KEPT = 4  # each one takes about 13 MB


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
    """Gaussian elimination with pivoting, enough for a few dozen unknowns."""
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


class SimpleModel:
    """The first version: six numbers, the genres summed up in one."""

    def __init__(self, taste: Taste):
        self.taste, self.weights = taste, fit(taste)

    def predict(self, key, row) -> float:
        return predict(self.taste, self.weights, key, row)


def traits(row) -> set[tuple]:
    """What a title is, as opposed to how much of something it has."""
    found = {("genre", genre) for genre in genre_list(row)}
    found.add(("language", row["original_language"]))
    if row["year"]:
        found.add(("decade", row["year"] // 10))
    return found


class ProfileModel:
    """One weight for each genre, language and decade, next to the other numbers."""

    def __init__(self, taste: Taste):
        self.taste = taste
        years = [row["year"] for row in taste.rated.values() if row["year"]]
        self.usual_year = sum(years) / len(years) if years else 0.0  # for titles without a date
        counts = count_traits(taste.rated.values())
        self.known = sorted((trait for trait, count in counts.items() if count >= RARE_TRAIT),
                            key=str)
        lines = [self.numbers(key, row) + self.flags(row) for key, row in taste.rated.items()]
        columns = list(zip(*lines))
        self.means = [sum(column) / len(column) for column in columns]
        # Numbers are put on the same scale. The yes/no columns already share one.
        numbers = len(columns) - len(self.known)
        self.spreads = [
            sqrt(sum((value - mean) ** 2 for value in column) / len(column)) or 1.0
            if index < numbers else 1.0
            for index, (column, mean) in enumerate(zip(columns, self.means))]
        lines = [self.scale(line) for line in lines]
        target = [row["rating"] - taste.mean for row in taste.rated.values()]
        columns = list(zip(*lines))
        matrix = [[sumprod(one, other) + PROFILE_RIDGE * (one is other)
                   for other in columns] for one in columns]
        self.weights = solve(
            matrix, [sumprod(column, target) for column in columns])

    def numbers(self, key, row) -> list[float]:
        _, neighbours, _, public, show, anime = self.taste.describe(key, row)
        return [neighbours, public, show, anime, log1p(row["community_votes"] or 0),
                float(row["year"] or self.usual_year)]

    def flags(self, row) -> list[float]:
        owned = traits(row)
        return [float(trait in owned) for trait in self.known]

    def scale(self, line: list[float]) -> list[float]:
        return [(value - mean) / spread
                for value, mean, spread in zip(line, self.means, self.spreads)]

    def predict(self, key, row) -> float:
        line = self.scale(self.numbers(key, row) + self.flags(row))
        value = self.taste.mean + sumprod(self.weights, line)
        return min(max(value, 1.0), 10.0)


MODELS = {"profile": ProfileModel, "simple": SimpleModel}


def chosen_model() -> str:
    name = config.read_settings().get("rating_model")
    return name if name in MODELS else "profile"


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


def load_dismissed(database) -> list:
    """The titles I turned down, wherever their description is."""
    return database.execute(
        """SELECT genre_ids, original_language, year FROM library WHERE status = 'dismissed'
           UNION ALL
           SELECT genre_ids, original_language, year FROM candidates c
           JOIN dismissed USING (media_type, tmdb_id)
           WHERE NOT EXISTS (SELECT 1 FROM library l WHERE l.media_type = c.media_type
                             AND l.tmdb_id = c.tmdb_id)""").fetchall()


def count_traits(rows) -> Counter:
    return Counter(trait for row in rows for trait in traits(row))


def reluctance(row, refused: Counter, rated: Counter) -> float:
    """From 0 to 1, how often I turn down titles like this one instead of watching them."""
    shares = [refused[trait] / (refused[trait] + rated[trait] + GENRE_SHRINKAGE)
              for trait in traits(row)]
    return sum(shares) / len(shares)


def learn(database) -> dict:
    """Fit the model and rank unseen titles, only when the library has changed."""
    name = chosen_model()
    signature = (name, *database.execute(
        """SELECT (SELECT COUNT(*) || '-' || TOTAL(rating) || '-' || MAX(rated_at) FROM ratings),
                  (SELECT COUNT(*) || '-' || TOTAL(title_id) || '-' || MAX(id) FROM watches),
                  (SELECT COUNT(*) || '-' || TOTAL(title_id) FROM watchlist),
                  (SELECT COUNT(*) FROM related),
                  (SELECT COUNT(*) || '-' || TOTAL(tmdb_id) FROM dismissed)"""
    ).fetchone())
    folder = config.data_dir()
    cache = caches[folder] = caches.pop(folder, {})  # the last used goes last
    if cache.get("signature") == signature:
        return cache

    rated, links = load(database)
    model, found = None, []
    if len(rated) >= MINIMUM_RATINGS:
        taste = Taste(rated, links)
        model = MODELS[name](taste)
        refused, watched = count_traits(load_dismissed(database)), count_traits(rated.values())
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
                expected = model.predict(key, row)
                # Agreement between several liked titles breaks near ties.
                found.append(dict(row) | {
                    "status": "planned" if row["planned"] else "untracked",
                    "expected": expected, "score": expected + 0.15 * log1p(liked)
                    - DISMISSED_WEIGHT * reluctance(row, refused, watched)})
        found = mix_kinds(found, rated)
    cache.update(signature=signature, model=model, titles=found,
                 missing=max(0, MINIMUM_RATINGS - len(rated)))
    for oldest in list(caches)[:-CACHES_KEPT]:
        caches.pop(oldest, None)
    return cache


def recommend(database) -> list[dict]:
    """Unseen titles, best first."""
    return learn(database)["titles"]


def suggest(database) -> list[dict]:
    """For the home page: nothing planned, nor below my average just to vary the kinds."""
    learnt = learn(database)
    return [title for title in learnt["titles"]
            if not title["planned"] and title["expected"] >= learnt["model"].taste.mean]


def missing_ratings(database) -> int:
    """How many more titles to rate before the first recommendations."""
    return learn(database)["missing"]


def add_estimates(database, titles: list[dict]) -> list[dict]:
    """Add the rating I would give to every title I have not rated."""
    model = learn(database)["model"]
    if model:
        for title in titles:
            if not title.get("rating"):
                key = (title["media_type"], title["tmdb_id"])
                title["expected"] = model.predict(key, title)
    return titles


def evaluate(database, folds: int = 10) -> dict[str, float]:
    """Mean absolute error on ratings hidden from the model, against baselines."""
    rated, links = load(database)
    keys = list(rated)
    random.Random(0).shuffle(keys)
    errors: dict[str, list[float]] = {
        "model": [], "simple model": [], "my average": [], "my median": [], "public rating": []}
    pairs = []
    for fold in range(folds):
        hidden = set(keys[fold::folds])
        taste = Taste({key: row for key, row in rated.items() if key not in hidden}, links)
        model, simple = MODELS[chosen_model()](taste), SimpleModel(taste)
        middle = median(row["rating"] for row in taste.rated.values())
        for key in hidden:
            row, truth = rated[key], rated[key]["rating"]
            expected = model.predict(key, row)
            pairs.append((expected, truth))
            errors["model"].append(abs(expected - truth))
            errors["simple model"].append(abs(simple.predict(key, row) - truth))
            errors["my average"].append(abs(taste.mean - truth))
            errors["my median"].append(abs(middle - truth))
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
