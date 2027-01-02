import os
import re
from concurrent.futures import ThreadPoolExecutor
from datetime import date, timedelta
from inspect import iscoroutinefunction

import httpx
import pytest
from fastapi.testclient import TestClient

from repaire import config, database
from repaire.main import app
from repaire.money import banks, portfolio, powens, prices
from repaire.money import routes as money_routes
from repaire.money.charts import flow, line_chart, round_steps, tree_map

ACCOUNT = {"name": "Northlend", "category": "p2p", "status": "core", "rate": "", "monthly": "",
           "minimum": "10", "link": "https://example.com"}


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setenv("REPAIRE_DATA", str(tmp_path))
    monkeypatch.delenv("TMDB_API_KEY", raising=False)
    with TestClient(app, base_url="http://127.0.0.1") as test_client:
        yield test_client


@pytest.fixture
def base(client):
    connection = database.connect()
    yield connection
    connection.close()


def add(client, **changes):
    response = client.post("/coffre/accounts", data=ACCOUNT | changes)
    assert response.status_code == 200, response.text
    return int(str(response.url).rsplit("/", 1)[1])


def save(client, day, **fields):
    return client.post("/coffre/update", data={"day": day} | fields)


@pytest.mark.parametrize("text, expected", [
    ("", None), ("  ", None), ("0", 0), ("1100", 1100), ("1 234,56 €", 1234.56),
    ("1\u202f234,5", 1234.5), ("1,234.56", 1234.56), ("1.234,56", 1234.56), ("1,234", 1234),
    ("12.5", 12.5), (",5", 0.5), ("-50", -50), ("−50", -50), ("+50", 50), ("1,234,567", 1234567),
    ("0,125", 0.125), ("0.050", 0.05), ("1234,567", 1234.567), ("-1,234", -1234),
])
def test_amounts_are_read_the_french_and_the_english_way(text, expected):
    assert portfolio.read_number(text) == expected


@pytest.mark.parametrize("text", ["abc", "1e5", "nan", "--5", "5-", "12,", "9" * 310])
def test_anything_else_is_refused(text):
    with pytest.raises(ValueError):
        portfolio.read_number(text)


def test_deposits_are_not_gains(client, base):
    account_id = add(client)
    save(client, "2026-01-01", **{f"value_{account_id}": "1000"})
    save(client, "2026-02-01", **{f"value_{account_id}": "1 510,00", f"added_{account_id}": "500"})
    save(client, "2026-03-01", **{f"value_{account_id}": "1320", f"added_{account_id}": "-200"})
    [account] = portfolio.accounts(base)
    assert (account["value"], account["put_in"], account["gain"]) == (1320, 1300, 20)
    base.execute("UPDATE accounts SET rate = 11.8")
    [account] = portfolio.accounts(base)
    assert account["income"] == pytest.approx(account["value"] * 0.118)


def test_the_yearly_return_is_compounded(client, base):
    def rate(*entries, account_id=None):
        account_id = account_id or add(client, name=f"P2P {len(portfolio.accounts(base))}")
        for day, value, added in entries:
            save(client, day, **{f"value_{account_id}": value, f"added_{account_id}": added})
        return portfolio.yearly_return(base, account_id)

    # 30% in three years is 9.1% a year, not 10%.
    assert rate(("2023-01-01", 100, 0), ("2026-01-01", 130, 0)) == pytest.approx(9.14, abs=0.01)
    assert rate(("2025-01-01", 100, 0), ("2026-01-01", 80, 0)) == pytest.approx(-20, abs=0.03)
    # A deposit made at some point of the year counts for half of it.
    assert rate(("2025-01-01", 100, 0), ("2026-01-01", 214.88, 100)) == pytest.approx(10, abs=0.03)
    assert rate(("2025-01-01", 100, 0), ("2026-01-01", 0, 0)) == -100
    for entries in (
        [("2026-01-01", 100, 0), ("2026-02-01", 105, 0)],
        [("2025-01-01", 0, 0), ("2026-01-01", 1000, 1000)],
        [("2025-01-01", 0, 0), ("2025-12-24", 1000, 1000), ("2026-01-01", 1010, 0)],
        [("2025-01-01", 0, 0), ("2026-01-01", 0, 0)],
    ):
        assert rate(*entries) is None


def test_an_account_left_behind_does_not_lower_the_yearly_return(client, base):
    first, second = add(client), add(client, name="Savings")
    save(client, "2025-01-01", **{f"value_{first}": "1000", f"value_{second}": "1000"})
    save(client, "2025-07-02", **{f"value_{second}": "1048.68"})
    save(client, "2026-01-01", **{f"value_{first}": "1100"})
    assert portfolio.yearly_return(base) == pytest.approx(10, abs=0.1)


def test_a_mistyped_year_is_refused_and_never_locks_the_pages(client, base):
    add(client)
    account = portfolio.accounts(base)[0]["id"]
    form = {"day": "0026-01-01", f"value_{account}": "10"}
    assert client.post("/coffre/update", data=form).status_code == 400
    base.execute("INSERT INTO entries (account_id, day, value) VALUES (?, '0026-01-01', 10), "
                 "(?, '2026-01-01', 12)", (account, account))
    base.commit()
    for path in ("/coffre", f"/coffre/accounts/{account}"):
        assert client.get(path).status_code == 200


def test_same_day_corrects_the_value_and_keeps_the_deposit(client, base):
    account_id = add(client)
    save(client, "2026-01-01", **{f"value_{account_id}": "1000"})
    save(client, "2026-02-01", **{f"value_{account_id}": "1500", f"added_{account_id}": "500"})
    save(client, "2026-02-01", **{f"value_{account_id}": "1505"})
    assert portfolio.accounts(base)[0]["gain"] == 5


def test_accounts_left_empty_keep_their_last_value(client, base):
    first, second = add(client), add(client, name="Savings", category="savings")
    save(client, "2026-01-01", **{f"value_{first}": "100", f"value_{second}": "50"})
    save(client, "2026-02-01", **{f"value_{first}": "110", f"value_{second}": ""})
    assert [point["value"] for point in portfolio.history(base)] == [150, 160]
    # An account that appears later is money put in, not a gain.
    third = add(client, name="Amber Loans")
    save(client, "2026-03-01", **{f"value_{third}": "40"})
    assert portfolio.history(base)[-1] == {"day": "2026-03-01", "value": 200, "put_in": 190}
    assert portfolio.totals(portfolio.accounts(base))["gain"] == 10


def test_a_mistake_saves_nothing(client, base):
    first, second = add(client), add(client, name="Savings")
    tomorrow = (date.today() + timedelta(days=1)).isoformat()
    for day, fields in [
        ("2026-01-01", {f"value_{first}": "100", f"value_{second}": "abc"}),
        ("2026-01-01", {f"value_{first}": "100", f"added_{second}": "20"}),
        (tomorrow, {f"value_{first}": "100"}),
        ("yesterday", {f"value_{first}": "100"}),
    ]:
        assert save(client, day, **fields).status_code == 400
    assert not portfolio.history(base)


def test_account_form_is_checked(client, base):
    add(client)
    for changes in ({}, {"name": " "}, {"name": "A", "category": "gold"},
                    {"name": "A", "rate": "x"}, {"name": "A", "rate": "11.125"},
                    {"name": "A", "link": "javascript:alert(1)"},
                    {"name": "A", "next_date": "soon"}):
        assert client.post("/coffre/accounts", data=ACCOUNT | changes).status_code == 400
    assert len(portfolio.accounts(base)) == 1


def test_months_keep_the_day_when_they_can():
    months = portfolio.months_after(date(2026, 11, 30), date(2027, 3, 30))
    assert [str(day) for day in months] == ["2026-12-30", "2027-01-30", "2027-02-28", "2027-03-30"]
    assert portfolio.months_after(date(2026, 1, 15), date(2026, 2, 14)) == []


def test_the_value_grows_from_the_last_real_one(client, base):
    today = date.today()
    account_id = add(client, rate="10", monthly="100")
    save(client, (today - timedelta(days=1461)).isoformat(), **{f"value_{account_id}": "1000"})
    [account] = portfolio.accounts(base)
    # Four years at 10%, compounded, and 48 monthly amounts that each grow from their own day.
    alone = 1000 * 1.1 ** 4
    assert account["planned"] == account["put_in"] - 1000 == 4800
    assert alone + 4800 < account["value"] < alone + 4800 * 1.1 ** 4
    assert account["known"] == 1000 and account["estimated"]
    points = portfolio.history(base)
    assert points[-1] == {"day": today.isoformat(), "value": account["value"], "put_in": 5800}
    assert 49 <= len(points) <= 50 and points[0]["value"] == 1000
    assert base.execute("SELECT count(*) FROM entries").fetchone()[0] == 1  # nothing is written
    page = client.get(f"/coffre/accounts/{account_id}").text
    assert "estimated, €1,000 on" in page
    assert "estimated since then" in client.get("/coffre").text

    # A real value starts the estimate again, and the automatic amounts do not count as a gain.
    save(client, today.isoformat(), **{f"value_{account_id}": "6000"})
    [account] = portfolio.accounts(base)
    assert (account["value"], account["put_in"], account["gain"]) == (6000, 5800, 200)
    assert not account["estimated"]
    # Typing what was added replaces the automatic amounts.
    save(client, today.isoformat(), **{f"value_{account_id}": "6000", f"added_{account_id}": "0"})
    assert portfolio.accounts(base)[0]["put_in"] == 1000


def test_rate_alone_monthly_alone_and_what_is_never_estimated(client, base):
    year = (date.today() - timedelta(days=1461)).isoformat()
    for name, changes, expected in (
            ("Rate", {"rate": "10"}, 1464.1), ("Monthly", {"monthly": "10"}, 1480),
            ("Loss", {"rate": "-10"}, 656.1), ("Neither", {}, 1000),
            ("Idea", {"monthly": "10", "status": "idea"}, 1000),
            ("Linked", {"rate": "10", "monthly": "10"}, 1000)):
        account_id = add(client, name=name, **changes)
        client.post(f"/coffre/accounts/{account_id}/entries",
                    data={"day": year, f"value_{account_id}": "1000"})
        if name == "Linked":
            base.execute("INSERT INTO bank_links (bank_account, account_id) VALUES (1, ?)",
                         (account_id,))
            base.commit()
        found = {account["name"]: account for account in portfolio.accounts(base)}
        assert found[name]["value"] == pytest.approx(expected, abs=0.01), name
    overdrawn = add(client, name="Overdrawn", rate="10")
    client.post(f"/coffre/accounts/{overdrawn}/entries",
                data={"day": year, f"value_{overdrawn}": "-50"})
    found = {account["name"]: account for account in portfolio.accounts(base)}
    assert found["Overdrawn"]["value"] == -50


def test_edit_and_delete(client, base):
    account_id = add(client)
    save(client, "2026-01-01", **{f"value_{account_id}": "100"})
    save(client, "2026-01-02", **{f"value_{account_id}": "101"})
    client.post(f"/coffre/accounts/{account_id}", data=ACCOUNT | {
        "status": "leaving", "next_step": "<b>Leave</b>", "next_date": "2020-01-01"})
    listed = client.get("/coffre/todo").text
    assert "Ready since 1 Jan 2020" in listed and "&lt;b&gt;Leave" in listed
    client.post(f"/coffre/accounts/{account_id}", data=ACCOUNT | {
        "status": "leaving", "next_step": "Leave", "next_date": "2099-01-01"})
    assert "After 1 Jan 2099" in client.get("/coffre/todo").text
    assert "After 1 Jan 2099" in client.get(f"/coffre/accounts/{account_id}").text
    client.post(f"/coffre/accounts/{account_id}/entries/delete", data={"day": "2026-01-02"})
    assert [point["value"] for point in portfolio.history(base)] == [100]
    client.post(f"/coffre/accounts/{account_id}/delete")
    assert not portfolio.accounts(base) and not portfolio.history(base)
    assert client.get(f"/coffre/accounts/{account_id}").status_code == 404


def test_every_page_opens(client):
    assert "No money tracked yet" in client.get("/coffre").text
    assert "No account yet" in client.get("/").text
    account_id = add(client, status="idea", rate="")
    for path in ("", "/accounts", "/accounts/new", f"/accounts/{account_id}", "/todo", "/update",
                 "/settings", "/referrals", f"/referrals/{account_id}"):
        assert client.get(f"/coffre{path}").status_code == 200
    save(client, "2026-01-01", **{f"value_{account_id}": "1000"})
    assert "The line starts with a second date" in client.get("/coffre").text
    save(client, "2026-02-01", **{f"value_{account_id}": "1010"})
    for path in ("", "/accounts", f"/accounts/{account_id}", "/update"):
        assert "€1,010" in client.get(f"/coffre{path}").text
    assert "€1,010 in 1 account" in client.get("/").text


def test_the_edit_form_gives_back_the_exact_numbers(client, base):
    account_id = add(client, rate="11,8", monthly="12345,67", minimum="1234567")
    form = client.get(f"/coffre/accounts/{account_id}").text
    assert 'value="12345.67"' in form and 'value="1234567"' in form and 'value="11.8"' in form


def test_an_overdrawn_account_is_counted_and_explained(client, base):
    savings, current = add(client, name="Savings"), add(client, name="Current", category="cash")
    save(client, "2026-01-01", **{f"value_{savings}": "1000", f"value_{current}": "-400"})
    home = client.get("/coffre").text
    assert "€600" in home and "in 2 accounts" in home and "Overdrawn accounts (−€400)" in home
    listed = client.get("/coffre/accounts").text
    assert "100.0%" in listed and "166.7%" not in listed


def test_emptied_accounts_keep_their_history_on_the_home_page(client):
    account_id = add(client)
    assert "Give the value of your accounts" in client.get("/coffre").text
    save(client, "2026-01-01", **{f"value_{account_id}": "1000"})
    save(client, "2026-02-01", **{f"value_{account_id}": "0", f"added_{account_id}": "-1000"})
    home = client.get("/coffre").text
    assert "Evolution" in home and "Where it is" not in home
    assert "€0 in 0 accounts" in client.get("/").text


def test_ideas_are_not_paid_each_month(client, base):
    add(client, monthly="50")
    add(client, name="Later", status="idea", monthly="300")
    assert portfolio.totals(portfolio.accounts(base))["monthly"] == 50


def test_errors_lead_back_to_the_right_application(client):
    assert "Back to Coffre" in client.get("/coffre/accounts/999").text
    assert "Back to Bobine" in client.get("/nothing").text


def test_values_are_never_saved_on_the_event_loop():
    # A write waiting for the lock there would freeze every page, see read_form.
    for route in money_routes.router.routes:
        assert not iscoroutinefunction(route.endpoint), route.path


def test_the_map_gives_each_account_its_share_of_the_area(client, base):
    for rank, category in enumerate(["p2p", "p2p", "p2p", "stocks", "cash", "retirement"], 1):
        account_id = add(client, name=f"Platform {rank}", category=category)
        save(client, "2026-01-01", **{f"value_{account_id}": str(rank * 100)})
    ways = portfolio.splits(portfolio.accounts(base))
    assert [way["key"] for way in ways] == ["type", "when", "yield", "plan"]
    for way in ways:
        areas = {}
        for group in tree_map(way["groups"]):
            assert min(group["x"], group["y"]) >= 0
            assert max(group["x"] + group["w"], group["y"] + group["h"]) <= 100.01
            for tile in group["tiles"]:
                assert max(tile["x"] + tile["w"], tile["y"] + tile["h"]) <= 100.01
                areas[tile["name"]] = group["w"] * group["h"] * tile["w"] * tile["h"] / 1e8
        assert areas == {f"Platform {rank}": pytest.approx(rank / 21, abs=1e-3)
                         for rank in range(1, 7)}


def test_money_to_take_out_much_later_is_not_available_this_year():
    account = {"category": "p2p", "status": "leaving", "next_date": "2099-01-01"}
    assert portfolio.available(account) == "later"
    assert portfolio.available(account | {"next_date": None}) == "year"


def test_the_cash_flow_adds_up(client, base):
    account = add(client, monthly="40")
    for section, label, amount in (("Income", "Salary", "1 000"), ("Home", "Rent", "500"),
                                   ("Food", "Market", "160,5")):
        line = {"section": section, "label": label, "amount": amount}
        page = client.post("/coffre/cash-flow", data=line).text
    assert "€1,000</em> comes in" in page and "€300</em> is left over" in page
    drawn = flow(portfolio.month(portfolio.month_lines(base), portfolio.accounts(base)))
    whole = drawn["whole"]
    assert whole["out"] == pytest.approx(whole["y"] + whole["h"])  # the bands fill it exactly
    salary = f"/coffre/cash-flow/{portfolio.month_lines(base)[0]['id']}"
    assert f'data-edit="{salary}"' in page and f"/accounts/{account}/monthly" in page
    line = {"section": "Income", "label": "Salary", "amount": "600"}
    page = client.post(salary, data=line).text
    assert "is missing" in page and "Taken from savings" in page
    for wrong in ({"amount": "-600"}, {"amount": ""}, {"amount": "abc"}, {"label": " "}):
        assert client.post(salary, data=line | wrong).status_code == 400
    page = client.post(f"/coffre/accounts/{account}/monthly", data={"amount": "75"}).text
    assert "€75 is invested" in page
    assert client.post(f"/coffre/accounts/{account}/monthly",
                       data={"amount": "-1"}).status_code == 400
    assert "Salary" not in client.post(f"{salary}/delete").text
    assert len(portfolio.month_lines(base)) == 2


def test_every_line_of_a_long_month_stays_in_the_drawing():
    lines = [{"section": "Income", "label": "Salary", "amount": 2000},
             {"section": "Home", "label": "Rent", "amount": 900}]
    lines += [{"section": f"Section {rank % 7}", "label": str(rank), "amount": 5}
              for rank in range(30)]
    drawn = flow(portfolio.month(
        [line | {"id": 1, "color": "", "emoji": ""} for line in lines], []))
    for node in [drawn["whole"], *drawn["income"], *drawn["sections"], *drawn["lines"]]:
        assert 10 <= node["middle"] <= drawn["height"] - 10
        assert node["y"] >= 0 and node["y"] + node["h"] <= drawn["height"]


def test_a_month_balanced_to_the_cent_has_nothing_left_or_missing():
    lines = [{"id": 1, "section": name, "label": name, "amount": amount, "color": "", "emoji": ""}
             for name, amount in (
        ("Income", 2000.30), ("Home", 1000.10), ("Food", 1000.20))]
    assert portfolio.month(lines, [])["left"] == 0


def test_a_line_has_a_color_and_an_emoji_and_changes_section(client, base):
    def drawn():
        return flow(portfolio.month(portfolio.month_lines(base), portfolio.accounts(base)))

    def kinds():
        return {node["label"]: node.get("color") or node["kind"]
                for node in drawn()["sections"] + drawn()["lines"]}

    for section, label in (("Income", "Salary"), ("Home", "Rent"), ("Home", "Power"),
                           ("Food", "Market")):
        client.post("/coffre/cash-flow", data={"section": section, "label": label, "amount": "10"})
    assert kinds()["Home"] == kinds()["Rent"] == "c2" and kinds()["Food"] == "c3"
    rent = portfolio.month_lines(base)[1]
    pink = "#e24d8b"
    line = {"section": "Home", "label": "Rent", "amount": "10", "color": pink,
            "emoji": "👨‍👩‍👧‍👦"}
    page = client.post(f"/coffre/cash-flow/{rent['id']}", data=line).text
    assert "👨‍👩‍👧‍👦 Rent" in page and f'style="--slice:{pink}"' in page
    assert (kinds()["Rent"], kinds()["Home"], kinds()["Power"]) == (pink, "c2", "c2")
    for wrong in ({"color": "red"}, {"color": "#e24d8b;x"}, {"emoji": "house"},
                  {"emoji": "🏠" * 17}):
        assert client.post(f"/coffre/cash-flow/{rent['id']}", data=line | wrong).status_code == 400

    # Moving the first line of a section leaves the order of the sections, and their colors.
    client.post(f"/coffre/cash-flow/{rent['id']}", data=line | {"section": "Food"})
    assert [(row["section"], row["label"]) for row in portfolio.month_lines(base)] == [
        ("Income", "Salary"), ("Home", "Power"), ("Food", "Market"), ("Food", "Rent")]
    assert (kinds()["Home"], kinds()["Food"], kinds()["Rent"]) == ("c2", "c3", pink)
    parts = {node["label"]: node["part"] for node in drawn()["sections"] + drawn()["lines"]}
    assert parts["Rent"] == parts["Food"] + ".1"


def test_an_older_database_gets_the_color_and_the_emoji(base):
    base.execute("ALTER TABLE month_lines DROP COLUMN color")
    base.execute("ALTER TABLE month_lines DROP COLUMN emoji")
    base.execute("INSERT INTO month_lines (section, label, amount) VALUES ('Home', 'Rent', 5)")
    base.commit()
    database.initialise()
    [line] = portfolio.month_lines(base)
    assert (line["label"], line["color"], line["emoji"]) == ("Rent", "", "")


def test_income_is_recognised_in_any_case(client, base):
    client.post("/coffre/cash-flow", data={"section": "income", "label": "Pay", "amount": "10"})
    assert portfolio.month_lines(base)[0]["section"] == "Income"


def test_only_the_logos_of_the_folder_are_served(client, tmp_path):
    folder = tmp_path / "logos"
    folder.mkdir()
    (folder / "northlend.png").write_bytes(b"picture")
    add(client, name="Northlend · Savings")
    address = re.compile(r'<img class="logo" src="(/coffre/logos/northlend\.png\?v=\d+)"')
    before = address.search(client.get("/coffre/accounts").text)[1]
    assert client.get(before).content == b"picture"
    os.utime(folder / "northlend.png", (1, 1))
    assert address.search(client.get("/coffre/accounts").text)[1] != before
    assert client.get("/coffre/logos/northlend.png").content == b"picture"
    for name in ("other.png", "..%2Frepaire.db", "..%5Crepaire.db"):
        assert client.get(f"/coffre/logos/{name}").status_code == 404


def test_chart_covers_every_point():
    assert line_chart([{"day": "2026-01-01", "value": 1, "put_in": 1}]) is None
    for low, high in ((0, 0), (5, 5), (-20, 3), (20120, 20140), (0.2, 0.3), (1000, 98000)):
        steps = round_steps(low, high)
        assert steps[0] <= low and steps[-1] >= high and 2 <= len(steps) <= 8, steps
    assert round_steps(100, 100.9) == [100, 101]
    chart = line_chart([{"day": "2026-01-01", "value": 100, "put_in": 100},
                        {"day": "2026-01-11", "value": 120, "put_in": 100},
                        {"day": "2026-01-21", "value": 110, "put_in": 105}])
    assert [point["x"] for point in chart["points"]] == [0, 50, 100]
    assert all(0 <= point["y"] <= 100 for point in chart["points"])


KEYS = {"domain": "https://den-sandbox.biapi.pro/", "client_id": "123",
        "client_secret": "s3cr3t-value"}


class FakePowens:
    """Answers like the documentation of Powens says, and remembers the requests."""

    def __init__(self, **answers):
        self.calls = []
        self.answers = {
            "/auth/init": (200, {"auth_token": "first", "type": "permanent", "id_user": 7}),
            "/auth/renew": (200, {"access_token": "second", "token_type": "Bearer"}),
            "/auth/token/code": (200, {"code": "a+b", "type": "temporary"}),
            "/users/me/connections": (200, {"connections": [
                {"id": 1, "state": None, "connector": {"name": "Northbank"}},
                {"id": 2, "state": "SCARequired", "connector": {"name": "Tradewell"}},
                {"id": 3, "state": "websiteUnavailable", "connector": None},
                {"id": 4, "state": "passwordExpired", "error_message": "Choose a new password",
                 "connector": {"name": "Oldbank"}},
                {"id": 5, "state": "notSupported", "connector": {"name": "Closed"}}]}),
            "/users/me/accounts": (200, {"accounts": [
                {"id": 10, "id_connection": 1, "name": "Savings", "type": "livret_a",
                 "balance": 1234.4},
                {"id": 11, "id_connection": 1, "name": "Dollars", "type": {"name": "checking"},
                 "balance": 99.5, "currency": {"id": "USD"}},
                {"id": 12, "id_connection": 1, "name": "Gone", "deleted": "2026-01-01 00:00:00"},
                {"id": 13, "id_connection": 1, "name": "Unread", "balance": "12.3"}]}),
            "/users/me": (200, {}),
        } | answers

    def request(self, method, url, headers, **options):
        path = url.removeprefix("https://den-sandbox.biapi.pro/2.0")
        self.calls.append((method, path, headers, options))
        status, payload = self.answers.get(path, (204, {}))
        return httpx.Response(status, json=payload)


@pytest.fixture
def fake_powens(monkeypatch):
    def install(**answers):
        fake = FakePowens(**answers)
        monkeypatch.setattr(powens, "client", fake)
        return fake
    return install


def test_powens_keys_are_checked_and_the_secret_is_never_saved(client, tmp_path, fake_powens):
    fake = fake_powens()
    assert "Keys accepted" in client.post("/coffre/settings/powens", data=KEYS).text
    assert powens.saved() == {"domain": "den-sandbox", "client_id": "123", "user": 7,
                              "token": "first"}
    assert "s3cr3t-value" not in (tmp_path / "settings.json").read_text("utf-8")
    # The same application again: the user, and so its banks, are kept.
    client.post("/coffre/settings/powens", data=KEYS)
    assert (powens.saved()["user"], powens.saved()["token"]) == (7, "second")
    assert [path for _, path, _, _ in fake.calls].count("/auth/init") == 1
    renewal = next(options for _, path, _, options in fake.calls if path == "/auth/renew")
    assert renewal["json"]["id_user"] == 7 and renewal["json"]["revoke_previous"] is True


def test_another_application_does_not_abandon_the_connected_banks(client, fake_powens):
    fake = fake_powens()
    client.post("/coffre/settings/powens", data=KEYS)
    other = KEYS | {"client_id": "456"}
    assert "another application" in client.post("/coffre/settings/powens", data=other).text
    assert powens.saved()["client_id"] == "123"
    fake.answers["/users/me"] = (401, {})  # the first application no longer exists
    assert "Keys accepted" in client.post("/coffre/settings/powens", data=other).text
    assert powens.saved()["client_id"] == "456"


@pytest.mark.parametrize("answer", [
    (400, {"code": "invalid_client"}), (404, {}), (500, {}),
    (200, {"auth_token": "short", "type": "temporary", "id_user": 7}), (200, {}),
])
def test_refused_powens_keys_are_not_saved(client, fake_powens, answer):
    fake_powens(**{"/auth/init": answer})
    page = client.post("/coffre/settings/powens", data=KEYS).text
    assert "Powens refuses these keys" in page and "s3cr3t-value" not in page
    assert not powens.saved()


@pytest.mark.parametrize("domain", ["", "evil.example/x", "a b", "127.0.0.1:80", "-a", "a@b"])
def test_only_a_powens_domain_is_contacted(client, fake_powens, domain):
    fake = fake_powens()
    assert "The domain looks like" in client.post(
        "/coffre/settings/powens", data=KEYS | {"domain": domain}).text
    assert not fake.calls


def test_a_bank_is_connected_through_powens(client, fake_powens):
    fake_powens()
    client.post("/coffre/settings/powens", data=KEYS)
    sent = client.post("/coffre/settings/powens/connect", follow_redirects=False)
    address = httpx.URL(sent.headers["location"])
    assert (address.host, address.path) == ("webview.powens.com", "/fr/connect")
    asked = address.params
    assert asked["code"] == "a+b" and asked["domain"] == "den-sandbox.biapi.pro"
    assert asked["redirect_uri"] == "http://127.0.0.1/coffre/powens"
    assert asked["connector_capabilities"] == "bank,bankwealth"
    back = f"/coffre/powens?connection_id=1&state={asked['state']}"
    page = client.get(back).text
    assert "Bank connected" in page and "Savings" in page and "€1,234" in page
    assert "99.5 USD" in page and "checking" in page and "{&#39;" not in page
    assert "Gone" not in page and "Unread" in page
    assert "Sign in to Tradewell" in page and "does not answer for now" in page
    assert "Choose a new password" in page and "Sign in to Oldbank" in page
    assert "cannot be repaired" in page
    assert "does not match" in client.get(back).text  # the same answer works only once
    again = client.post("/coffre/settings/powens/connect", data={"connection": "2"},
                        follow_redirects=False)
    address = httpx.URL(again.headers["location"])
    assert address.path == "/fr/reconnect" and address.params["connection_id"] == "2"


@pytest.mark.parametrize("error, message", [
    ("access_denied", "stopped before the end"), ("server_error", "Powens had a problem")])
def test_a_failed_connection_says_why(client, fake_powens, error, message):
    fake_powens()
    client.post("/coffre/settings/powens", data=KEYS)
    sent = client.post("/coffre/settings/powens/connect", follow_redirects=False)
    state = httpx.URL(sent.headers["location"]).params["state"]
    assert message in client.get(f"/coffre/powens?error={error}&state={state}").text


def test_deleting_the_connections_deletes_them_at_powens_first(client, fake_powens):
    fake = fake_powens(**{"/users/me": (500, {})})
    client.post("/coffre/settings/powens", data=KEYS)
    assert "error 500" in client.post("/coffre/settings/powens/forget").text
    assert powens.saved()
    fake.answers["/users/me"] = (401, {})  # refused is not deleted
    assert "Type the keys again" in client.post("/coffre/settings/powens/forget").text
    assert powens.saved()
    fake.answers["/users/me"] = (204, {})
    assert "are deleted" in client.post("/coffre/settings/powens/forget").text
    assert not config.read_settings()["powens"]
    deleted = [path for method, path, _, _ in fake.calls if method == "DELETE"]
    assert "/users/me/connections/1" in deleted and deleted[-1] == "/users/me"


def test_linked_accounts_follow_the_bank(client, base, fake_powens):
    def answer(day, savings, cash):
        return (200, {"accounts": [
            {"id": 10, "id_connection": 1, "name": "Shares", "type": "market", "balance": savings,
             "last_update": f"{day} 08:00:00"},
            {"id": 11, "id_connection": 1, "name": "Cash", "type": "checking", "balance": cash,
             "last_update": f"{day} 08:00:00"},
            {"id": 12, "id_connection": 1, "name": "Dollars", "balance": 9,
             "last_update": f"{day} 08:00:00", "currency": {"id": "USD"}}]})

    fake = fake_powens(**{
        "/users/me/connections": (200, {"connections": [
            {"id": 1, "state": None, "connector": {"name": "Northbank"}}]}),
        "/users/me/accounts": answer("2026-02-01", 1870.5, 260.25),
        "/users/me/accounts/10/transactions": (200, {"transactions": [
            {"type": "transfer", "value": 99, "date": "2026-02-01"},  # already in the last entry
            {"type": "transfer", "value": 40, "date": "2026-02-10"},
            {"type": "market_order", "value": -40, "date": "2026-02-10"}]})})
    client.post("/coffre/settings/powens", data=KEYS)
    shares = add(client, name="Shares", category="stocks")
    cash = add(client, name="Cash", category="cash")
    save(client, "2026-01-01", **{f"value_{shares}": "2000", f"value_{cash}": "250"})
    linked = {"bank_10": shares, "bank_11": cash, "bank_12": ""}
    assert "Links saved" in client.post("/coffre/settings/links", data=linked).text

    def state():
        return {account["name"]: (account["value"], account["gain"], account["updated_on"])
                for account in portfolio.accounts(base)}
    # The typed values were estimates: correcting them is neither a loss nor a gain.
    assert state() == {"Shares": (1870.5, 0, "2026-02-01"), "Cash": (260.25, 0, "2026-02-01")}
    fake.answers["/users/me/accounts"] = answer("2026-03-01", 1960, 220.25)
    assert "up to date" in client.post("/coffre/settings/powens/read").text
    assert ("PUT", "/users/me/connections/1") in [call[:2] for call in fake.calls]
    assert state()["Shares"] == (1960, pytest.approx(49.5), "2026-03-01")
    assert state()["Cash"] == (220.25, pytest.approx(0), "2026-03-01")
    # Reading twice on the same day changes nothing, and an older balance is left out.
    fake.answers["/users/me/connections/1"] = (409, {"code": "conflict"})
    assert "refused to read" in client.post("/coffre/settings/powens/read").text
    assert state()["Shares"][1] == pytest.approx(49.5)
    save(client, "2026-03-05", **{f"value_{shares}": "1990"})
    assert banks.refresh()
    assert state()["Shares"][0] == 1990
    assert "Read the banks again" in client.get("/coffre/update").text


def test_shares_follow_their_price_between_two_readings(client, base, fake_powens, monkeypatch):
    def read(day, balance):
        return (200, {"accounts": [{"id": 10, "id_connection": 1, "name": "Shares",
                                    "balance": balance, "last_update": f"{day} 08:00:00"}]})

    share = {"code_type": "ISIN", "label": "World fund", "code": "XX0000000001",
             "quantity": 10, "unitvalue": 100}
    fake = fake_powens(**{
        "/users/me/accounts": read("2026-02-01", 1050),
        "/users/me/accounts/10/investments": (200, {"investments": [
            share, share | {"code": "XX0000000002", "label": "Unpriced", "unitvalue": 5},
            share | {"code_type": "UNKNOWN"}]}),
        "/users/me/accounts/10/transactions": (200, {"transactions": [
            {"type": "transfer", "value": 40, "date": "2026-02-02"}]})})
    known = {"XX0000000001": ("2026-02-03", 110)}
    monkeypatch.setattr(prices, "latest", known.get)
    client.post("/coffre/settings/powens", data=KEYS)
    shares = add(client, name="Shares", category="stocks")
    client.post("/coffre/settings/links", data={"bank_10": shares})

    def state():
        [account] = portfolio.accounts(base)
        return account["value"], account["gain"], account["updated_on"]
    assert state() == (1050, None, "2026-02-01")
    assert banks.refresh()
    assert state() == (1150, 100, "2026-02-03")  # 10 x 110, and 10 x 5 at the old price
    page = client.get(f"/coffre/accounts/{shares}").text
    assert "World fund" in page and "€110.00" in page and "1 Feb 2026" in page
    known["XX0000000001"] = ("2026-02-04", 11)  # a split: the number of shares is out of date
    assert banks.refresh()
    assert state() == (1150, 100, "2026-02-03")
    # The next reading counts the transfer made before the last estimate.
    fake.answers["/users/me/accounts"] = read("2026-02-05", 1200)
    assert banks.refresh()
    assert state() == (1200, 110, "2026-02-05")


@pytest.mark.parametrize("answers, expected", [
    ([[{"isin": "XX1", "instrumentId": 7}],
      {"series": {"history": {"data": [[1770000000000, 9]]},
                  "intraday": {"data": [[1770100000000, 9.5]]}}}], 9.5),
    ([[{"isin": "OTHER", "instrumentId": 7}]], None),
    ([[{"isin": "XX1", "instrumentId": 7}], {"series": {"history": None}}], None),
    ([[{"isin": "XX1", "instrumentId": 7}], {"info": "closed"}], None),
    (["<html>"], None),
])
def test_a_price_is_read_or_left_out(monkeypatch, answers, expected):
    waiting = iter(answers)
    monkeypatch.setattr(prices, "ask", lambda *_, **__: next(waiting))
    found = prices.latest("XX1")
    assert (found and found[1]) == expected


def test_a_link_goes_to_one_existing_account(client, base, fake_powens):
    fake_powens()
    client.post("/coffre/settings/powens", data=KEYS)
    account_id = add(client)
    twice = client.post("/coffre/settings/links",
                        data={"bank_10": account_id, "bank_11": account_id})
    assert twice.status_code == 400 and "same account" in twice.text
    assert client.post("/coffre/settings/links", data={"bank_10": "999"}).status_code == 400
    assert not banks.links(base)
    client.post("/coffre/settings/links", data={"bank_10": account_id})
    assert list(banks.links(base)) == [10]
    client.post("/coffre/settings/links", data={"bank_11": account_id})  # moved to another one
    assert list(banks.links(base)) == [11]
    client.post("/coffre/settings/links", data={"bank_11": ""})
    assert not banks.links(base)
    client.post("/coffre/settings/links", data={"bank_10": account_id})
    client.post("/coffre/settings/powens/forget")
    assert not banks.links(base)


def test_a_bank_that_asks_to_sign_in_is_not_said_up_to_date(client, fake_powens):
    fake_powens()
    client.post("/coffre/settings/powens", data=KEYS)
    page = client.post("/coffre/settings/powens/read").text
    assert "could not be read" in page and "Sign in to Tradewell" in page


def test_settings_survive_simultaneous_reads_and_writes(client):
    with ThreadPoolExecutor(8) as pool:
        saves = [pool.submit(config.save_setting, f"name{rank}", "x" * 5000) for rank in range(40)]
        reads = [pool.submit(config.read_settings) for _ in range(200)]
        for task in saves + reads:
            task.result()
    assert {f"name{rank}" for rank in range(40)} <= config.read_settings().keys()


def test_the_settings_open_when_powens_is_down(client, fake_powens, monkeypatch):
    fake_powens()
    client.post("/coffre/settings/powens", data=KEYS)

    def down(*_, **__):
        raise httpx.ConnectError("offline")

    monkeypatch.setattr(powens.client, "request", down)
    page = client.get("/coffre/settings")
    assert page.status_code == 200 and "Powens does not answer" in page.text


def test_example_values_leave_with_the_second_real_day(client, base):
    first, second = add(client), add(client, name="Baltic")
    save(client, "2026-06-01", **{f"value_{first}": "100", f"value_{second}": "200"})
    base.execute("INSERT INTO entries (account_id, day, value, example) "
                 "VALUES (?, '2026-05-01', 90, 1), (?, '2026-05-01', 190, 1)", (first, second))
    base.commit()
    for path in ("", "/accounts", f"/accounts/{first}"):
        assert "invented examples" in client.get(f"/coffre{path}").text
    save(client, "2026-06-01", **{f"value_{first}": "101"})  # a correction, still one real day
    assert portfolio.has_examples(base)
    save(client, "2026-07-01", **{f"value_{first}": "102"})
    assert not portfolio.has_examples(base)
    assert [point["value"] for point in portfolio.history(base)] == [301, 302]


def test_a_real_value_replaces_the_example_of_the_same_day(client, base):
    account = add(client)
    base.execute("INSERT INTO entries (account_id, day, value, added, example) VALUES "
                 "(?, '2026-05-01', 90, 7, 1), (?, '2026-04-01', 80, 0, 1)", (account, account))
    base.commit()
    save(client, "2026-05-01", **{f"value_{account}": "95"})
    assert base.execute("SELECT added FROM entries WHERE NOT example").fetchone()[0] == 0
    assert "invented examples" in client.get("/coffre/accounts").text
    client.post("/coffre/examples/delete")
    assert "invented examples" not in client.get("/coffre/accounts").text
    assert [point["value"] for point in portfolio.history(base)] == [95]


def test_each_platform_leads_to_its_website(client, base):
    account = add(client, next_step="Ask for a refund")
    save(client, "2026-01-01", **{f"value_{account}": "10"})
    for path in ("/todo", "/accounts", "/update"):
        assert '<a class="site" href="https://example.com" target="_blank"' in client.get(
            f"/coffre{path}").text
    client.post("/coffre/todo", data={"label": "Turn on the e-mails", "platform": account})
    assert client.get("/coffre/todo").text.count('class="site"') == 2
    assert client.post("/coffre/todo", data={"label": "x", "platform": "99"}).status_code == 400
    client.post(f"/coffre/accounts/{account}", data=ACCOUNT | {"link": ""})
    assert 'class="site"' not in client.get("/coffre/todo").text


def test_tasks_and_next_steps_share_one_list(client, base):
    account = add(client, next_step="Ask for a refund", next_date="2026-01-02")
    client.post("/coffre/todo", data={"label": "Compare fees", "due": "2026-01-01"})
    client.post("/coffre/todo", data={"label": "Read <the> terms", "due": ""})
    left, done = portfolio.to_do(base, portfolio.accounts(base))
    assert [task["label"] for task in left] == [
        "Compare fees", "Ask for a refund", "Read <the> terms"]
    assert not done
    page = client.get("/coffre/todo").text
    assert "To check since 1 Jan 2026" in page and "Read &lt;the&gt; terms" in page
    assert "Ready since 2 Jan 2026" in page  # an account that is not being left
    client.post(f"/coffre/accounts/{account}/step/done", data={"step": "An older step"})
    assert portfolio.accounts(base)[0]["next_step"] == "Ask for a refund"
    client.post(f"/coffre/accounts/{account}/step/done", data={"step": "Ask for a refund"})
    client.post(f"/coffre/todo/{left[0]['id']}/done")
    left, done = portfolio.to_do(base, portfolio.accounts(base))
    assert [task["label"] for task in left] == ["Read <the> terms"]
    assert {task["label"] for task in done} == {"Compare fees", "Ask for a refund"}
    refund = next(task for task in done if task["account"])
    client.post(f"/coffre/todo/{refund['id']}/done")  # to do again
    assert len(portfolio.to_do(base, portfolio.accounts(base))[0]) == 2
    client.post(f"/coffre/todo/{refund['id']}/delete")
    assert len(portfolio.to_do(base, portfolio.accounts(base))[0]) == 1
    assert client.post("/coffre/todo", data={"label": " "}).status_code == 400
    assert client.post("/coffre/todo", data={"label": "x", "due": "soon"}).status_code == 400


def test_details_of_a_task(client, base):
    def known():
        left, done = portfolio.to_do(base, portfolio.accounts(base))
        return {task["label"]: task["details"] for task in left + done}

    account = add(client, next_step="Ask for a refund")
    client.post("/coffre/todo", data={"label": "Compare fees"})
    assert known() == {"Ask for a refund": None, "Compare fees": None}
    task_id, = base.execute("SELECT id FROM tasks").fetchone()
    client.post(f"/coffre/todo/{task_id}/details", data={"notes": "Two <b>banks</b>"})
    client.post(f"/coffre/accounts/{account}/step/details", data={
        "stage": "Message sent", "upcoming": " Read the answer "})
    page = client.get("/coffre/todo").text
    assert ">Read the answer<" in page and f'/coffre/accounts/{account}#todo"' in page
    assert "textarea" not in page  # the list only shows the tasks
    page = client.get(f"/coffre/accounts/{account}").text
    assert '<dd>Message sent' in page and "Compare fees" not in page  # a task without platform
    client.post(f"/coffre/accounts/{account}/step/done", data={"step": "Ask for a refund"})
    assert known()["Ask for a refund"]["stage"] == "Message sent"  # kept once done
    client.post(f"/coffre/todo/{task_id}/details", data={"notes": " "})
    assert known()["Compare fees"] is None
    assert client.post("/coffre/todo/99/details", data={"notes": "x"}).status_code == 404
    client.post(f"/coffre/accounts/{account}/delete")
    assert not base.execute("SELECT * FROM details").fetchall()


def test_the_day_to_check_comes_first(client, base):
    account = add(client, next_step="Leave", next_date="2099-08-31")
    client.post("/coffre/todo", data={"label": "Compare fees", "due": "2099-06-01"})
    assert "After 31 Aug 2099" in client.get("/coffre/todo").text
    client.post(f"/coffre/accounts/{account}/step/details", data={"check_on": "2099-01-05"})
    left, _ = portfolio.to_do(base, portfolio.accounts(base))
    assert [task["label"] for task in left] == ["Leave", "Compare fees"]
    page = client.get("/coffre/todo").text
    assert "Check on 5 Jan 2099" in page and "After 31 Aug 2099" not in page
    assert portfolio.accounts(base)[0]["next_date"] == "2099-08-31"  # the availability is the same
    client.post(f"/coffre/todo/{left[1]['id']}/details", data={"check_on": "2099-01-01"})
    assert "Check on 1 Jan 2099" in client.get("/coffre/todo").text
    client.post(f"/coffre/accounts/{account}/step/details")
    assert not base.execute("SELECT * FROM details").fetchall()


def test_details_leave_with_the_step(client, base):
    account = add(client, next_step="Ask for a refund")
    client.post(f"/coffre/accounts/{account}/step/details", data={"stage": "Message sent"})
    client.post(f"/coffre/accounts/{account}", data=ACCOUNT | {"next_step": ""})
    assert not base.execute("SELECT * FROM details").fetchall()


def test_referrals_have_their_own_page(client, base):
    account = add(client)
    assert "No referral yet" in client.get("/coffre/referrals").text
    client.post(f"/coffre/referrals/{account}", data={
        "referral": "https://example.com/?ref=abc", "referral_mine": "€25",
        "referral_friend": "€10", "referral_terms": "€500 in 30 days"})
    page = client.get("/coffre/referrals").text
    for text in ('data-copy="https://example.com/?ref=abc"', "€25", "€10", "€500 in 30 days"):
        assert text in page
    client.post(f"/coffre/accounts/{account}", data=ACCOUNT | {"name": "Renamed"})
    assert 'value="https://example.com/?ref=abc"' in client.get(
        f"/coffre/referrals/{account}").text


def test_a_missing_referral_link_says_where_to_find_it(client, base):
    account = add(client)
    client.post(f"/coffre/referrals/{account}", data={"referral_friend": "1%"})
    assert "Link to add" in client.get("/coffre/referrals").text
    page = {"referral_page": "https://example.com/me"}
    client.post(f"/coffre/referrals/{account}", data=page | {"referral_friend": "1%"})
    assert 'href="https://example.com/me"' in client.get("/coffre/referrals").text
    client.post(f"/coffre/referrals/{account}", data=page)  # only advised: there is no link to find
    assert "Find my link" not in client.get("/coffre/referrals").text
    assert client.post(f"/coffre/referrals/{account}", data={
        "referral_page": "javascript:alert(1)"}).status_code == 400


def test_referrals_follow_the_chosen_order(client, base):
    for name, rank in (("Alpha", ""), ("Beta", "10"), ("Gamma", "2")):
        client.post(f"/coffre/referrals/{add(client, name=name)}", data={
            "referral": "code", "referral_rank": rank})
    page = client.get("/coffre/referrals").text
    assert page.index(">Gamma<") < page.index(">Beta<") < page.index(">Alpha<")
    account = base.execute("SELECT id FROM accounts").fetchone()["id"]
    assert client.post(f"/coffre/referrals/{account}", data={
        "referral_rank": "first"}).status_code == 400


def test_a_referral_can_be_a_code_and_is_never_a_link(client, base):
    account = add(client)
    client.post(f"/coffre/referrals/{account}", data={"referral": "javascript:alert(1)"})
    page = client.get("/coffre/referrals").text
    assert 'data-copy="javascript:alert(1)"' in page
    assert 'href="javascript' not in page


def test_an_older_database_receives_the_referral_columns(client, base):
    add(client)
    base.execute("ALTER TABLE accounts DROP COLUMN referral_terms")
    base.commit()
    database.initialise()
    assert base.execute("SELECT referral_terms FROM accounts").fetchone()["referral_terms"] == ""
