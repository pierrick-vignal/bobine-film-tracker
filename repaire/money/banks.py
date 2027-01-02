"""Copy the balances read by Powens to the accounts they are linked to.

Some banks are only read when the user signs in. Between two readings, the shares keep their number
and follow the price of the day.
"""

import logging
import sqlite3
import threading
from contextlib import closing
from datetime import date

from .. import accounts, config
from .. import database as db
from . import portfolio, powens, prices

EVERY, RETRY = 6 * 3600, 300  # seconds; when Windows starts, the network may come later
LIKELY = (0.7, 1.4)  # a price that moves more than this is a split or a mistake
stopping = threading.Event()


def links(database: sqlite3.Connection) -> dict[int, dict]:
    """The links by bank account."""
    return {row["bank_account"]: dict(row) for row in database.execute("SELECT * FROM bank_links")}


def link(database: sqlite3.Connection, chosen: dict[int, int | None]) -> None:
    """Link each bank account to an account, or to none. A link that stays keeps its history."""
    known = links(database)
    changed = {bank: account for bank, account in chosen.items()
               if known.get(bank, {}).get("account_id") != account}
    for bank, account in changed.items():
        database.execute("DELETE FROM bank_links WHERE bank_account = ? OR account_id = ?",
                         (bank, account))
    for bank, account in changed.items():
        if account is not None:
            database.execute(
                "INSERT INTO bank_links (bank_account, account_id) VALUES (?, ?)", (bank, account))


def held(database: sqlite3.Connection, account_id: int) -> list[dict]:
    """The shares of an account that is linked, the largest first."""
    return [dict(row) for row in database.execute(
        """SELECT holdings.*, quantity * price AS value, read_at FROM holdings
           JOIN bank_links USING (account_id) WHERE account_id = ? ORDER BY value DESC""",
        (account_id,))]


def money_added(database: sqlite3.Connection, link: dict, category: str,
                bank: dict) -> float | None:
    """What was paid in since the last reading, which must not count as a gain.

    On the first reading, the value typed before was an estimate: the difference is a correction.
    In cash, everything that moves is money paid in or spent. Elsewhere Powens lists the transfers,
    by day: one made on the day of the last reading, after it, is missed.
    """
    before = database.execute(
        "SELECT value FROM entries WHERE account_id = ? AND day < ? ORDER BY day DESC LIMIT 1",
        (link["account_id"], bank["day"])).fetchone()
    if before is None:
        return 0
    if link["since"] in (None, bank["day"]) or category == "cash":
        return round(bank["balance"] - before["value"], 2)
    last = link["read_at"][:10]
    if last == bank["day"]:
        return None  # already counted by the first reading of the day
    typed, = database.execute(
        "SELECT total(added) FROM entries WHERE account_id = ? AND day > ? AND day < ?",
        (link["account_id"], last, bank["day"])).fetchone()
    return round(powens.transfers(bank["id"], last, bank["day"]) - typed, 2)


def copy(database: sqlite3.Connection, connected: list[dict]) -> None:
    """Save the new balances of the linked accounts, and their shares.

    A balance older than the last entry is left out.
    """
    linked = links(database)
    found = {account["id"]: account for account in portfolio.accounts(database)}
    ready = []
    for bank in (account for one in connected for account in one["accounts"]):
        if bank["id"] not in linked or bank["balance"] is None or bank["currency"] != "EUR":
            continue
        link = linked[bank["id"]]
        own = found[link["account_id"]]
        if bank["day"] and bank["read_at"] != link["read_at"] and (
                bank["day"] >= (own["updated_on"] or "")):
            ready.append((bank, own["id"], money_added(database, link, own["category"], bank),
                          powens.holdings(bank["id"]) if own["category"] == "stocks" else []))
    for bank, account_id, added, shares in ready:  # written at once: the bank answers slowly
        portfolio.save_entry(
            database, account_id, date.fromisoformat(bank["day"]), bank["balance"], added)
        database.execute(
            "UPDATE bank_links SET since = coalesce(since, ?), read_at = ? WHERE bank_account = ?",
            (bank["day"], bank["read_at"], bank["id"]))
        database.execute("DELETE FROM holdings WHERE account_id = ?", (account_id,))
        database.executemany(
            """INSERT OR REPLACE INTO holdings
               VALUES (:account_id, :isin, :label, :quantity, :price)""",
            [share | {"account_id": account_id} for share in shares])
    portfolio.drop_examples(database)


def follow_prices(database: sqlite3.Connection) -> None:
    """Give the accounts that hold shares their value at the last price.

    A share without a likely new price keeps the one it had.
    """
    updates = []
    for account in portfolio.accounts(database):
        shares, days = held(database, account["id"]), []
        for share in shares:
            day, price = prices.latest(share["isin"]) or ("", 0)
            if day and LIKELY[0] < price / share["price"] < LIKELY[1]:
                share["price"] = price
                days.append(day)
        if days and max(days) >= account["updated_on"]:
            updates.append((account["id"], max(days), shares))
    for account_id, day, shares in updates:
        value = round(sum(share["quantity"] * share["price"] for share in shares), 2)
        portfolio.save_entry(database, account_id, date.fromisoformat(day), value, None)
        database.executemany(
            "UPDATE holdings SET price = :price WHERE account_id = :account_id AND isin = :isin",
            shares)


def refresh() -> bool:
    """Copy what Powens read since the last time, then follow the prices. False to try again."""
    try:
        with closing(db.connect()) as database:
            if not links(database):
                return True
            if powens.saved():  # without it, the shares still follow their price
                with database:
                    copy(database, powens.connections())
            with database:
                follow_prices(database)
        return True
    except powens.PowensError:
        return False
    except sqlite3.Error:
        logging.exception("The bank balances were not saved")
        return False


def refresh_everyone() -> bool:
    """Online, each person has their own banks. False to try again."""
    if not config.online():
        return refresh()
    done = []
    for account_id in accounts.everyone():
        with accounts.using(account_id):
            done.append(refresh())
    return all(done)


def keep_fresh() -> None:
    while not stopping.wait(EVERY if refresh_everyone() else RETRY):
        pass


def start() -> None:
    """Keep the linked accounts up to date, without keeping the app from starting."""
    stopping.clear()
    threading.Thread(target=keep_fresh, daemon=True).start()
