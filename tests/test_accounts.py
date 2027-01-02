"""The online version: one account and one library per person."""

from contextlib import closing

import pytest
from fastapi.testclient import TestClient

from repaire import accounts, config, database
from repaire.films import enrichment, library, recommendations, tmdb
from repaire.main import app
from repaire.money import banks, example, powens
from repaire.money.routes import router as money_router
from scripts.copy_coffre import copy_coffre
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
    assert "Look at an example" in hub.text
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


def open_northbank(person):
    """An account in Coffre, with a value, a referral, a task and a line of the month."""
    page = person.post("/coffre/accounts", data={
        "name": "Northbank", "category": "cash", "status": "core", "next_step": "Call Northbank"})
    own = page.url.path
    person.post(f"{own}/entries", data={"day": "2026-01-01", "value_1": "1234"})
    person.post("/coffre/referrals/1", data={"referral": "northbank-code"})
    person.post("/coffre/todo", data={"label": "Northbank papers"})
    person.post("/coffre/cash-flow", data={
        "section": "Income", "label": "Northbank pay", "amount": "2000"})
    return own


COFFRE_PAGES = ("", "/accounts", "/update", "/settings", "/accounts/new")


def test_each_person_has_their_own_coffre(server):
    (anna, _), (bob, _) = join("Anna"), join("Bob")
    own = open_northbank(anna)
    with accounts.using(1):
        config.save_setting("powens", {})
        (config.data_dir() / "logos").mkdir()
        (config.data_dir() / "logos" / "northbank.png").write_bytes(b"picture")
    assert "€1,234" in anna.get("/coffre").text and "€1,234" in anna.get("/").text
    assert anna.get("/coffre/logos/northbank.png").status_code == 200
    for path in ("/", *(f"/coffre{path}" for path in COFFRE_PAGES)):
        page = bob.get(path)
        assert page.status_code == 200
        assert "orthbank" not in page.text.replace('placeholder="Northbank"', ""), path
        assert "1,234" not in page.text, path
    for path in (own, "/coffre/logos/northbank.png"):
        assert bob.get(path).status_code == 404
    before = anna.get(own).text
    assert bob.post(f"{own}/delete").status_code == 404
    bob.post("/coffre/cash-flow/1/delete")
    assert anna.get(own).text == before
    assert "Northbank papers" in anna.get("/coffre/todo").text
    assert "Northbank pay" in anna.get("/coffre").text


def test_the_to_do_list_is_for_the_owner_who_shares_only_the_links(server):
    (anna, _), (bob, _) = join("Anna"), join("Bob")
    own = {"name": "Amber", "category": "p2p", "status": "core", "notes": "Private note"}
    for person, count in ((anna, 1), (bob, 0)):
        account = person.post("/coffre/accounts", data=own).url.path
        home, form = person.get("/coffre").text, person.get(account).text
        assert home.count(">To do</a>") == count and ">Referrals</a>" in home
        assert form.count('name="next_step"') == form.count('name="next_date"') == count
    anna.post("/coffre/accounts/1/entries", data={"day": "2026-01-01", "value_1": "1234"})
    anna.post("/coffre/referrals/1", data={
        "referral": "https://example.com/?ref=abc", "referral_friend": "€10",
        "referral_mine": "€77", "referral_terms": "€500 in 30 days",
        "referral_page": "https://example.com/me",
        "referral_picks": "PEA\n50% World · Example ETF · XX0000000001"})
    page = bob.get("/coffre/referrals").text
    for text in ('href="https://example.com/?ref=abc"', "€10", "€77", "€500 in 30 days", "Amber",
                 "recommended setup",
                 "<h5>PEA</h5>", "Example ETF", 'data-copy="XX0000000001"'):
        assert text in page
    for text in ("1,234", "Private note", "example.com/me", "/coffre/referrals/1", ">Edit<"):
        assert text not in page
    anna.post("/coffre/accounts/1", data=own | {"link": "https://amber.example/private/me"})
    for referral, shown in (("CODE12", 'data-copy="CODE12"'), ("", "Not available yet"),
                            ("CODE12", 'href="https://amber.example"')):
        anna.post("/coffre/referrals/1", data={"referral": referral, "referral_friend": "€10"})
        assert shown in bob.get("/coffre/referrals").text
    # A platform that is only advised has a place in the list, without a bonus nor a link.
    anna.post("/coffre/accounts", data=own | {"name": "Bank", "category": "cash",
                                              "link": "https://bank.example/login"})
    anna.post("/coffre/referrals/2", data={"referral_rank": "1"})
    advice = bob.get("/coffre/referrals").text
    assert "<h3>Bank</h3>" in advice and "bank.example" not in advice
    for path in ("/todo", "/referrals/1"):
        assert anna.get(f"/coffre{path}").status_code == 200
        assert bob.get(f"/coffre{path}").status_code == 404
    for path in ("/todo", "/todo/1/done", "/referrals/1", "/accounts/1/step/done"):
        assert bob.post(f"/coffre{path}", data={"label": "x"}).status_code == 404


def test_friends_get_a_short_coffre_and_the_owner_the_whole_one(server):
    (anna, _), (bob, _) = join("Anna"), join("Bob")
    form, whole = (person.get("/coffre/accounts/new").text for person in (bob, anna))
    for name in ("status", "minimum", "target"):
        assert f'name="{name}"' in whole and f'name="{name}"' not in form
    assert "Employee savings" in whole and "Employee savings" not in form
    for label in ("Investments", "Savings", "Cash", "Platform *", "Value today"):
        assert f">{label}<" in form
    # Only the name is needed, and the first value can be given at once.
    assert bob.post("/coffre/accounts", data={
        "name": "Northbank", "category": "cash"}).url.path == "/coffre/accounts/1"
    home = bob.post("/coffre/accounts", data={
        "name": "Amber", "category": "stocks", "value": "500", "rate": "5", "monthly": "30"})
    assert home.url.path == "/coffre" and "€500" in home.text and "€25" in home.text
    assert "Add an account" in home.text
    assert "€30</em> is missing" in home.text  # the monthly amount is in the cash flow
    with accounts.using(2), closing(database.connect()) as connection, connection:
        connection.execute("UPDATE entries SET day = '2026-01-01'")
    bob.post("/coffre/update", data={"day": database.date.today().isoformat(), "value_2": "700"})
    for path in ("", "/accounts/2"):
        page = bob.get(f"/coffre{path}").text
        assert "+€200" in page and "deposits included" in page
        for words in ("gained", "Money invested", "Added or taken out", "Your plan",
                      "a year on average"):
            assert words not in page, (path, words)
    for path in ("/accounts", "/update"):
        page = bob.get(f"/coffre{path}").text
        for words in ("Added", "Your plan", "Gain", "Available"):
            assert words not in page, (path, words)
    wrong = {"name": "Other", "category": "stocks", "value": "abc"}
    assert bob.post("/coffre/accounts", data=wrong).status_code == 400
    assert bob.post("/coffre/accounts", data=wrong | {"value": "", "category": "p2p"}
                    ).status_code == 400
    assert "Other" not in bob.get("/coffre/accounts").text
    assert "add a detail" in bob.post("/coffre/accounts", data={
        "name": "Amber", "category": "cash"}).text


def test_a_guest_sees_an_invented_coffre_and_changes_nothing(server):
    anna, _ = join("Anna")
    open_northbank(anna)
    guest = browser()
    home = guest.get("/coffre").text
    assert "invented example" in home and "Amber Loans" in home and "€1,234" not in home
    with accounts.using(config.GUEST), closing(database.connect()) as connection:
        ids = [row["id"] for row in connection.execute("SELECT id FROM accounts")]
    assert len(ids) == len(example.ACCOUNTS)
    pages = ["", "/accounts", *(f"/accounts/{number}" for number in ids)]
    for path in pages:
        page = guest.get(f"/coffre{path}")
        assert page.status_code == 200 and page.url.path == f"/coffre{path}"
        for words in ("<form", "data-edit", "To do", "Referrals", "Try a withdrawal",
                      "/update", "/accounts/new", "northbank-code",
                      "Northbank papers", "Northbank pay"):
            assert words not in page.text, (path, words)
    for path in ("/update", "/settings", "/accounts/new", "/todo", "/referrals", "/powens",
                 "/logos/northbank.png"):
        answer = guest.get(f"/coffre{path}", follow_redirects=False)
        assert answer.headers["location"] == "/login?to=/coffre", path
    for route in money_router.routes:
        if "POST" in route.methods:
            path = route.path.replace("{account_id}", "1").replace("{task_id}", "1").replace(
                "{line_id}", "1")
            assert guest.post(path).status_code == 401, path
    example.show_to_guests()  # at each start: nobody else is touched, nothing is doubled
    assert guest.get("/coffre/accounts").text.count("<span>Amber Loans") == 1
    assert "€1,234" in anna.get("/coffre").text


def test_friends_type_their_values_by_hand(server, monkeypatch):
    anna, _ = join("Anna")
    open_northbank(anna)
    assert "Powens" not in anna.get("/coffre/settings").text
    update = anna.get("/coffre/update").text
    assert "Typed by hand." in update and "linked in the settings" not in update
    for path in ("links", "powens", "powens/read", "powens/connect", "powens/forget"):
        assert anna.post(f"/coffre/settings/{path}").status_code == 404
    with accounts.using(1):  # links copied without the access: nothing is asked to Powens
        with closing(database.connect()) as connection, connection:
            connection.execute("INSERT INTO bank_links (bank_account, account_id) VALUES (5, 1)")
        assert banks.refresh()
        config.save_setting("powens", {"domain": "den", "client_id": "1", "user": 1, "token": "x"})
    monkeypatch.setattr(powens, "connections", list)
    assert "Connect a bank" in anna.get("/coffre/settings").text


def test_coffre_is_copied_without_touching_bobine(tmp_path, monkeypatch):
    for name in ("source", "target"):
        (tmp_path / name).mkdir()
        monkeypatch.setenv("REPAIRE_DATA", str(tmp_path / name))
        database.initialise()
        with closing(database.connect()) as connection, connection:
            library.save_title(connection, FILM_ROW | {"title": f"Film of {name}"})
            connection.execute("INSERT INTO tasks (label) VALUES (?)", (f"Task of {name}",))
    alone = tmp_path / "coffre.db"
    assert copy_coffre(tmp_path / "source" / "repaire.db", alone)["tasks"] == 1
    assert b"Film of" not in alone.read_bytes()
    copy_coffre(alone, tmp_path / "target" / "repaire.db")
    with closing(database.connect()) as connection:
        assert [row[0] for row in connection.execute("SELECT label FROM tasks")] == [
            "Task of source"]
        assert [row[0] for row in connection.execute("SELECT title FROM titles")] == [
            "Film of target"]


def test_one_account_opens_both_apps(server):
    anna, _ = join("Anna")
    assert anna.get("/coffre").status_code == 200
    page = anna.get("/coffre/settings").text
    assert "Signed in as Anna" in page and "on this computer" not in page
    assert 'name="to" value="/coffre/settings"' in page
    for left, sign_in in (("/bobine/settings", "/login?to=/bobine"), ("", "/login?to=/bobine"),
                          ("/coffre/settings", "/login?to=/coffre")):
        anna.post("/login", data={"name": "Anna", "password": "long enough"})
        gone = anna.post("/logout", data={"to": left}, follow_redirects=False)
        assert gone.headers["location"] == sign_in
    assert gone.headers["clear-site-data"] == '"cache"'
    right = {"name": "Anna", "password": "long enough"}
    assert 'name="to" value="/coffre"' in anna.post(
        "/login", data=right | {"password": "wrong", "to": "/coffre"}).text
    assert anna.post("/login", data=right | {"to": "/coffre"}).url.path == "/coffre"
    assert anna.get("/bobine/library").url.path == "/bobine/library"
    for elsewhere in ("https://example.com", "//example.com"):
        answer = anna.post("/login", data=right | {"to": elsewhere}, follow_redirects=False)
        assert answer.headers["location"] == "/bobine"


def test_the_banks_of_each_person_are_read_in_their_own_folder(server, monkeypatch):
    join("Anna"), join("Bob")
    read = []
    monkeypatch.setattr(banks, "refresh", lambda: read.append(config.data_dir().name) or
                        len(read) > 1)
    assert not banks.refresh_everyone()  # the first one failed, the second is still read
    assert read == ["1", "2"]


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
    [cookie] = [one for one in anna.cookies.jar if one.name == accounts.COOKIE]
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


def test_kept_connections_stay_with_their_account(server):
    """Online the connections are used again, never for the data of somebody else."""
    people = {name: join(name)[0] for name in ("Anna", "Bob")}
    for name, person in people.items():
        answer = person.post("/coffre/accounts", data={"name": f"Bank of {name}",
                                                       "category": "cash", "status": "core"})
        assert answer.status_code == 200
    for _ in range(3):
        for name, other in (("Anna", "Bob"), ("Bob", "Anna")):
            page = people[name].get("/coffre/accounts").text
            assert f"Bank of {name}" in page and f"Bank of {other}" not in page


def test_a_failed_change_is_undone_on_a_kept_connection(server, tmp_path):
    path = tmp_path / "trial.db"
    with database.kept(path, "CREATE TABLE things (name TEXT)") as connection:
        connection.execute("INSERT INTO things VALUES ('kept')")
    with pytest.raises(ValueError), database.kept(path) as again:
        assert again is connection
        again.execute("DELETE FROM things")
        raise ValueError
    with database.kept(path) as connection:
        assert connection.execute("SELECT count(*) FROM things").fetchone()[0] == 1


def test_what_the_browser_may_keep_and_load(server):
    anna, _ = join("Anna")
    page = anna.get("/coffre")
    assert "script-src 'self'" in page.headers["content-security-policy"]
    assert page.headers["cache-control"] == "private, no-cache"
    assert "Cookie" in page.headers["vary"]
    ahead = anna.get("/coffre", headers={"Sec-Purpose": "prefetch"})
    assert ahead.headers["cache-control"] == "private, max-age=10"
    assert "immutable" in anna.get("/static/style.css?v=1").headers["cache-control"]
    # A page asked for before a change must not be shown after it.
    before = anna.cookies["saved"]
    anna.post("/coffre/accounts", data={"name": "Bank", "category": "cash", "status": "core"})
    assert anna.cookies["saved"] != before


def test_the_number_of_accounts_is_limited(server, monkeypatch):
    monkeypatch.setattr(accounts, "MOST_ACCOUNTS", 1)
    join("Anna")
    _, answer = join("Bob")
    assert answer.status_code == 400 and "no room" in answer.text


def test_a_database_stays_open_from_the_start(server, tmp_path):
    """Two first users at once would block each other on the network disk of the host."""
    join("Anna")
    for account in ("1", config.GUEST):
        assert database.idle[tmp_path / "users" / account / "repaire.db"]
