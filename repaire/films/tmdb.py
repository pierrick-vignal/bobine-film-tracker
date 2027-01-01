"""Small client for The Movie Database: search, trends and full details."""

import json
import threading
import time
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from contextlib import suppress
from dataclasses import replace
from datetime import date, timedelta
from itertools import chain, zip_longest

import httpx

from ..config import TLS, root_dir, tmdb_key
from .filters import ANIMATION, ANIME_LANGUAGES, CATALOGUE_SORTS, Filters, kind_of

BASE_URL = "https://api.themoviedb.org/3"
NOT_FICTION = {10763, 10764, 10766, 10767}  # news, reality, soap operas, talk shows
SEASONS_PER_REQUEST = 15  # TMDB accepts 20 appended sub-requests at most
PAGES_AT_ONCE = 5  # TMDB pages hold 20 titles
TRENDS_PAGES = 40  # for films and for series: enough to fill a page of anime
TRENDS_SHOWN = 100  # titles per page
CACHE_SECONDS = 3 * 3600
MINIMUM_VOTES = 20  # leaves out titles hardly anyone has seen
RELEASE_DAYS = 14  # how long a title counts as a latest release
RELEASE_VOTES = 50
RELEASES_PER_KIND = 10
IN_CINEMAS, AT_HOME = (2, 3), (4, 5)  # TMDB release types: limited, wide; digital, disc
CINEMA_DAYS = 150  # French homes wait four months. Later, it is only a disc or a new channel
COUNTRY = "FR"  # whose release dates count for films

STREAMING = ("flatrate", "free", "ads")  # subscription, free, free with ads

# One client keeps its connections open, much faster than one per request.
client = httpx.Client(base_url=BASE_URL, timeout=20, verify=TLS)
cache: dict[str, tuple[float, list[dict]]] = {}
refreshing: set[str] = set()


class TmdbError(Exception):
    """Message shown as is to the person using the app."""

    def __init__(self, message: str, status: int | None = None):
        super().__init__(message)
        self.status = status


def request(path: str, key: str | None = None, **parameters) -> dict:
    key = key or tmdb_key()
    if not key:
        raise TmdbError("No TMDB key is saved yet.")
    headers = {}
    if key.startswith("eyJ"):  # long "read access token"
        headers["Authorization"] = f"Bearer {key}"
    else:  # short API key
        parameters["api_key"] = key
    parameters.setdefault("language", "en-US")
    try:
        response = client.get(path, params=parameters, headers=headers)
    except httpx.HTTPError:
        raise TmdbError("TMDB is not answering. Check your internet connection.") from None
    if response.status_code == 401:
        raise TmdbError("TMDB refuses this key. Copy it again in full.", 401)
    if response.status_code == 404:
        raise TmdbError("This title is no longer on TMDB.", 404)
    if response.status_code != 200:
        raise TmdbError(f"TMDB returned an error ({response.status_code}).", response.status_code)
    return response.json()


def request_all(calls: list[tuple[str, dict]]) -> list[dict]:
    with ThreadPoolExecutor(20) as pool:
        return list(pool.map(lambda call: request(call[0], **call[1]), calls))


def summary(item: dict, media_type: str) -> dict:
    """Common fields, whether the item comes from a search or a details page."""
    released = item.get("release_date") or item.get("first_air_date") or None
    genres = item.get("genre_ids") or [genre["id"] for genre in item.get("genres", [])]
    asian = (item.get("original_language") in ANIME_LANGUAGES
             or "JP" in item.get("origin_country", []))
    return {
        "media_type": media_type,
        "tmdb_id": item["id"],
        "title": item.get("title") or item.get("name") or "Untitled",
        "original_title": item.get("original_title") or item.get("original_name"),
        "year": int(released[:4]) if released else None,
        "overview": item.get("overview"),
        "poster_path": item.get("poster_path"),
        "backdrop_path": item.get("backdrop_path"),
        "community_rating": item.get("vote_average") or None,
        "community_votes": item.get("vote_count"),
        "release_date": released,
        "genre_ids": f",{','.join(map(str, genres))},",
        "original_language": item.get("original_language"),
        "is_anime": int(ANIMATION in genres and asian),
    }


def summaries(payload: dict, media_type: str | None = None) -> list[dict]:
    kinds = {"movie": "movie", "tv": "show"}
    titles = []
    for item in payload.get("results", []):
        kind = media_type or kinds.get(item.get("media_type"))
        if kind and not NOT_FICTION & set(item.get("genre_ids", [])):  # searches return people
            titles.append(summary(item, kind) | {"popularity": item.get("popularity") or 0})
    return titles


def unique(titles) -> list[dict]:
    return list({(title["media_type"], title["tmdb_id"]): title for title in titles}.values())


def search(filters: Filters) -> list[dict]:
    """Text search. TMDB cannot combine it with criteria, so filter afterwards."""
    query = {"query": filters.text, "include_adult": "false"}
    first = request("/search/multi", **query)
    last = min(first.get("total_pages", 1), PAGES_AT_ONCE)
    others = request_all([("/search/multi", query | {"page": page})
                          for page in range(2, last + 1)])
    found = chain.from_iterable(summaries(payload) for payload in [first, *others])
    return [item for item in unique(found) if filters.accepts(item)]


def discover(filters: Filters) -> tuple[list[dict], bool]:
    """Browse the whole catalogue. Also tell whether there is a next page."""
    first = (filters.page - 1) * PAGES_AT_ONCE + 1
    pages = range(first, first + PAGES_AT_ONCE)
    calls = [(media_type, query | {"page": page})
             for media_type, query in filters.discover_queries() for page in pages if page <= 500]
    payloads = request_all([
        ("/discover/movie" if media_type == "movie" else "/discover/tv", query)
        for media_type, query in calls])
    found = [item for (media_type, _), payload in zip(calls, payloads)
             for item in summaries(payload, media_type)]
    more = any(payload.get("total_pages", 1) > pages[-1] for payload in payloads)
    # The film and series queries also return anime: drop repeats and strays.
    column = CATALOGUE_SORTS.get(filters.sort, CATALOGUE_SORTS["votes"])[1]
    empty = "" if column == "release_date" else 0
    ranked = sorted((item for item in unique(found) if filters.accepts(item)),
                    key=lambda item: item[column] or empty, reverse=not filters.ascending)
    return ranked, more


def cached(name: str, load: Callable[[], list[dict]]) -> list[dict]:
    """Keep a list for a few hours. An old one is served while a new one loads.

    A copy on disk spares a hundred requests to TMDB each time the app starts.
    """
    path = root_dir() / f"{name}.json"

    def refresh() -> None:
        try:
            cache[name] = (time.time(), load())
            temporary = path.with_suffix(".tmp")
            with suppress(OSError):  # the list is still in memory
                temporary.write_text(json.dumps(cache[name]), "utf-8")
                temporary.replace(path)
        finally:
            refreshing.discard(name)

    if name not in cache:
        try:
            saved_at, titles = json.loads(path.read_text("utf-8"))
            cache[name] = (saved_at, titles)
        except (OSError, ValueError):
            refresh()
    if time.time() - cache[name][0] > CACHE_SECONDS and name not in refreshing:
        refreshing.add(name)
        threading.Thread(target=refresh, daemon=True).start()
    return [dict(title) for title in cache[name][1]]


def on_streaming(titles: list[dict]) -> list[bool]:
    """Tell which titles can be streamed in at least one country."""

    def streams(title: dict) -> bool:
        kind = "movie" if title["media_type"] == "movie" else "tv"
        try:
            offer = request(f"/{kind}/{title['tmdb_id']}/watch/providers")
        except TmdbError as error:
            if error.status != 404:
                raise
            return False  # gone from TMDB: the other titles still count
        return any(country.get(way) for country in offer.get("results", {}).values()
                   for way in STREAMING)

    with ThreadPoolExecutor(20) as pool:
        return list(pool.map(streams, titles))


def load_trending() -> list[dict]:
    """Most viewed titles of the week, without those only shown in cinemas."""
    payloads = request_all([("/trending/all/week", {"page": page}) for page in range(1, 7)])
    titles = [title for title in unique(chain.from_iterable(map(summaries, payloads)))
              if (title["community_votes"] or 0) >= MINIMUM_VOTES]
    return [title for title, found in zip(titles, on_streaming(titles)) if found]


def trending() -> list[dict]:
    return cached("trending", load_trending)


def load_trends() -> list[dict]:
    """The long list of the week for Explore, films and series in turn."""
    lists = []
    for path, media_type in (("/trending/movie/week", "movie"), ("/trending/tv/week", "show")):
        payloads = request_all([(path, {"page": page}) for page in range(1, TRENDS_PAGES + 1)])
        lists.append(unique(title for payload in payloads
                            for title in summaries(payload, media_type)
                            if (title["community_votes"] or 0) >= MINIMUM_VOTES))
    return [title for title in chain.from_iterable(zip_longest(*lists)) if title]


def trends(filters: Filters) -> tuple[list[dict], bool]:
    """Titles of the week, then the most watched ones once the week has no more to show."""
    today = date.today().isoformat()
    week = [title for title in cached("trends", load_trends)
            if filters.accepts(title) and (title["release_date"] or today) <= today]
    if filters.ascending:
        week.reverse()
    start, end = (filters.page - 1) * TRENDS_SHOWN, filters.page * TRENDS_SHOWN
    if filters.ascending or end <= len(week):
        return week[start:end], end < len(week) or not filters.ascending
    full_pages = len(week) // TRENDS_SHOWN
    others, more = discover(replace(filters, sort="votes", page=filters.page - full_pages))
    shown = {(title["media_type"], title["tmdb_id"]) for title in week}
    return week[start:] + [title for title in others
                           if (title["media_type"], title["tmdb_id"]) not in shown], more


def latest_release(title: dict) -> dict:
    """The day a film could first be watched at home, or the last season that has started."""
    film = title["media_type"] == "movie"
    try:
        answer = request(f"/movie/{title['tmdb_id']}/release_dates" if film
                         else f"/tv/{title['tmdb_id']}")
    except TmdbError as error:
        if error.status != 404:
            raise
        return {"released": ""}  # gone from TMDB: the other titles still count
    if film:
        days = sorted((release["release_date"][:10], release["type"])
                      for country in answer["results"] if country["iso_3166_1"] == COUNTRY
                      for release in country["release_dates"])
        # The first ones: a film gets a new digital date when it reaches a subscription.
        home = next((day for day, kind in days if kind in AT_HOME), "")
        cinema = next((day for day, kind in days if kind in IN_CINEMAS), home)
        oldest = (date.today() - timedelta(CINEMA_DAYS)).isoformat()
        return {"released": home if cinema >= oldest else ""}
    today = date.today().isoformat()
    return max(({"released": season["air_date"], "season": season["season_number"]}
                for season in answer.get("seasons", [])
                if season["season_number"] and "" < (season.get("air_date") or "") <= today),
               key=lambda season: season["released"], default={"released": ""})


def load_releases() -> list[dict]:
    """Films that can now be watched at home and series with a new season.

    The most popular ones of each kind, one kind after the other.
    """
    today = date.today()
    since, until = (today - timedelta(RELEASE_DAYS)).isoformat(), today.isoformat()
    common = {"sort_by": "popularity.desc", "include_adult": "false",
              "vote_count.gte": RELEASE_VOTES}
    shows = common | {"air_date.gte": since, "air_date.lte": until}
    searches = [
        ("movie", common | {
            "region": COUNTRY, "with_release_type": "|".join(map(str, AT_HOME)),
            "release_date.gte": since, "release_date.lte": until,
            # Old films come out again all the time.
            "primary_release_date.gte": (today - timedelta(365)).isoformat()}),
        ("show", shows | {"without_genres": "|".join(map(str, (ANIMATION, *NOT_FICTION)))}),
        ("show", shows | {"with_genres": ANIMATION}),
    ]
    calls = [(media_type, query | {"page": page}) for media_type, query in searches
             for page in range(1, 4)]
    payloads = request_all([("/discover/movie" if media_type == "movie" else "/discover/tv", query)
                            for media_type, query in calls])
    titles = unique(title for (media_type, _), payload in zip(calls, payloads)
                    for title in summaries(payload, media_type))
    with ThreadPoolExecutor(20) as pool:
        found = [title | release for title, release in zip(titles, pool.map(latest_release, titles))
                 if release["released"] >= since]
    kinds: dict[str, list[dict]] = {"film": [], "series": [], "anime": []}
    for title in sorted(found, key=lambda title: title["popularity"], reverse=True):
        if kind_of(title) in kinds:
            kinds[kind_of(title)].append(title)
    rows = zip_longest(*(best[:RELEASES_PER_KIND] for best in kinds.values()))
    return [title for title in chain.from_iterable(rows) if title]


def releases() -> list[dict]:
    return cached("releases", load_releases)


def new_releases(titles: list[dict]) -> list[dict]:
    """The recent titles among the trending ones, for the large pictures."""
    first_year = date.today().year - 1
    return [title for title in titles if title["backdrop_path"] and title["year"]
            and title["year"] >= first_year and title["community_votes"] >= 50]


def warm_up() -> None:
    """Load the home page lists ahead of the first visit."""

    def load() -> None:
        with suppress(TmdbError):  # the home page will try again and show the problem
            trending()
            releases()

    if tmdb_key():
        threading.Thread(target=load, daemon=True).start()


def details(media_type: str, tmdb_id: int) -> tuple[dict, list[dict], list[dict]]:
    """Return the title's fields, a series' episodes, and the related titles."""
    path = f"/{'movie' if media_type == 'movie' else 'tv'}/{tmdb_id}"
    item = request(path, append_to_response="recommendations,credits")
    fields = summary(item, media_type)
    fields["genres"] = ", ".join(genre["name"] for genre in item.get("genres", []))
    credits = item.get("credits", {})
    makers = item.get("created_by") or [
        person for person in credits.get("crew", []) if person.get("job") == "Director"]
    fields["directors"] = ", ".join(person["name"] for person in makers[:3])
    fields["actors"] = ", ".join(person["name"] for person in credits.get("cast", [])[:5])
    related = summaries(item.get("recommendations", {}), media_type)
    if media_type == "movie":
        fields["runtime"] = item.get("runtime") or None
        return fields, [], related

    runtimes = item.get("episode_run_time") or []
    fields["runtime"] = runtimes[0] if runtimes else None
    numbers = [season["season_number"] for season in item.get("seasons", [])]
    episodes = []
    for start in range(0, len(numbers), SEASONS_PER_REQUEST):
        names = [f"season/{number}" for number in numbers[start:start + SEASONS_PER_REQUEST]]
        payload = request(path, append_to_response=",".join(names))
        for name in names:
            for episode in payload.get(name, {}).get("episodes", []):
                episodes.append({
                    "season": episode["season_number"],
                    "number": episode["episode_number"],
                    "name": episode.get("name"),
                    "air_date": episode.get("air_date") or None,
                    "runtime": episode.get("runtime"),
                })
    return fields, episodes, related
