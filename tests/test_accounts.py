"""The online version: one account and one library per person."""

from contextlib import closing

import pytest
from fastapi.testclient import TestClient

from repaire import accounts, config, database
from repaire.films import enrichment, library, recommendations, tmdb
from repaire.main import app
from scripts.films_only import copy_films

FILM = {"id": 1, "title": "Gold", "release_date": "2016-01-01"}
FILM_ROW = {"media_type": "movie", "tmdb_id": 1, "title": "Gold"}
MARK = {"media_type": "movie", "tmdb_id": 1, "action": "seen"}


@pytest.fixture
def server(tmp_path, monkeypatch):
    monkeypatch.setenv("REPAIRE_DATA", str(tmp_path))
    monkeypatch.setenv("REPAIRE_HOST", "localhost")
    monkeypatch.setenv("REPAIRE_INVITE", "friends")
    monkeypatch.setenv("TMDB_API_KEY", "key")
    monkeypatch.setattr(tmdb, "request", lambda path, **_: {"results": []} | FILM)
    tmdb.cache.clear()
    accounts.failures.clear()
    with TestClient(app, base_url="https://localhost"):
        yield


def browser():
    return TestClient(app, base_url="https://localhost")


def join(name, password="long enough", invite="friends"):
    person = browser()
    answer = person.post("/join", data={"name": name, "password": password, "invite": invite})
    return person, answer


def test_a_guest_looks_around_and_saves_nothing(server):
    anna, _ = join("Anna")
    anna.post("/bobine/mark", data=MARK | {"tmdb_id": 2})
    guest = browser()
    hub = guest.get("/")
    assert "Not available online yet" in hub.text and 'href="/coffre"' not in hub.text
    home = guest.get("/bobine")
    assert 'href="/login">Sign in</a>' in home.text and 'title="Repaire"' in home.text
    assert "Library" not in home.text
    title = guest.get("/bobine/tmdb/movie/1")
    assert "Gold" in title.text and "to rate it" in title.text and "<form method" not in \
        title.text.split("<main>")[1].split("</main>")[0]
    assert "data-mark" not in guest.get("/bobine/explore?title=gold").text
    for path in ("mark", "title/1/dismissed", "title/1/seen", "title/1/rating",
                 "title/1/watchlist"):
        assert guest.post(f"/bobine/{path}", data=MARK | {"rating": 5}).status_code == 401
    with accounts.using(config.GUEST), closing(database.connect()) as connection:
        assert library.totals(connection) == {"movies": 0, "shows": 0}
    assert "Disallow: /" in guest.get("/robots.txt").text


def test_the_initial_tells_who_is_signed_in(server):
    anna, page = join("anna")
    assert 'title="Signed in as anna"' in page.text and ">A</a>" in page.text
    assert 'href="/login"' not in page.text


def test_personal_pages_need_an_account(server):
    stranger = browser()
    for path in ("library", "watchlist", "statistics", "calendar", "surprise", "settings",
                 "progress"):
        path = f"/bobine/{path}"
        assert stranger.get(path, follow_redirects=False).headers["location"] == "/login"
    assert stranger.post("/bobine/mark", data=MARK).status_code == 401
    assert stranger.get("/health").status_code == 200
    stranger.cookies.set(accounts.COOKIE, "invented")
    assert stranger.get("/bobine/library", follow_redirects=False).status_code == 303


def test_each_person_has_their_own_library(server):
    (anna, page), (bob, _) = join("Anna"), join("Bob")
    assert page.url.path == "/bobine"
    assert anna.post("/bobine/mark", data=MARK).json()["seen"]
    assert "Gold" in anna.get("/bobine/library").text
    assert "Gold" not in bob.get("/bobine/library").text
    assert bob.get("/bobine/title/1").status_code == 404
    assert "Signed in as Bob" in bob.get("/bobine/settings").text


def test_few_models_stay_in_memory(server, monkeypatch):
    monkeypatch.setattr(recommendations, "CACHES_KEPT", 1)
    for name in ("Anna", "Bob"):
        join(name)
    assert [folder.name for folder in recommendations.caches] == ["2"]


def test_the_background_refresh_writes_in_the_right_library(server, monkeypatch):
    monkeypatch.setattr(tmdb, "details", lambda *_: ({"title": "Renamed"}, [], []))
    (anna, _), (bob, _) = join("Anna"), join("Bob")
    with accounts.using(1):
        with closing(database.connect()) as connection, connection:
            library.toggle_seen(connection, library.save_title(connection, FILM_ROW))
        enrichment.start()
    for _ in range(100):
        if not anna.get("/bobine/progress").json()["running"]:
            break
        enrichment.stopping.wait(0.05)
    assert anna.get("/bobine/progress").json()["done"] == 1
    assert "Renamed" in anna.get("/bobine/library").text
    assert bob.get("/bobine/progress").json()["done"] == 0


def test_joining_needs_the_invitation_a_free_name_and_a_password(server, monkeypatch):
    assert join("Anna", invite="guess")[1].status_code == 403
    assert "8 characters" in join("Anna", password="short")[1].text
    assert join("Anna")[1].url.path == "/bobine"
    assert "taken" in join(" anna ")[1].text
    monkeypatch.delenv("REPAIRE_INVITE")
    assert join("Bob", invite="")[1].status_code == 403
    assert len(accounts.everyone()) == 1


def test_the_session_lasts_and_ends_when_asked(server):
    anna, _ = join("Anna")
    [cookie] = anna.cookies.jar
    assert cookie.secure and cookie.has_nonstandard_attr("HttpOnly")
    assert cookie.expires - accounts.time.time() > 360 * 24 * 3600
    stolen = {accounts.COOKIE: cookie.value}
    assert anna.post("/logout").url.path == "/login"
    late = browser()
    late.cookies.update(stolen)
    assert late.get("/bobine/library").url.path == "/login"
    assert anna.post("/login", data={"name": "ANNA", "password": "long enough"}
                     ).url.path == "/bobine"


def test_wrong_passwords_end_up_blocked(server, monkeypatch):
    monkeypatch.setattr(accounts, "ATTEMPTS", 2)
    join("Anna")
    person = browser()
    wrong = {"name": "Anna", "password": "wrong"}
    for _ in range(accounts.ATTEMPTS):
        assert person.post("/login", data=wrong).status_code == 401
    right = {"name": "Anna", "password": "long enough"}
    assert person.post("/login", data=right).status_code == 429


def test_a_forgotten_password_is_replaced(server):
    anna, _ = join("Anna")
    password = accounts.reset_password("anna")
    assert anna.get("/bobine/library").url.path == "/login"
    assert anna.post("/login", data={"name": "Anna", "password": password}).url.path == "/bobine"
    assert accounts.reset_password("nobody") is None


def test_what_belongs_to_one_computer_is_closed(server, tmp_path):
    anna, _ = join("Anna")
    assert anna.get("/coffre").status_code == anna.get("/coffre/settings").status_code == 404
    for path, data in (("/stop", {}), ("/bobine/settings/key", {"key": "x"}),
                       ("/bobine/settings/backup", {"folder": str(tmp_path)})):
        assert anna.post(path, data=data).status_code == 404
    page = anna.get("/bobine/settings").text
    assert "TMDB key" not in page and "Backup folder" not in page
    assert config.read_settings() == {}


def test_the_copy_of_a_library_leaves_coffre_out(tmp_path, monkeypatch):
    monkeypatch.setenv("REPAIRE_DATA", str(tmp_path))
    database.initialise()
    with closing(database.connect()) as connection, connection:
        library.save_title(connection, {"media_type": "movie", "tmdb_id": 1, "title": "Gold"})
        connection.execute("INSERT INTO tasks (label) VALUES ('Call Northbank')")
    copy = tmp_path / "copy.db"
    assert copy_films(tmp_path / "repaire.db", copy)["titles"] == 1
    assert b"Gold" in copy.read_bytes()
    assert b"Northbank" not in copy.read_bytes() and b"bank_links" not in copy.read_bytes()
