"""Copy the balances read by Powens to the accounts they are linked to."""

import logging
import sqlite3
import threading
from contextlib import closing
from datetime import date

from .. import database as db
from . import portfolio, powens

TRIES, PAUSE = 5, 60  # when Windows starts, the network may come a little later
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


def money_added(database: sqlite3.Connection, link: dict, category: str, bank: dict) -> float:
    """What was paid in since the last entry, which must not count as a gain.

    On the first reading, the value typed before was an estimate: the difference is a correction.
    In cash, everything that moves is money paid in or spent. Elsewhere Powens lists the transfers,
    by day: one made on the day of the last entry, after it, is missed.
    """
    before = database.execute(
        "SELECT day, value FROM entries WHERE account_id = ? AND day < ? ORDER BY day DESC LIMIT 1",
        (link["account_id"], bank["day"])).fetchone()
    if before is None:
        return 0
    if link["since"] in (None, bank["day"]) or category == "cash":
        return round(bank["balance"] - before["value"], 2)
    return powens.transfers(bank["id"], before["day"], bank["day"])


def copy(database: sqlite3.Connection, connected: list[dict]) -> int:
    """Save the balances of the linked accounts, and say how many were saved.

    A balance older than the last entry is left out.
    """
    linked = links(database)
    found = {account["id"]: account for account in portfolio.accounts(database)}
    ready = []
    for bank in (account for one in connected for account in one["accounts"]):
        if bank["id"] not in linked or bank["balance"] is None or bank["currency"] != "EUR":
            continue
        own = found[linked[bank["id"]]["account_id"]]
        if bank["day"] and bank["day"] >= (own["updated_on"] or ""):
            ready.append((bank, own["id"], money_added(
                database, linked[bank["id"]], own["category"], bank)))
    for bank, account_id, added in ready:  # written at once: the bank answers slowly
        portfolio.save_entry(
            database, account_id, date.fromisoformat(bank["day"]), bank["balance"], added)
        database.execute("UPDATE bank_links SET since = coalesce(since, ?) WHERE bank_account = ?",
                         (bank["day"], bank["id"]))
    portfolio.drop_examples(database)
    return len(ready)


def copy_when_online() -> None:
    for _ in range(TRIES):
        try:
            with closing(db.connect()) as database, database:
                if links(database):
                    copy(database, powens.connections())
            return
        except powens.PowensError:
            if stopping.wait(PAUSE):
                return
        except sqlite3.Error:
            logging.exception("The bank balances were not saved")
            return


def start() -> None:
    """Copy what Powens read since the last time, without keeping the app from starting."""
    stopping.clear()
    if powens.saved():
        threading.Thread(target=copy_when_online, daemon=True).start()
