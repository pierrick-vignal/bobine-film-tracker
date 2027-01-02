"""Accounts of the online version: a name, a password and a data folder for each person.

On one's own computer there is no account: REPAIRE_HOST is not set and nothing here is used.

Command line, for a forgotten password: python -m repaire.accounts <name>
"""

import hashlib
import os
import secrets
import sqlite3
import sys
import time
from collections.abc import Iterator
from contextlib import closing, contextmanager
from typing import Annotated

from fastapi import APIRouter, Form, HTTPException, Request
from fastapi.responses import RedirectResponse

from . import config
from . import database as db
from .web import templates

COOKIE = "session"
SESSION_SECONDS = 365 * 24 * 3600
SHORTEST_PASSWORD = 8
ATTEMPTS, WAIT_SECONDS = 10, 15 * 60

# AUTOINCREMENT: the folder of a removed account never goes to a new one.
SCHEMA = """
CREATE TABLE IF NOT EXISTS accounts (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL UNIQUE COLLATE NOCASE,
    password TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS sessions (
    token TEXT PRIMARY KEY,
    account_id INTEGER NOT NULL REFERENCES accounts (id) ON DELETE CASCADE,
    expires_at REAL NOT NULL
);
"""

router = APIRouter()
# shortcut: forgotten when the server restarts, store them if strangers ever insist.
failures: dict[int, list[float]] = {}


@contextmanager
def connect() -> Iterator[sqlite3.Connection]:
    with closing(sqlite3.connect(config.root_dir() / "accounts.db", timeout=30)) as connection:
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA foreign_keys = ON")
        connection.executescript(SCHEMA)
        with connection:
            yield connection


@contextmanager
def using(account_id: int | str) -> Iterator[None]:
    """Read and write the data of this account only."""
    token = config.account_dir.set(config.root_dir() / "users" / str(account_id))
    try:
        yield
    finally:
        config.account_dir.reset(token)


def everyone() -> list[int]:
    with connect() as connection:
        return [row["id"] for row in connection.execute("SELECT id FROM accounts")]


def hashed(password: str, salt: str) -> str:
    key = hashlib.scrypt(password.encode(), salt=bytes.fromhex(salt), n=2**14, r=8, p=5)
    return f"{salt}${key.hex()}"


def create(name: str, password: str) -> int:
    with connect() as connection:
        account_id = connection.execute(
            "INSERT INTO accounts (name, password) VALUES (?, ?)",
            (name, hashed(password, secrets.token_hex(16)))).lastrowid
        with using(account_id):  # inside the transaction: no account without its database
            db.initialise()
    return account_id


def check(name: str, password: str) -> int | None:
    """The account with this name and password. Too many wrong passwords block it for a while."""
    with connect() as connection:
        account = connection.execute("SELECT * FROM accounts WHERE name = ?", (name,)).fetchone()
    if account is None:
        return None
    recent = [moment for moment in failures.get(account["id"], [])
              if time.time() - moment < WAIT_SECONDS]
    if len(recent) >= ATTEMPTS:
        raise HTTPException(429, "Too many wrong passwords. Try again in 15 minutes.")
    # Counted before the slow check, so that simultaneous attempts are counted too.
    failures[account["id"]] = [*recent, time.time()]
    salt = account["password"].split("$")[0]
    if not secrets.compare_digest(hashed(password, salt), account["password"]):
        return None
    failures.pop(account["id"], None)
    return account["id"]


def fingerprint(token: str) -> str:
    """What is stored: a stolen copy of the database opens no session."""
    return hashlib.sha256(token.encode()).hexdigest()


def signed_in(token: str | None) -> sqlite3.Row | None:
    if not token:
        return None
    with connect() as connection:
        return connection.execute(
            """SELECT a.id, a.name FROM sessions s JOIN accounts a ON a.id = s.account_id
               WHERE s.token = ? AND s.expires_at > ?""",
            (fingerprint(token), time.time())).fetchone()


def open_session(account_id: int, to: str = config.FILMS_PATH) -> RedirectResponse:
    token = secrets.token_urlsafe(32)
    with connect() as connection:
        connection.execute("DELETE FROM sessions WHERE expires_at < ?", (time.time(),))
        connection.execute("INSERT INTO sessions VALUES (?, ?, ?)",
                           (fingerprint(token), account_id, time.time() + SESSION_SECONDS))
    response = RedirectResponse(to, status_code=303)
    response.set_cookie(COOKIE, token, max_age=SESSION_SECONDS, secure=True, httponly=True,
                        samesite="lax")
    return response


def form(request: Request, error: str = "", status: int = 200, **context):
    return templates.TemplateResponse(
        request, "account.html", status_code=status, context={
            "error": error, "name": "", "invite": "", "to": config.FILMS_PATH} | context)


def app_path(to: str) -> str:
    """The app to open once signed in. Any other address is ignored: it could be another website."""
    money = to == config.MONEY_PATH or to.startswith(f"{config.MONEY_PATH}/")
    return config.MONEY_PATH if money else config.FILMS_PATH


def is_invited(invite: str) -> bool:
    expected = os.environ.get("REPAIRE_INVITE", "")
    return bool(expected) and secrets.compare_digest(invite.encode(), expected.encode())


@router.get("/login")
def show_login(request: Request, to: str = ""):
    return form(request, to=app_path(to))


@router.post("/login")
def login(request: Request, name: Annotated[str, Form()] = "",
          password: Annotated[str, Form()] = "", to: Annotated[str, Form()] = ""):
    name, to = name.strip(), app_path(to)
    try:
        account_id = check(name, password)
    except HTTPException as problem:
        return form(request, problem.detail, problem.status_code, name=name, to=to)
    if account_id is None:
        return form(request, "Wrong name or password.", 401, name=name, to=to)
    return open_session(account_id, to)


@router.get("/join")
def show_join(request: Request, invite: str = "", to: str = ""):
    if not is_invited(invite):
        raise HTTPException(403, "This invitation link is not valid. Ask for a new one.")
    return form(request, invite=invite, to=app_path(to))


@router.post("/join")
def join(request: Request, invite: Annotated[str, Form()] = "", name: Annotated[str, Form()] = "",
         password: Annotated[str, Form()] = "", to: Annotated[str, Form()] = ""):
    if not is_invited(invite):
        raise HTTPException(403, "This invitation link is not valid. Ask for a new one.")
    name, error = name.strip(), ""
    if not 1 <= len(name) <= 30:
        error = "Choose a name of 1 to 30 characters."
    elif len(password) < SHORTEST_PASSWORD:
        error = f"Choose a password of at least {SHORTEST_PASSWORD} characters."
    if not error:
        try:
            return open_session(create(name, password), app_path(to))
        except sqlite3.IntegrityError:
            error = "This name is taken. Choose another one."
    return form(request, error, 400, name=name, invite=invite, to=app_path(to))


@router.post("/logout")
def logout(request: Request, to: Annotated[str, Form()] = ""):
    with connect() as connection:
        connection.execute("DELETE FROM sessions WHERE token = ?",
                           (fingerprint(request.cookies.get(COOKIE, "")),))
    response = RedirectResponse(f"/login?to={app_path(to)}", status_code=303)
    response.delete_cookie(COOKIE)
    response.headers["Clear-Site-Data"] = '"cache"'  # the Back button must not show the amounts
    return response


def reset_password(name: str) -> str | None:
    """Give a new password and close every session. None when nobody has this name."""
    password = secrets.token_urlsafe(9)
    with connect() as connection:
        changed = connection.execute("UPDATE accounts SET password = ? WHERE name = ?",
                                     (hashed(password, secrets.token_hex(16)), name)).rowcount
        connection.execute(
            "DELETE FROM sessions WHERE account_id = (SELECT id FROM accounts WHERE name = ?)",
            (name,))
    return password if changed else None


if __name__ == "__main__":
    print(reset_password(sys.argv[1]) or "Nobody has this name.")
