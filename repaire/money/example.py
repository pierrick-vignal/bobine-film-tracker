"""Invented accounts, shown by the demo and to the visitors without an account.

Invented platforms, never real ones: this file is public.
"""

import random
import sqlite3
from contextlib import closing
from datetime import date, timedelta

from .. import accounts, config
from .. import database as db
from . import portfolio

# name, category, status, yearly rate, first value, paid in each month, next step, days left
ACCOUNTS = [
    ("Tradewell · World fund", "stocks", "core", 7, 3200, 250, "", None),
    ("Tradewell · Emerging markets", "stocks", "core", 7, 600, 60, "", None),
    ("Amber Loans", "p2p", "core", 11.5, 900, 50, "", None),
    ("Baltic Credit", "p2p", "core", 12, 700, 50, "", None),
    ("Northlend", "p2p", "core", 10.5, 500, 40, "", None),
    ("Harbour Notes", "p2p", "testing", 13, 100, 0, "Try a withdrawal", 25),
    ("Old Town Lending", "p2p", "leaving", 8.5, 1400, -45, "Take the money out", 210),
    ("Northbank · Savings", "savings", "core", 2.4, 3000, 40, "", None),
    ("Northbank · Current account", "cash", "core", 0, 1800, 0, "", None),
    ("Workplace Savings", "retirement", "core", 4.5, 1500, 80, "", None),
    ("Brick by Brick", "property", "leaving", 9, 800, 0, "Wait for the last repayment", 95),
    ("Solar shares", "property", "idea", None, None, None, "Read the terms", None),
]
MONTH = [
    ("Income", "Salary", 2100, "💼"), ("Income", "Private lessons", 180, "🎓"),
    ("Home", "Rent", 620, "🏠"), ("Home", "Electricity", 55, "⚡"), ("Home", "Insurance", 14, "🛡️"),
    ("Daily life", "Groceries", 260, "🛒"), ("Daily life", "Going out", 150, "🍕"),
    ("Transport", "Train pass", 42, "🚆"), ("Transport", "Bike repairs", 15, "🚲"),
    ("Subscriptions", "Phone", 12, "📱"), ("Subscriptions", "Music", 11, "🎵"),
]
TASKS = [("Compare the fees of the two brokers", 12), ("Set the emergency savings aside", None)]


def fill(connection: sqlite3.Connection, chance: random.Random) -> None:
    """Two years of monthly values, with livelier swings for the stocks."""
    today, months = date.today(), 24
    for name, category, status, rate, value, monthly, step, days in ACCOUNTS:
        account_id = connection.execute(
            """INSERT INTO accounts (name, category, status, rate, monthly, automatic, next_step,
                                     next_date) VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
            (name, category, status, rate, max(monthly or 0, 0), status == "core", step,
             (today + timedelta(days=days)).isoformat() if days else None)).lastrowid
        if value is None:
            continue
        for month in range(months + 1):
            day = today - timedelta(days=round((months - month) * 30.4))
            if month:
                swing = chance.gauss(0, 0.035) if category == "stocks" else 0
                value = value * (1 + rate / 1200 + swing) + monthly
            portfolio.save_entry(connection, account_id, day, round(value, 2), monthly)
    connection.executemany(
        "INSERT INTO month_lines (section, label, amount, emoji) VALUES (?, ?, ?, ?)", MONTH)
    connection.executemany("INSERT INTO tasks (label, due) VALUES (?, ?)", [
        (label, (today + timedelta(days=days)).isoformat() if days else None)
        for label, days in TASKS])


def show_to_guests() -> None:
    """Start the example again, so that its dates stay recent. Only ever in the guest folder."""
    with accounts.using(config.GUEST), closing(db.connect()) as connection, connection:
        for table in ("accounts", "month_lines", "tasks"):  # the other tables follow these
            connection.execute(f"DELETE FROM {table}")
        fill(connection, random.Random(4))
        connection.execute(  # the short version has three kinds, and no plan
            """UPDATE accounts SET status = 'core', category = CASE
               WHEN category IN ('savings', 'cash') THEN category
               WHEN category = 'retirement' THEN 'savings' ELSE 'stocks' END""")
