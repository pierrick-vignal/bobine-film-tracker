import io
import json
import zipfile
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


def candidate(tmdb_id, title, genre):
    return {"media_type": "movie", "tmdb_id": tmdb_id, "title": title, "original_title": title,
            "year": 2020, "overview": "", "poster_path": "/p.jpg", "backdrop_path": None,
            "genre_ids": f",{genre},", "original_language": "en", "community_rating": 7.0,
            "community_votes": 5000, "release_date": "2020-01-01", "is_anime": 0}


def test_recommendations_follow_my_ratings(client, base):
    """Loves science fiction, hates horror: the ranking must show it."""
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
    found = recommendations.recommend(base)
    assert [title["title"] for title in found] == ["Good film"]  # 555 is hidden, 2 only disliked
    assert found[0]["expected"] > 8
    [estimated] = recommendations.add_estimates(base, [candidate(2, "Bad film", 27)])
    assert estimated["expected"] < 5
    results = recommendations.evaluate(base)
    assert results["model"] < results["my average"]
    assert "Good film" in client.get("/bobine").text
    link = "/bobine/tmdb/movie/1"
    assert link in client.get("/bobine/explore?sort=estimate&estimate_min=8").text
    assert link not in client.get("/bobine/explore?sort=estimate&estimate_max=5").text
    client.post("/bobine/dismiss", data={"media_type": "movie", "tmdb_id": 1})
    assert not recommendations.recommend(base)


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


def test_zip_upload(client):
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        for name, content in EXPORT.items():
            for number, entry in enumerate(content, 1):  # split like the real export
                archive.writestr(f"{name}-{number}.json", json.dumps([entry]))
        archive.writestr("user-profile.json", "{}")
    page = client.post("/bobine/settings/trakt", files={"export": ("a.zip", buffer.getvalue())})
    assert "Trakt export imported" in page.text
    buffer.seek(0)
    files = trakt_import.read_export(buffer)
    assert len(files["watched-history"]) == 2 and "ratings-movies" in files
    other = io.BytesIO()
    with zipfile.ZipFile(other, "w") as archive:
        archive.writestr("holidays.json", "[]")
    for content in (b"nope", other.getvalue()):
        page = client.post("/bobine/settings/trakt", files={"export": ("a.zip", content)})
        assert "not a Trakt export" in page.text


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
    if path.startswith("/discover"):
        return {"results": [ONE_PIECE | {"genre_ids": [16]}] if path.endswith("tv") else [],
                "total_pages": 3}
    if parameters["append_to_response"].startswith("season/"):
        return {"season/1": {"episodes": [
            {"season_number": 1, "episode_number": 1, "name": "Luffy", "air_date": "1999-10-20"}]}}
    return ONE_PIECE | {"overview": "Pirates.", "created_by": [{"name": "Oda"}],
            "recommendations": {"results": [{"id": 9, "name": "Naruto", "poster_path": "/n.jpg"}]},
            "genres": [{"id": 16, "name": "Animation"}], "origin_country": ["JP"],
            "seasons": [{"season_number": 1}],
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


def test_enrichment_survives_a_missing_title(base, monkeypatch):
    def details(media_type, tmdb_id):
        if tmdb_id == 334524:
            raise tmdb.TmdbError("gone", 404)
        return {"poster_path": "/p.jpg"}, [], []

    monkeypatch.setattr(tmdb, "details", details)
    enrichment.progress.update(done=0, error="")
    enrichment.run()
    assert (enrichment.progress["done"], enrichment.progress["error"]) == (3, "")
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
