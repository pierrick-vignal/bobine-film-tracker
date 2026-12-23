"""Search criteria shared by the personal library and the TMDB catalogue."""

from dataclasses import dataclass, field
from datetime import date
from urllib.parse import urlencode

from starlette.datastructures import QueryParams

KINDS = {
    "film": "Films", "series": "Series", "anime": "Anime", "cartoon": "Cartoons",
    "documentary": "Documentaries",
}
KIND_NAMES = {
    "film": "Film", "series": "Series", "anime": "Anime", "cartoon": "Cartoon",
    "documentary": "Documentary",
}
ANIMATION, DOCUMENTARY = 16, 99
ANIME_LANGUAGES = ("ja", "zh", "cn", "ko")  # Japanese, Chinese and Korean animation

# key: (label, TMDB id for films, TMDB id for series)
GENRES = {
    "action": ("Action", 28, 10759),
    "adventure": ("Adventure", 12, 10759),
    "comedy": ("Comedy", 35, 35),
    "crime": ("Crime", 80, 80),
    "drama": ("Drama", 18, 18),
    "family": ("Family", 10751, 10751),
    "fantasy": ("Fantasy", 14, 10765),
    "history": ("History", 36, None),
    "horror": ("Horror", 27, None),
    "music": ("Music", 10402, None),
    "mystery": ("Mystery", 9648, 9648),
    "romance": ("Romance", 10749, None),
    "science-fiction": ("Science fiction", 878, 10765),
    "thriller": ("Thriller", 53, None),
    "war": ("War", 10752, 10768),
    "western": ("Western", 37, 37),
}
LIBRARY_SORTS = {
    "watched": ("Last watched", "last_watched_at"),
    "mine": ("My rating", "rating"),
    "public": ("Public rating", "community_rating"),
    "year": ("Year", "year"),
}
# key: (label, our column, TMDB sort). TMDB publishes no view count: the number
# of votes is the closest thing to it. "estimate" ranks our own recommendations.
CATALOGUE_SORTS = {
    "trending": ("Trending", "popularity", "popularity"),
    "estimate": ("Estimated for me", "expected", ""),
    "votes": ("Most watched", "community_votes", "vote_count"),
    "public": ("Public rating", "community_rating", "vote_average"),
    "year": ("Year", "release_date", ""),
}

# name: (lowest, highest). A bound left at its limit does not filter.
RANGES = {"rating": (1, 10), "estimate": (1, 10), "public": (0, 10)}


def kind_of(item) -> str:
    genres = item["genre_ids"] or ""
    if item["is_anime"]:
        return "anime"
    if f",{DOCUMENTARY}," in genres:
        return "documentary"
    if f",{ANIMATION}," in genres:
        return "cartoon"
    return "film" if item["media_type"] == "movie" else "series"


@dataclass
class Filters:
    text: str = ""
    kinds: list[str] = field(default_factory=list)
    genres: list[str] = field(default_factory=list)
    ranges: dict[str, tuple[float, float]] = field(default_factory=dict)
    year_from: int | None = None
    year_to: int | None = None
    streaming: bool = False
    hide_seen: bool = False
    hide_planned: bool = False
    sort: str = ""
    ascending: bool = False
    page: int = 1
    parameters: list[tuple[str, str]] = field(default_factory=list)

    @classmethod
    def from_query(cls, query: QueryParams) -> "Filters":
        """Read the address of the page. Anything invalid is ignored."""

        def number(name: str, kind=int):
            try:
                value = kind(query.get(name, ""))
            except ValueError:
                return None
            return value if abs(value) <= 100_000 else None  # also leaves out nan

        ranges = {}
        for name, (lowest, highest) in RANGES.items():
            low, high = number(f"{name}_min", float), number(f"{name}_max", float)
            low = lowest if low is None else min(max(low, lowest), highest)
            high = highest if high is None else min(max(high, lowest), highest)
            ranges[name] = (min(low, high), max(low, high))
        return cls(
            text=query.get("title", "").strip(),
            kinds=[kind for kind in query.getlist("type") if kind in KINDS],
            genres=[genre for genre in query.getlist("genre") if genre in GENRES],
            ranges=ranges,
            year_from=number("year_from"), year_to=number("year_to"),
            streaming="streaming" in query,
            hide_seen="hide_seen" in query,
            hide_planned="hide_planned" in query,
            sort=query.get("sort", ""),
            ascending=query.get("order") == "asc",
            page=max(number("page") or 1, 1),
            parameters=[(name, value) for name, value in query.multi_items()
                        if name != "page" and value],
        )

    def limits(self, name: str) -> tuple[float | None, float | None]:
        """Bounds that really filter; None where the slider is at its limit."""
        low, high = self.ranges[name]
        lowest, highest = RANGES[name]
        return (low if low > lowest else None, high if high < highest else None)

    def page_link(self, page: int) -> str:
        return "?" + urlencode([*self.parameters, ("page", page)])

    def library_clauses(self) -> tuple[list[str], list]:
        clauses, values = [], []

        def add(clause: str, *arguments) -> None:
            clauses.append(clause)
            values.extend(arguments)

        if self.kinds:
            add(f"kind IN ({', '.join('?' * len(self.kinds))})", *self.kinds)
        for genre in self.genres:
            _, movie_id, show_id = GENRES[genre]
            add("genre_ids LIKE CASE media_type WHEN 'movie' THEN ? ELSE ? END",
                f"%,{movie_id},%", f"%,{show_id},%")
        for name, column in (("rating", "rating"), ("public", "community_rating")):
            low, high = self.limits(name)
            if low is not None:
                add(f"{column} >= ?", low)
            if high is not None:
                add(f"{column} <= ?", high)
        if self.year_from:
            add("year >= ?", self.year_from)
        if self.year_to:
            add("year <= ?", self.year_to)
        return clauses, values

    def library_order(self, default: str) -> str:
        column = LIBRARY_SORTS[self.sort][1] if self.sort in LIBRARY_SORTS else default
        direction = "ASC" if self.ascending else "DESC"
        return f"{column} IS NULL, {column} {direction}, community_rating DESC, id"

    def accepts(self, item: dict) -> bool:
        """Same criteria applied in memory, for what TMDB cannot filter itself."""
        if self.kinds and kind_of(item) not in self.kinds:
            return False
        position = 1 if item["media_type"] == "movie" else 2
        if any(f",{GENRES[genre][position]}," not in (item["genre_ids"] or "")
               for genre in self.genres):
            return False
        low, high = self.limits("public")
        rating, year = item["community_rating"] or 0, item["year"] or 0
        return not (
            (low is not None and rating < low) or (high is not None and rating > high)
            or (self.year_from and year < self.year_from)
            or (self.year_to and year > self.year_to)
        )

    def accepts_for_me(self, item: dict) -> bool:
        """Criteria about me: my estimate, what I have seen or already planned."""
        low, high = self.limits("estimate")
        expected = item.get("expected")
        if (low is not None or high is not None) and expected is None:
            return False
        return not (
            (low is not None and expected < low) or (high is not None and expected > high)
            or (self.hide_seen and item["status"] == "seen")
            or (self.hide_planned and item["planned"])
        )

    def discover_queries(self) -> list[tuple[str, dict]]:
        """One TMDB "discover" request per kind of title asked for."""
        # kind: (media types, TMDB genre, languages). What TMDB cannot exclude
        # here, such as anime among cartoons, is removed by accepts().
        requests = {
            "film": (["movie"], None, None),
            "series": (["show"], None, None),
            "anime": (["movie", "show"], ANIMATION, "|".join(ANIME_LANGUAGES)),
            "cartoon": (["movie", "show"], ANIMATION, None),
            "documentary": (["movie", "show"], DOCUMENTARY, None),
        }
        queries = []
        for media_type, kind_genre, languages in (
            (media_type, genre, languages)
            for kind in self.kinds or ["film", "series"]
            for media_types, genre, languages in [requests[kind]] for media_type in media_types
        ):
            position = 1 if media_type == "movie" else 2
            genre_ids = [GENRES[genre][position] for genre in self.genres]
            if None in genre_ids:
                continue
            if kind_genre:
                genre_ids.append(kind_genre)
            day = "primary_release_date" if media_type == "movie" else "first_air_date"
            sort = CATALOGUE_SORTS.get(self.sort, CATALOGUE_SORTS["trending"])[2] or day
            low, high = self.limits("public")
            last_day = f"{self.year_to}-12-31" if self.year_to else date.today().isoformat()
            query = {
                "sort_by": f"{sort}.{'asc' if self.ascending else 'desc'}",
                "include_adult": "false",
                "with_genres": ",".join(map(str, dict.fromkeys(genre_ids))),
                "with_original_language": languages,
                "vote_average.gte": low, "vote_average.lte": high,
                # Without a minimum, rankings are led by titles with three votes.
                "vote_count.gte": 200 if self.sort == "public" or low else 10,
                f"{day}.gte": f"{self.year_from}-01-01" if self.year_from else None,
                f"{day}.lte": min(last_day, date.today().isoformat()),
            }
            queries.append((media_type, {name: value for name, value in query.items()
                                         if value not in (None, "")}))
        return queries
