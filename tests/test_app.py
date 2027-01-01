import io
import json
import zipfile
from contextlib import closing
from datetime import date, timedelta

import pytest
from fastapi.testclient import TestClient
from starlette.datastructures import QueryParams

from repaire import config, database
from repaire.films import enrichment, library, recommendations, stats, tmdb, trakt_import
from repaire.films.filters import Filters
from repaire.main import app

SHOW = {"title": "Dark", "year": 2017,
        "ids": {"trakt": 10, "tmdb": 70523}}
FILM = {"title": "Gold", "year": 2016, "ids": {"trakt": 20, "tmdb": 334524}}


def watched(identifier, season, number):
    return {"id": identifier, "watched_at": "2026-01-02T20:00:00.000Z", "type": "episode",
            "episode": {"season": season, "number": number}, "show": SHOW}


EXPORT = {
    "watched-history": [
        watched(1, 1, 1),
        {"id": 2, "watched_at": "2026-01-01T20:00:00.000Z", "type": "movie", "movie": FILM},
    ],
    "watched-shows": [{"last_watched_at": "2026-01-02T20:00:00.000Z", "show": SHOW, "seasons": [
        {"number": 1, "episodes": [{"number": 1}, {"number": 2}]}]}],
    "ratings-movies": [{"rated_at": "2026-01-01T20:00:00.000Z", "rating": 8, "movie": FILM}],
    "lists-watchlist": [{"listed_at": "2026-01-01T20:00:00.000Z", "movie": {
        "title": "Dune", "year": 2021, "ids": {"trakt": 30, "tmdb": 438631}}}],
    "hidden-recommendations": [{"type": "movie", "movie": {"title": "X", "ids": {"tmdb": 555}}}],
    "lists-lists": [{"name": "Anime", "ids": {"trakt": 99}}],
    "lists-list-99-animes": [{"listed_at": "2026-01-01T20:00:00.000Z", "show": SHOW}],
}


def episodes():
    past = "2017-12-01"
    future = (date.today() + timedelta(days=3)).isoformat()
    return [{"season": 1, "number": number, "name": f"Part {number}", "air_date": day,
             "runtime": 50}
            for number, day in ((1, past), (2, past), (3, past), (4, future))]


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setenv("REPAIRE_DATA", str(tmp_path))
    monkeypatch.delenv("TMDB_API_KEY", raising=False)
    tmdb.cache.clear()
    with TestClient(app, base_url="http://127.0.0.1") as test_client:
        yield test_client


@pytest.fixture
def base(client):
    connection = database.connect()
    with connection:
        trakt_import.import_export(connection, EXPORT)
    yield connection
    connection.close()


def find(base, name):
    return base.execute("SELECT * FROM library WHERE original_title = ?", (name,)).fetchone()


def test_import_fills_the_library_and_can_be_repeated(base):
    show = find(base, "Dark")
    assert (show["plays"], show["status"]) == (2, "seen")  # partly seen counts as seen
    assert (find(base, "Gold")["rating"], find(base, "Gold")["status"]) == (8, "seen")
    assert find(base, "Dune")["status"] == "planned"
    again = trakt_import.import_export(base, EXPORT)
    assert again["watches"] == again["ratings"] == again["watchlist"] == 0
    renumbered = {"watched-history": [entry | {"id": entry["id"] + 1000}
                                      for entry in EXPORT["watched-history"]]}
    assert trakt_import.import_export(base, renumbered)["watches"] == 0


def test_import_keeps_a_more_recent_local_rating(base):
    film = find(base, "Gold")
    library.rate(base, film["id"], 3)
    trakt_import.import_export(base, EXPORT)
    assert find(base, "Gold")["rating"] == 3


def test_calendar_only_follows_series_i_liked(base):
    show = find(base, "Dark")
    library.save_details(base, show["id"], {"title": "Dark"}, episodes())
    library.rate(base, show["id"], 5)
    assert not library.upcoming(base)
    library.rate(base, show["id"], 6)
    [row] = library.next_releases(base)
    assert (row["season"], row["first"], row["last"]) == (1, 4, 4)


def test_seen_and_unseen(client, base):
    film = find(base, "Dune")
    client.post(f"/bobine/title/{film['id']}/seen")
    assert find(base, "Dune")["status"] == "seen"
    planned, _ = library.search_library(base, Filters.from_query(QueryParams("")), planned=True)
    assert [row["title"] for row in planned] == ["Dark"]  # both lists merged, without Dune
    client.post(f"/bobine/title/{film['id']}/rating", data={"rating": 7})
    assert find(base, "Dune")["rating"] == 7
    client.post(f"/bobine/title/{film['id']}/rating", data={"rating": 7})  # same again: removed
    assert (find(base, "Dune")["rating"], find(base, "Dune")["status"]) == (None, "seen")
    client.post(f"/bobine/title/{film['id']}/rating", data={"rating": 7})
    client.post(f"/bobine/title/{film['id']}/seen")
    after = find(base, "Dune")
    assert (after["plays"], after["rating"], after["status"]) == (0, None, "untracked")


def select(base, query):
    rows, _ = library.search_library(base, Filters.from_query(QueryParams(query)))
    return {row["original_title"] for row in rows}


def test_library_filters(base):
    library.save_details(base, find(base, "Gold")["id"], {
        "genre_ids": ",18,12,", "community_rating": 6.4})
    library.save_details(base, find(base, "Dark")["id"], {
        "genre_ids": ",18,10765,", "community_rating": 8.4})
    assert select(base, "rating_min=8") == {"Gold"}
    assert select(base, "rating_min=9") == set()
    assert select(base, "rating_min=5&rating_max=8") == {"Gold"}
    assert select(base, "rating_max=6") == set()
    assert select(base, "public_min=7") == {"Dark"}
    assert select(base, "genre=drama") == {"Gold", "Dark"}
    # Same key, but another TMDB id for series.
    assert select(base, "genre=drama&genre=science-fiction") == {"Dark"}
    assert select(base, "type=film&year_to=2016") == {"Gold"}
    assert select(base, "rating_min=abc&genre=nope&page=-3") == {"Gold", "Dark"}


def test_kinds_and_hours(base):
    dark, gold, dune = (find(base, name)["id"] for name in ("Dark", "Gold", "Dune"))
    library.save_details(base, gold, {"genre_ids": ",16,", "runtime": 90})
    library.save_details(base, dune, {"genre_ids": ",99,", "runtime": 60})
    library.save_details(base, dark, {"title": "Dark"}, episodes())
    assert select(base, "type=anime") == {"Gold"}
    assert stats.minutes_watched(base) == 90 + 2 * 50  # two of its episodes were seen
    library.mark_seen(base, dune)
    assert select(base, "type=documentary&type=series") == {"Dune", "Dark"}
    library.toggle_seen(base, dark)
    library.toggle_seen(base, dark)  # now marked as a whole: the three aired episodes
    assert stats.minutes_watched(base) == 90 + 60 + 3 * 50


def test_styles_of_animation(base):
    dark, gold, dune = (find(base, name)["id"] for name in ("Dark", "Gold", "Dune"))
    library.save_details(base, gold, {"genre_ids": ",16,"})
    library.save_details(base, dark, {"genre_ids": ",16,"})
    library.save_details(base, dune, {"genre_ids": ",16,", "is_anime": 1})
    library.mark_seen(base, dune)
    for style, title in (("animated-film", "Gold"), ("cartoon", "Dark"), ("anime", "Dune")):
        assert select(base, f"type=anime&style={style}") == {title}
        criteria = Filters.from_query(QueryParams(f"type=anime&style={style}"))
        rows = base.execute("SELECT * FROM library")  # the catalogue follows the same rule
        assert {row["original_title"] for row in rows if criteria.accepts(row)} == {title}
    assert select(base, "type=anime&style=anime&style=cartoon") == {"Dune", "Dark"}
    assert select(base, "type=anime&style=nope") == {"Gold", "Dark", "Dune"}
    library.save_details(base, gold, {"genre_ids": ",18,"})
    assert select(base, "type=film&style=cartoon") == {"Gold"}  # styles are for animation only
    assert select(base, "type=film&type=anime&style=cartoon") == {"Gold", "Dark"}


def test_some_seasons_only(client, base):
    dark = find(base, "Dark")["id"]
    seasons = [{"season": season, "number": number, "name": None, "runtime": 50, "air_date": day}
               for season, day in ((0, "2017-01-01"), (1, "2017-12-01"), (2, "2019-06-01"),
                                   (3, "2020-06-01"), (4, "2999-01-01")) for number in (1, 2)]
    library.save_details(base, dark, {"title": "Dark"}, seasons)
    base.commit()
    address = f"/bobine/title/{dark}"
    page = client.get(address).text
    assert '<span class="soft">50 min</span>' in page and "2 episodes, 1h 40m" in page

    def seen():
        return [season["number"] for season in library.aired_seasons(base, dark) if season["seen"]]

    assert seen() == [1] and "1 of 3 seasons watched" in client.get(address).text
    client.post(address + "/seen")
    assert "seasons watched" not in client.get(address).text  # nothing to adjust any more
    client.post(address + "/seen")
    assert seen() == [1, 2, 3] and "Only watched some seasons?" in client.get(address).text
    before = find(base, "Dark")["last_watched_at"]
    client.post(address + "/seasons", data={"season": [1, 2]})
    assert seen() == [1, 2] and "2 of 3 seasons watched" in client.get(address).text
    assert (find(base, "Dark")["last_watched_at"], find(base, "Dark")["status"]) == (before, "seen")
    assert (stats.episodes_watched(base), stats.minutes_watched(base)) == (4, 200)
    client.post(address + "/seasons", data={"season": [2, 3, 4]})  # 4 is not out yet
    assert seen() == [2, 3] and stats.episodes_watched(base) == 4
    client.post(address + "/seasons")  # nothing ticked: nothing changes
    assert seen() == [2, 3]


def test_recommendations_say_how_many_ratings_are_missing(client, base):
    assert "Rate 19 more titles" in client.get("/bobine").text  # one is rated
    assert "Rate 19 more titles" in client.get("/bobine/explore?sort=estimate").text
    rate_two_genres(base)
    assert "more titles to get" not in client.get("/bobine").text


def test_discover_queries():
    def build(query):
        return Filters.from_query(QueryParams(query)).discover_queries()

    assert [kind for kind, _ in build("")] == ["movie", "show"]
    assert [kind for kind, _ in build("genre=horror")] == ["movie"]  # no such genre for series
    [(_, film)] = build("type=film&genre=science-fiction&public_min=8"
                        "&year_from=1990&year_to=1999&sort=public")
    assert film["with_genres"] == "878" and film["sort_by"] == "vote_average.desc"
    assert (film["vote_average.gte"], film["vote_count.gte"]) == (8, 200)
    assert film["primary_release_date.lte"] == "1999-12-31"
    assert all(query["with_genres"] == "16" for _, query in build("type=anime"))
    assert [kind for kind, _ in build("type=anime&style=cartoon")] == ["show"]
    assert [kind for kind, _ in build("type=anime&style=animated-film")] == ["movie"]
    assert "without_keywords" in build("type=anime&style=cartoon")[0][1]
    assert not any("without_keywords" in query for _, query in build("type=anime"))
    queries = build("type=anime&style=anime&type=film")
    assert [query.get("with_original_language") for _, query in queries] == [
        "ja|zh|cn|ko", "ja|zh|cn|ko", None]


def candidate(tmdb_id, title, genre):
    return {"media_type": "movie", "tmdb_id": tmdb_id, "title": title, "original_title": title,
            "year": 2020, "overview": "", "poster_path": "/p.jpg", "backdrop_path": None,
            "genre_ids": f",{genre},", "original_language": "en", "community_rating": 7.0,
            "community_votes": 5000, "release_date": "2020-01-01", "is_anime": 0}


def rate_two_genres(base):
    """Loves science fiction, hates horror."""
    for number in range(40):
        loved = number % 2 == 0
        title = library.save_title(base, {
            "media_type": "movie", "tmdb_id": 1000 + number, "title": f"Film {number}",
            "genre_ids": ",878," if loved else ",27,", "community_rating": 7.0,
            "community_votes": 5000})
        library.rate(base, title, 9 if loved else 3)
        related = candidate(1, "Good film", 878) if loved else candidate(2, "Bad film", 27)
        library.save_details(base, title, {}, (), [related, candidate(555, "Hidden", 878)])
    base.commit()


def test_recommendations_follow_my_ratings(client, base):
    rate_two_genres(base)
    found = recommendations.recommend(base)
    assert [title["title"] for title in found] == ["Good film"]  # 555 is hidden, 2 only disliked
    assert found[0]["expected"] > 7
    [estimated] = recommendations.add_estimates(base, [candidate(2, "Bad film", 27)])
    assert estimated["expected"] < 5
    results = recommendations.evaluate(base)
    assert results["model"] < results["my average"]
    assert "Good film" in client.get("/bobine").text
    link = "/bobine/tmdb/movie/1"
    assert link in client.get("/bobine/explore?sort=estimate&estimate_min=7").text
    assert link not in client.get("/bobine/explore?sort=estimate&estimate_max=5").text
    base.execute("INSERT INTO dismissed VALUES ('movie', 1)")
    assert not recommendations.recommend(base)


def test_home_leaves_out_titles_below_my_average(client, base):
    rate_two_genres(base)
    liked = base.execute("SELECT id FROM titles WHERE tmdb_id = 1000").fetchone()[0]
    library.save_details(base, liked, {}, (), [candidate(3, "Ghosts", 27)])  # hated genre
    assert {title["title"] for title in recommendations.recommend(base)} == {"Good film", "Ghosts"}
    assert [title["title"] for title in recommendations.suggest(base)] == ["Good film"]


def test_not_interested(client, base):
    rate_two_genres(base)
    fields = candidate(1, "Good film", 878)
    title = library.save_title(base, fields)
    library.save_details(base, title, fields)  # known already: TMDB is not asked
    library.toggle_watchlist(base, title)
    base.commit()
    good = {"media_type": "movie", "tmdb_id": 1}

    def mark(action):
        state = client.post("/bobine/mark", data=good | {"action": action}).json()
        return [name for name in ("seen", "planned", "dismissed") if state[name]]

    def listed(query=""):
        [found] = library.add_my_data(base, [dict(fields)])
        return Filters.from_query(QueryParams(query)).accepts_for_me(found)

    assert listed() and mark("dismissed") == ["dismissed"]  # and out of the watchlist
    assert not listed() and listed("title=good") and not recommendations.recommend(base)
    page = f"/bobine/title/{title}"
    assert "Not interested</button>" in client.get(page).text
    assert 'data-mark="dismissed" form="dismissed" aria-pressed="true"' in client.get(page).text
    client.post(f"{page}/dismissed")  # changed my mind
    assert listed() and recommendations.recommend(base)
    mark("dismissed")
    assert mark("planned") == ["planned"]  # the last choice wins
    mark("dismissed")
    assert mark("seen") == ["seen"]
    assert "Not interested</button>" not in client.get(page).text
    assert mark("seen") == []


def test_titles_turned_down_lower_the_similar_ones(client, base):
    rate_two_genres(base)
    liked = base.execute("SELECT id FROM titles WHERE tmdb_id = 1000").fetchone()[0]
    library.save_details(base, liked, {}, (), [
        candidate(3, "War film", 10752), candidate(4, "Musical", 10402)])

    def scores():
        return {title["title"]: (title["score"], title["expected"])
                for title in recommendations.recommend(base)}

    before = scores()
    assert before["War film"] == before["Musical"]
    for number in range(5, 10):
        library.toggle_dismissed(base, library.save_title(
            base, candidate(number, f"War {number}", 10752)))
    after = scores()
    assert after["War film"][0] < after["Musical"][0]
    assert after["War film"][1] == before["War film"][1]  # the estimate does not move


def test_the_first_model_can_be_used_again(client, base):
    rate_two_genres(base)
    [title] = recommendations.recommend(base)
    recent = title["expected"]
    config.save_setting("rating_model", "simple")
    [title] = recommendations.recommend(base)
    assert title["expected"] > 8 and title["expected"] != recent
    results = recommendations.evaluate(base)
    assert results["model"] == results["simple model"]
    config.save_setting("rating_model", "unknown")
    [title] = recommendations.recommend(base)
    assert title["expected"] == recent


def test_estimates_follow_the_language_and_the_decade(client, base):
    """Same genre and same public rating everywhere: only the new model sees a difference."""
    for number in range(60):
        korean, old = number % 2 == 0, number % 3 == 0
        title = library.save_title(base, candidate(2000 + number, f"Film {number}", 18) | {
            "original_language": "ko" if korean else "en", "year": 1975 if old else 2015})
        library.rate(base, title, 5 + 3 * korean - 2 * old)
    base.commit()

    def estimate(**changes):
        [title] = recommendations.add_estimates(base, [candidate(1, "New", 18) | changes])
        return title["expected"]

    assert estimate(original_language="ko") > estimate(original_language="en") + 1
    assert estimate(year=2015) > estimate(year=1975) + 0.5
    # A language never rated and a missing date or public rating must not break anything.
    assert 1 <= estimate(original_language="xx", year=None, community_rating=None,
                         community_votes=None) <= 10


def test_every_page_opens(client, base):
    show = find(base, "Dark")
    library.save_details(base, show["id"], {"title": "Dark"}, episodes())
    base.commit()
    for path in ("/", "/bobine", "/bobine/library?genre=drama&rating_min=9&sort=mine&order=asc",
                 "/bobine/explore?title=dark", "/bobine/explore?sort=estimate", "/bobine/calendar",
                 "/bobine/statistics", "/bobine/watchlist", "/bobine/settings",
                 "/bobine/library?page=99999999999999999999&year_from=-1&rating_min=nan",
                 f"/bobine/title/{show['id']}"):
        assert client.get(path).status_code == 200, path
    assert client.get("/bobine/title/999999").status_code == 404


def test_empty_library(client):
    for path in ("/", "/bobine", "/bobine/library", "/bobine/watchlist", "/bobine/statistics",
                 "/bobine/calendar", "/bobine/explore?sort=estimate"):
        assert client.get(path).status_code == 200, path


def test_zip_export():
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        for name, content in EXPORT.items():
            for number, entry in enumerate(content, 1):  # split like the real export
                archive.writestr(f"{name}-{number}.json", json.dumps([entry]))
        archive.writestr("user-profile.json", "{}")
    files = trakt_import.read_export(buffer)
    assert len(files["watched-history"]) == 2 and "ratings-movies" in files
    with pytest.raises(ValueError):
        trakt_import.import_export(None, {"holidays": []})


def test_other_websites_are_refused(client, base):
    film = find(base, "Gold")
    path = f"/bobine/title/{film['id']}/rating"
    evil = client.post(path, data={"rating": 1}, headers={"origin": "https://evil.example"})
    assert evil.status_code == 403
    assert client.get("/", headers={"host": "evil.example"}).status_code == 400
    assert client.post(path, data={"rating": 11}).status_code == 422


ONE_PIECE = {"id": 37854, "name": "One Piece", "first_air_date": "1999-10-20",
             "original_language": "ja", "vote_average": 8.7, "vote_count": 5000}


def fake_tmdb(path, key=None, **parameters):
    if path in ("/search/multi", "/trending/all/week"):
        return {"results": [{"id": 1, "media_type": "person", "name": "Someone"},
                            ONE_PIECE | {"media_type": "tv", "genre_ids": [16],
                                         "backdrop_path": "/b.jpg"}]}
    if path.endswith("/watch/providers"):
        return {"results": {"FR": {"flatrate": [{"provider_name": "Netflix"}]}}}
    if path.startswith(("/discover", "/trending")):
        return {"results": [ONE_PIECE | {"genre_ids": [16]}] if path.endswith("tv") else [],
                "total_pages": 3}
    if parameters.get("append_to_response", "").startswith("season/"):
        return {"season/1": {"episodes": [
            {"season_number": 1, "episode_number": 1, "name": "Luffy", "air_date": "1999-10-20"}]}}
    return ONE_PIECE | {"overview": "Pirates.", "created_by": [{"name": "Oda"}],
            "recommendations": {"results": [{"id": 9, "name": "Naruto", "poster_path": "/n.jpg"}]},
            "genres": [{"id": 16, "name": "Animation"}], "origin_country": ["JP"],
            "seasons": [{"season_number": 1, "air_date": date.today().isoformat()}],
            "tagline": ""}


def test_catalogue_and_new_title(client, base, monkeypatch):
    monkeypatch.setenv("TMDB_API_KEY", "test")
    monkeypatch.setattr(tmdb, "request", fake_tmdb)
    link = "/bobine/tmdb/show/37854"
    assert link in client.get("/bobine").text
    assert link in client.get("/bobine/explore?title=one").text
    assert link not in client.get("/bobine/explore?title=one&public_min=9").text
    assert link in client.get("/bobine/explore?type=anime").text
    assert link not in client.get("/bobine/explore?type=series").text
    page = client.get(link).text
    assert "Pirates." in page and "Oda" in page and "Naruto" in page
    row = base.execute("SELECT * FROM library WHERE tmdb_id = 37854").fetchone()
    assert (row["is_anime"], row["status"]) == (1, "untracked")
    client.post(f"/bobine/title/{row['id']}/seen")
    assert link in client.get("/bobine/explore?type=anime").text
    assert link not in client.get("/bobine/explore?type=anime&hide_seen=yes").text
    library.toggle_watchlist(base, row["id"])
    base.commit()
    assert link not in client.get("/bobine/explore?type=anime&hide_planned=yes").text
    assert link in client.get("/bobine/explore?type=anime&streaming=yes").text
    # A remembered answer is used instead of asking again.
    base.execute("UPDATE availability SET streaming = 0")
    base.commit()
    assert link not in client.get("/bobine/explore?type=anime&streaming=yes").text


def test_marks_on_posters_and_surprise(client, base, monkeypatch):
    monkeypatch.setenv("TMDB_API_KEY", "test")
    monkeypatch.setattr(tmdb, "request", fake_tmdb)
    one_piece = {"media_type": "show", "tmdb_id": 37854}
    state = client.post("/bobine/mark", data=one_piece | {"action": "planned"}).json()
    assert (state["seen"], state["planned"]) == (False, True)
    page = client.get("/bobine/surprise?type=anime")
    assert page.url.path == f"/bobine/title/{state['id']}"
    assert client.get("/bobine/surprise?type=documentary").status_code == 404
    state = client.post("/bobine/mark", data=one_piece | {"action": "seen"}).json()
    assert (state["seen"], state["planned"], state["rating"]) == (True, False, None)


def test_home_shows_the_eye_on_a_watched_title(client, base, monkeypatch):
    recent = candidate(3, "New film", 18) | {
        "year": date.today().year, "backdrop_path": "/b.jpg"}
    monkeypatch.setenv("TMDB_API_KEY", "test")
    monkeypatch.setattr(tmdb, "trending", lambda: [dict(recent)])
    monkeypatch.setattr(tmdb, "releases", list)
    assert 'class="watched"' not in client.get("/bobine").text
    library.rate(base, library.save_title(base, recent), 8)
    base.commit()
    page = client.get("/bobine").text
    # On the large picture and on its small one.
    assert page.count('class="watched" role="img" aria-label="Watched"') == 2
    assert '<span class="corner"><span class="score mine" title="My rating">8<' in page
    assert "Seen</span>" not in page


def test_backup_folder(client, tmp_path):
    folder = tmp_path / "cloud"
    address = "/bobine/settings/backup"
    assert "does not exist" in client.post(address, data={"folder": str(folder)}).text
    folder.mkdir()
    assert "Backup saved" in client.post(address, data={"folder": f'"{folder}"'}).text
    assert [path.name for path in folder.iterdir()] == ["repaire-backup.db"]


def test_cinema_only_titles_are_not_trending(monkeypatch):
    def request(path, key=None, **parameters):
        if path.startswith("/trending"):
            return {"results": [{"id": number, "media_type": "movie", "title": str(number),
                                 "vote_count": 100}
                                for number in (1, 2)]}
        return {"results": {"US": {"flatrate": [{}]} if "/2/" in path else {"rent": [{}]}}}

    monkeypatch.setattr(tmdb, "request", request)
    assert [title["tmdb_id"] for title in tmdb.load_trending()] == [2]


def test_explore_follows_the_week_then_the_most_watched(client, monkeypatch):
    def series(number, votes):
        return {"id": number, "name": f"Series {number}", "vote_count": votes,
                "first_air_date": "2020-01-01", "genre_ids": [16], "original_language": "ja"}

    def request(path, key=None, **parameters):
        if path == "/trending/tv/week":  # number 3 has almost no votes
            return {"results": [series(2, 50), series(3, 5), series(1, 9000)]}
        if path == "/discover/tv":
            assert parameters["sort_by"] == "vote_count.desc"
            return {"results": [series(1, 9000), series(4, 800)], "total_pages": 1}
        return {"results": []}

    monkeypatch.setattr(tmdb, "request", request)
    anime = Filters.from_query(QueryParams("type=anime&style=anime"))
    found, more = tmdb.trends(anime)
    assert [title["tmdb_id"] for title in found] == [2, 1, 4] and not more
    monkeypatch.setattr(tmdb, "TRENDS_SHOWN", 2)
    assert [title["tmdb_id"] for title in tmdb.trends(anime)[0]] == [2, 1]
    anime.page = 2
    assert [title["tmdb_id"] for title in tmdb.trends(anime)[0]] == [4]
    anime.page, anime.ascending = 1, True
    found, more = tmdb.trends(anime)
    assert [title["tmdb_id"] for title in found] == [1, 2] and not more


def test_latest_releases_mix_the_best_of_each_kind(client, monkeypatch):
    today = date.today()
    recent, old = (today - timedelta(5)).isoformat(), (today - timedelta(400)).isoformat()
    soon = (today + timedelta(5)).isoformat()
    seasons = {21: [old, recent, soon], 22: [old], 23: [recent], 31: [recent], 32: [""]}

    # Days it came out in cinemas, on disc, then on streaming, in France.
    summer = (today - timedelta(125)).isoformat()
    films = {11: (summer, old, recent), 12: (summer, recent, soon), 13: (summer, recent, recent),
             14: (summer,), 15: (old, recent, recent)}

    def request(path, key=None, **parameters):
        if path.startswith("/movie/"):
            days = films.get(int(path.split("/")[2]), ())
            return {"results": [
                {"iso_3166_1": "US", "release_dates": [
                    {"type": 4, "release_date": f"{old}T00:00:00.000Z"}]},
                {"iso_3166_1": "FR", "release_dates": [
                    {"type": kind, "release_date": f"{day}T00:00:00.000Z"}
                    for kind, day in zip((3, 5, 4), days)]}]}
        if path.startswith("/tv/"):
            number = int(path.split("/")[-1])
            if number not in seasons:
                raise tmdb.TmdbError("gone", 404)
            return {"seasons": [{"season_number": 0, "air_date": recent}] + [
                {"season_number": place, "air_date": day}
                for place, day in enumerate(seasons[number], 1)]}
        first, genre = (10, 18) if path.endswith("movie") else (
            (30, 16) if "with_genres" in parameters else (20, 18))
        return {"results": [{"id": first + n, "name": str(first + n), "genre_ids": [genre],
                             "popularity": 100 - n} for n in range(1, 8)]}

    monkeypatch.setattr(tmdb, "request", request)
    found = tmdb.load_releases()
    assert [title["tmdb_id"] for title in found] == [12, 21, 31, 13, 23]
    assert [title.get("season") for title in found[:3]] == [None, 2, 1]
    monkeypatch.setenv("TMDB_API_KEY", "test")
    monkeypatch.setattr(tmdb, "trending", list)
    monkeypatch.setattr(tmdb, "releases", lambda: found)
    assert ">Season 2<" in client.get("/bobine").text


def test_trending_titles_survive_a_restart(client, monkeypatch):
    monkeypatch.setattr(tmdb, "load_trending", lambda: [{"title": "Gold"}])
    assert tmdb.trending() == [{"title": "Gold"}]
    tmdb.cache.clear()  # as when the app starts again
    monkeypatch.setattr(tmdb, "load_trending", lambda: pytest.fail("asked TMDB again"))
    assert tmdb.trending() == [{"title": "Gold"}]


def test_enrichment_survives_a_missing_title(base, monkeypatch):
    def details(media_type, tmdb_id):
        if tmdb_id == 334524:
            raise tmdb.TmdbError("gone", 404)
        return {"poster_path": "/p.jpg"}, [], []

    monkeypatch.setattr(tmdb, "details", details)
    enrichment.stopping.clear()
    enrichment.run()
    assert (enrichment.progress()["done"], enrichment.progress()["error"]) == (3, "")
    assert find(base, "Dark")["poster_path"] == "/p.jpg"
    assert not enrichment.outdated_titles(base)


def test_key_is_checked_before_being_saved(client, monkeypatch):
    def refuse(*_, **__):
        raise tmdb.TmdbError("TMDB refuses this key.", 401)

    monkeypatch.setattr(tmdb, "request", refuse)
    assert "TMDB refuses" in client.post("/bobine/settings/key", data={"key": "bad"}).text
    assert config.tmdb_key() == ""


def test_statistics_put_the_widest_gaps_first(client, base):
    base.execute("DELETE FROM titles")
    for number, (mine, public) in enumerate([(9, 8.5), (10, 5.0), (3, 8.0), (6, 7.0)], 1):
        base.execute(
            """INSERT INTO titles (id, media_type, tmdb_id, title, community_rating,
               community_votes, runtime) VALUES (?, 'movie', ?, ?, ?, 500, 100)""",
            (number, 5000 + number, f"Film {number}", public))
        library.rate(base, number, mine)
    base.commit()
    figures = stats.statistics(base)
    assert [row["id"] for row in figures["higher"]] == [2, 1]
    assert [row["id"] for row in figures["lower"]] == [3, 4]
    assert figures["agreement"] == 0.5
    assert figures["lengths"][0]["label"] == "1h30 to 2h"
    assert "+5.0 against the public" in client.get("/bobine/statistics").text


def test_import_ignores_trakt_ids_and_reads_every_file(base):
    """Trakt gave old numbers to new viewings: none may be lost."""
    trakt_import.import_export(base, {"watched-history": [
        {"id": 1, "watched_at": "2026-02-01T20:00:00.000Z", "movie": FILM}]})
    assert find(base, "Gold")["plays"] == 2
    old = {"title": "Old", "year": 1950, "ids": {"trakt": 40, "tmdb": 40}}
    trakt_import.import_export(base, {
        "watched-movies": [{"last_watched_at": "1950-01-01T00:00:00.000Z", "movie": old}],
        "ratings-seasons": [{"rated_at": "2026-01-01T20:00:00.000Z", "rating": 4, "show": SHOW,
                             "season": {"number": 1}}]})
    assert find(base, "Old")["plays"] == 1
    assert base.execute("SELECT rating FROM ratings WHERE season = 1").fetchone()[0] == 4


def test_viewing_before_1970(client, base):
    film = find(base, "Gold")["id"]
    base.execute("UPDATE watches SET watched_at = '1942-11-26T00:00:00.000Z'")
    base.commit()
    assert client.get(f"/bobine/title/{film}").status_code == 200
    assert client.get("/bobine").status_code == 200


def test_backups(client, base, tmp_path, monkeypatch):
    base.commit()
    monkeypatch.chdir(tmp_path)
    database.backup()
    assert not (tmp_path / "repaire-backup.db").exists()  # no folder chosen
    folder = tmp_path / "backups"
    for day in range(1, 10):
        (folder / f"repaire-2020-01-{day:02}.db").touch()
    outside = tmp_path / "outside"
    outside.mkdir()
    page = client.post("/bobine/settings/backup", data={"folder": str(outside)})
    assert "Backup saved" in page.text
    database.backup()
    kept = sorted(path.name for path in folder.glob("*.db"))
    assert len(kept) == 7 and kept[0] == "repaire-2020-01-04.db"
    assert kept[-1] == f"repaire-{date.today()}.db"
    base.execute("DELETE FROM titles")  # as after losing the database
    base.commit()
    library.save_title(base, {"media_type": "movie", "tmdb_id": 1, "title": "New"})
    base.commit()
    database.backup()
    [kept] = outside.glob("repaire-backup-*.db")
    assert database.holdings(kept)[0] == 3
    assert database.holdings(outside / "repaire-backup.db")[0] == 1


def test_the_app_starts_when_a_backup_or_the_settings_fail(client, base, tmp_path, monkeypatch):
    def refuse(_):
        raise PermissionError
    monkeypatch.setattr(database, "copy_to", refuse)
    page = client.post("/bobine/settings/backup", data={"folder": str(tmp_path)})
    assert "Nothing can be written" in page.text
    assert "backup_folder" not in config.read_settings()
    (tmp_path / "settings.json").write_text("")
    database.backup()
    assert config.read_settings() == {}


def test_surprise_looks_at_the_whole_watchlist(client, base, monkeypatch):
    """Even past the first page, and with a title that TMDB has removed."""
    def request(path, **_):
        if path == "/movie/1/watch/providers":
            raise tmdb.TmdbError("gone", 404)
        return {"results": {"FR": {"flatrate": [1]}} if path.startswith("/movie/438631/") else {}}
    monkeypatch.setattr(tmdb, "request", request)
    monkeypatch.setattr(library, "PAGE_SIZE", 1)
    for number in (1, 2, None):
        title = library.save_title(base, {
            "media_type": "movie", "tmdb_id": number, "title": f"Film {number}"})
        library.toggle_watchlist(base, title)
    base.commit()
    answer = client.get("/bobine/surprise", follow_redirects=False)
    assert answer.headers["location"] == f"/bobine/title/{find(base, 'Dune')['id']}"


def test_marking_works_without_tmdb(client, base):
    base.commit()
    answer = client.post(
        "/bobine/mark", data={"media_type": "movie", "tmdb_id": 438631, "action": "seen"})
    assert answer.json()["seen"]


def test_refresh_includes_titles_added_meanwhile(client, base, monkeypatch):
    base.commit()
    asked = []

    def details(media_type, tmdb_id):
        if tmdb_id == 70523:  # one of the first round
            with closing(database.connect()) as other, other:
                library.toggle_watchlist(other, library.save_title(other, {
                    "media_type": "movie", "tmdb_id": 7, "title": "Late"}))
        asked.append(tmdb_id)
        return {"title": "Found"}, [], []
    monkeypatch.setattr(tmdb, "details", details)
    enrichment.stopping.clear()
    enrichment.run()
    assert sorted(asked) == [7, 70523, 334524, 438631]
