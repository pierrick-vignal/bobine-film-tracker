"""Accounts, their value over time, and the figures shown on the pages."""

import re
import sqlite3
from calendar import monthrange
from datetime import date, timedelta

from .. import config

# The keys of these lists are also the names of the colours in style.css.
CATEGORIES = {
    "stocks": "Stocks",
    "p2p": "P2P lending",
    "savings": "Savings accounts",
    "cash": "Cash",
    "retirement": "Employee savings",
    "property": "Property crowdfunding",
}
# Everyone but the owner gets a short version of the app: fewer kinds, fields and figures.
SIMPLE = {"stocks": "Investments", "savings": "Savings", "cash": "Cash"}
STATUSES = {"core": "In the plan", "testing": "Testing", "leaving": "Leaving", "idea": "Idea"}
AVAILABLE = {"today": "Today", "week": "This week", "year": "Within a year", "later": "Later",
             "condition": "On condition"}
USUALLY = {"cash": "today", "savings": "today", "stocks": "week", "p2p": "year",
           "property": "year", "retirement": "condition"}
YIELDS = {"low": "Up to 3%", "fair": "3 to 9%", "high": "9 to 13%", "top": "13% and more"}
LEAST_YIELD = {"top": 13, "high": 9, "fair": 3, "low": -100}
INCOME = "Income"
# How each kind of account gets its values.
SOURCES = [
    ("Bank and stocks", "Read from the banks linked in the settings, or typed by hand.",
     ("cash", "savings", "stocks")),
    ("Loans and property", "Typed by hand, about once a month.",
     ("p2p", "property")),
    ("Employee savings", "Typed by hand, once or twice a year.", ("retirement",)),
]

NUMBER = re.compile(r"-?\d{1,12}(\.\d+)?")
THOUSANDS = re.compile(r"-?[1-9]\d{0,2}([.,]\d{3})*")


def categories() -> dict[str, str]:
    return CATEGORIES if config.owner() else SIMPLE


def read_number(text: str) -> float | None:
    """Read an amount typed the French or the English way; empty gives None.

    A single separator followed by three digits marks the thousands when it can: 1,234 is 1234,
    but 0,125 and 1234,567 have decimals.
    """
    text = re.sub(r"[\s€%'’]", "", text).replace("−", "-").removeprefix("+")
    if not text:
        return None
    decimal = max(text.rfind(","), text.rfind("."))
    if decimal >= 0:
        whole, cents = re.sub("[,.]", "", text[:decimal]), text[decimal + 1:]
        grouped = len(cents) == 3 and THOUSANDS.fullmatch(text[:decimal])
        text = whole + cents if grouped else f"{whole or 0}.{cents}"
    if not NUMBER.fullmatch(text):
        raise ValueError(text)
    return float(text)


def months_after(start: date, until: date) -> list[date]:
    """The same day of each following month, or the last day of a shorter month."""
    found = []
    for index in range(start.month, start.month + (until.year - start.year + 1) * 12):
        year, month = start.year + index // 12, index % 12 + 1
        day = date(year, month, min(start.day, monthrange(year, month)[1]))
        if day > until:
            break
        found.append(day)
    return found


def estimate(account: dict, day: date) -> tuple[float, float]:
    """The likely value on a day after the last real one, and the money added by then.

    The yearly rate is compounded, and the monthly amount comes on the day of the last real value.
    """
    last = date.fromisoformat(account["updated_on"])
    if not account["grows"] or day <= last:
        return account["known"], 0

    def grown(amount: float, since: date) -> float:
        years = (day - since).days / 365.25
        return amount * (1 + (account["rate"] or 0) / 100) ** years if amount > 0 else amount

    monthly = 0 if account["status"] == "idea" else account["monthly"] or 0
    deposits = months_after(last, day) if monthly else []
    value = grown(account["known"], last) + sum(grown(monthly, since) for since in deposits)
    return round(value, 2), round(monthly * len(deposits), 2)


def accounts(database: sqlite3.Connection) -> list[dict]:
    """Every account with its value today, the money put in and the gain.

    "known" is the last real value. The accounts filled by a bank are never estimated.
    """
    entries: dict[int, list[sqlite3.Row]] = {}
    for entry in database.execute("SELECT * FROM entries ORDER BY day"):
        entries.setdefault(entry["account_id"], []).append(entry)
    linked = {row["account_id"] for row in database.execute("SELECT account_id FROM bank_links")}
    found, today = [], date.today()
    for row in database.execute("SELECT * FROM accounts"):
        own = entries.get(row["id"], [])
        account = dict(row) | {
            "available": available(dict(row)), "value": None, "put_in": None, "gain": None,
            "known": own[-1]["value"] if own else None, "planned": 0,
            "updated_on": own[-1]["day"] if own else None,
            "grows": bool(own and row["id"] not in linked and (
                row["rate"] or row["monthly"] and row["status"] != "idea")),
        }
        account["estimated"] = account["grows"] and account["updated_on"] < today.isoformat()
        if own:
            account["value"], account["planned"] = estimate(account, today)
            account["put_in"] = (own[0]["value"] + sum(entry["added"] for entry in own[1:])
                                 + account["planned"])
            if len(own) > 1 or account["estimated"]:
                account["gain"] = account["value"] - account["put_in"]
        account["income"] = (account["value"] or 0) * (row["rate"] or 0) / 100
        found.append(account)
    order = list(CATEGORIES)
    return sorted(found, key=lambda account: (
        order.index(account["category"]), -(account["value"] or 0), account["name"].lower()))


def totals(found: list[dict]) -> dict:
    held = [account for account in found if account["value"] is not None]
    value = sum(account["value"] for account in held)
    income = sum(account["income"] for account in held)
    return {
        "value": value, "accounts": sum(account["value"] != 0 for account in held),
        "tracked": len(found), "positive": sum(max(account["value"], 0) for account in held),
        "overdrawn": sum(min(account["value"], 0) for account in held),
        "gain": sum(account["gain"] or 0 for account in held), "income": income,
        "rate": income / value * 100 if value > 0 else 0,
        "updated_on": max((account["updated_on"] for account in held), default=None),
        "estimated": any(account["estimated"] for account in held),
        "monthly": sum(account["monthly"] or 0 for account in found if account["status"] != "idea"),
    }


def history(database: sqlite3.Connection, account_id: int | None = None) -> list[dict]:
    """Total value and money put in, for each day with an entry, then each month until today.

    Between two entries, an account keeps its last known value. After its last one, it is estimated.
    """
    found = {account["id"]: account for account in accounts(database)
             if account_id in (None, account["id"])}
    days: dict[str, list[sqlite3.Row]] = {}
    for entry in database.execute("SELECT * FROM entries ORDER BY day"):
        if entry["account_id"] in found:
            days.setdefault(entry["day"], []).append(entry)
    if any(account["estimated"] for account in found.values()):
        today = date.today()
        for day in (*months_after(date.fromisoformat(max(days)), today), today):
            days.setdefault(day.isoformat(), [])
    values: dict[int, float] = {}
    put_in: dict[int, float] = {}
    points = []
    for day in sorted(days):
        for entry in days[day]:
            own = entry["account_id"]
            put_in[own] = put_in[own] + entry["added"] if own in values else entry["value"]
            values[own] = entry["value"]
        now = [estimate(found[own], date.fromisoformat(day))
               if day > found[own]["updated_on"] else (values[own], 0) for own in values]
        points.append({
            "day": day, "value": round(sum(value for value, _ in now), 2),
            "put_in": round(sum(put_in.values()) + sum(planned for _, planned in now), 2)})
    return points


def yearly_return(database: sqlite3.Connection, account_id: int | None = None) -> float | None:
    """The steady yearly rate, compounded, that leads to the last known values.

    30% in three years is 9.1% a year, not 10%. The day of a deposit is unknown, so it counts
    from halfway between two entries. An account that is not updated any more stops at its last
    entry, or it would pull the rate down.
    """
    flows: list[tuple[date, float]] = []
    last: dict[int, tuple[date, float]] = {}
    for entry in database.execute(
            "SELECT * FROM entries WHERE ? IS NULL OR account_id = ? ORDER BY day",
            (account_id, account_id)):
        day = date.fromisoformat(entry["day"])
        before, held = last.get(entry["account_id"], (day, 0))
        flows.append((before + (day - before) / 2 if held else day,
                      entry["added"] if entry["account_id"] in last else entry["value"]))
        last[entry["account_id"]] = (day, entry["value"])
    put_in = sum(amount for _, amount in flows if amount > 0)
    if not put_in:
        return None
    if not any(value for _, value in last.values()) and all(amount >= 0 for _, amount in flows):
        return -100
    end = max(day for day, _ in last.values())
    dated = [((end - day).days / 365.25, amount)
             for day, amount in [*flows, *((day, -value) for day, value in last.values())]]
    # Money placed for less than three months on average: a few lucky weeks would be multiplied.
    if sum(years * amount for years, amount in dated) / put_in < 0.24:
        return None

    def excess(rate: float) -> float:
        return sum(amount * (1 + rate) ** years for years, amount in dated)

    low, high = -0.99, 10.0
    try:
        if excess(low) > 0 or excess(high) < 0:
            return None
    except OverflowError:  # entries centuries apart
        return None
    for _ in range(60):
        middle = (low + high) / 2
        low, high = (low, middle) if excess(middle) > 0 else (middle, high)
    return low * 100


def available(account: dict) -> str:
    """When the money could be back. An estimate for the loans, from their usual length."""
    far = (date.today() + timedelta(days=365)).isoformat()
    if account["status"] == "leaving" and (account["next_date"] or "") > far:
        return "later"
    return USUALLY[account["category"]]


def splits(found: list[dict]) -> list[dict]:
    """The same accounts grouped four ways, for the map of the home page."""
    held = [account for account in found if (account["value"] or 0) > 0]
    ways = [
        ("type", "Type", categories(), lambda account: account["category"]),
        ("when", "Availability", AVAILABLE, lambda account: account["available"]),
        ("yield", "Expected yield", YIELDS, lambda account: next(
            name for name, least in LEAST_YIELD.items() if (account["rate"] or 0) >= least)),
        ("plan", "Your plan", STATUSES, lambda account: account["status"]),
    ]
    if not config.owner():
        rated = any(account["rate"] is not None for account in held)
        ways = [way for way in ways if way[0] == "type" or way[0] == "yield" and rated]
    made = []
    for key, label, names, choose in ways:
        groups = [{"key": name, "label": title, "accounts": [
            account for account in held if choose(account) == name]}
            for name, title in names.items()]
        made.append({"key": key, "label": label, "groups": [
            group | {"value": sum(account["value"] for account in group["accounts"])}
            for group in groups if group["accounts"]]})
    return made if held else []


# Proposed for a line of the cash flow, next to a picker that gives all the others.
COLORS = {
    "Red": "#e5322d", "Orange": "#f5761a", "Amber": "#f5a816", "Yellow": "#fde047",
    "Lime": "#a3e635", "Green": "#22b455", "Teal": "#12a594", "Cyan": "#22d3ee",
    "Sky": "#7cc4ff", "Blue": "#338ced", "Navy": "#27408b", "Indigo": "#5b5bd6",
    "Violet": "#8e4ec6", "Magenta": "#d43fd4", "Pink": "#f472b6", "Rose": "#be185d",
    "Brown": "#8b5e3c", "Beige": "#dcc9a3", "White": "#ffffff", "Grey": "#8d949d",
    "Black": "#000000"}


def month_lines(database: sqlite3.Connection) -> list[dict]:
    return [dict(row) for row in database.execute("SELECT * FROM month_lines ORDER BY id")]


def month(lines: list[dict], found: list[dict]) -> dict:
    """Where the money of a typical month comes from and where it goes.

    The amounts invested are the ones planned on the accounts. "edit" is where to change a line.
    """
    income, spending = [], {}
    for line in lines:
        part = {"label": line["label"], "value": line["amount"], "section": line["section"],
                "color": line["color"], "emoji": line["emoji"],
                "edit": f"/cash-flow/{line['id']}"}
        (income if line["section"] == INCOME
         else spending.setdefault(line["section"], [])).append(part)
    invested = [{"label": account["name"], "value": account["monthly"], "section": "",
                 "edit": f"/accounts/{account['id']}/monthly"} for account in found
                if account["status"] != "idea" and (account["monthly"] or 0) > 0]
    comes, spent, put_aside = (
        sum(line["value"] for line in part)
        for part in (income, sum(spending.values(), []), invested))
    return {"income": income, "spending": spending, "invested": invested, "comes": comes,
            "spent": spent, "put_aside": put_aside, "left": round(comes - spent - put_aside, 2)}


def to_do(database: sqlite3.Connection, found: list[dict]) -> tuple[list[dict], list[dict]]:
    """What is left to do, the most urgent first, with the next step of each account. Then what
    is done, the latest first.

    "check" is the day to look at it again. "after" is the day from which the step of an account
    is possible, such as the end of its last loan. A step shows one date only: the day to check
    it comes first.
    """
    named = {account["id"]: account for account in found}
    known = database.execute("SELECT * FROM details").fetchall()
    of_tasks = {row["task_id"]: row for row in known}
    of_steps = {row["account_id"]: row for row in known}
    tasks = [dict(row) | {"account": named.get(row["account_id"]), "check": row["due"],
                          "details": of_tasks.get(row["id"])}
             for row in database.execute("SELECT * FROM tasks ORDER BY done_on DESC, id DESC")]
    steps = [{"id": None, "label": account["next_step"], "after": account["next_date"],
              "account": account, "details": of_steps.get(account["id"])}
             for account in found if account["next_step"]]
    for step in steps:
        step["check"] = step["details"]["check_on"] if step["details"] else None
        if step["check"]:
            step["after"] = None
    left = sorted([task for task in tasks if not task["done_on"]] + steps,
                  key=lambda task: task["check"] or task.get("after") or "9999")
    return left, [task for task in tasks if task["done_on"]]


def has_examples(database: sqlite3.Connection) -> bool:
    return database.execute("SELECT 1 FROM entries WHERE example").fetchone() is not None


def drop_examples(database: sqlite3.Connection) -> None:
    """Two days of real values are enough to draw the evolution without the invented ones."""
    days, = database.execute(
        "SELECT count(DISTINCT day) FROM entries WHERE NOT example").fetchone()
    if days > 1:
        database.execute("DELETE FROM entries WHERE example")


def save_entry(database: sqlite3.Connection, account_id: int, day: date, value: float,
               added: float | None) -> None:
    """A second entry on the same day corrects the first one."""
    database.execute(
        """INSERT INTO entries (account_id, day, value, added) VALUES (?1, ?2, ?3, coalesce(?4, 0))
           ON CONFLICT DO UPDATE SET value = ?3, added = coalesce(?4, iif(example, 0, added)),
                                     example = 0""",
        (account_id, day.isoformat(), value, added))
