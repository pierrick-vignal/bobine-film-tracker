"""Pages and actions of the savings and investments tracker."""

import re
import secrets
import sqlite3
from base64 import b64encode
from contextlib import closing
from datetime import date
from typing import Annotated
from urllib.parse import urlsplit

from fastapi import APIRouter, Depends, Form, HTTPException, Request
from fastapi.responses import FileResponse, RedirectResponse
from starlette.datastructures import FormData

from .. import accounts, config
from ..database import Database, connect
from ..web import logo_file, templates
from . import banks, emojis, portfolio, powens
from .charts import flow, line_chart, tree_map

router = APIRouter(prefix=config.MONEY_PATH)

SAME_NAME = ("Another account already has this name. Go back to add a detail, such as "
             "“Northbank savings”.")


def page(request: Request, name: str, section: str = "", **context):
    return templates.TemplateResponse(request, f"money/{name}.html", context | {
        "section": section, "categories": portfolio.categories(), "statuses": portfolio.STATUSES,
        "availability": portfolio.AVAILABLE,
        "today": date.today().isoformat(),
    })


def back_to(path: str) -> RedirectResponse:
    return RedirectResponse(router.prefix + path, status_code=303)


def existing_account(database: Database, account_id: int) -> dict:
    for account in portfolio.accounts(database):
        if account["id"] == account_id:
            return account
    raise HTTPException(404, "This account does not exist.")


ExistingAccount = Annotated[dict, Depends(existing_account)]


def number(text: str, label: str) -> float | None:
    try:
        return portfolio.read_number(text)
    except ValueError:
        raise HTTPException(400, f"{label}: “{text}” is not a number. Go back to fix it.") from None


def past_day(text: str) -> date:
    try:
        day = date.fromisoformat(text)
    except ValueError:
        raise HTTPException(400, "This date is not valid.") from None
    if day > date.today():
        raise HTTPException(400, "The date cannot be in the future.")
    if day.year < 1970:
        raise HTTPException(400, "Type the year with four digits, such as 2026.")
    return day


def any_day(text: str) -> str | None:
    try:
        return date.fromisoformat(text).isoformat() if text else None
    except ValueError:
        raise HTTPException(400, "This date is not valid.") from None


def monthly_amount(text: str) -> float | None:
    amount = number(text, "Added each month")
    if amount is not None and amount < 0:
        raise HTTPException(400, "The amount added each month cannot be negative.")
    return amount


def check_link(text: str) -> None:
    if text and not text.startswith(("https://", "http://")):
        raise HTTPException(400, "The link must start with https://")


async def account_form(request: Request) -> dict:
    """Check the form that creates or edits an account."""
    form = await request.form()
    owner = config.owner()
    text = {name: str(form.get(name, "" if owner or name != "status" else "core")).strip()
            for name in (
        "name", "category", "status", "link", "target", "next_step", "next_date", "notes")}
    if not text["name"]:
        raise HTTPException(400, "An account needs a name.")
    if text["category"] not in portfolio.categories() or text["status"] not in portfolio.STATUSES:
        raise HTTPException(400, "Choose a category and a status from the lists.")
    check_link(text["link"])
    rate = number(str(form.get("rate", "")), "Yearly rate")
    if rate is not None and not -100 <= rate <= 100:
        raise HTTPException(400, "The yearly rate must be a percentage, such as 11.5.")
    return text | {
        "next_date": any_day(text["next_date"]), "rate": rate,
        "monthly": monthly_amount(str(form.get("monthly", ""))),
        "minimum": number(str(form.get("minimum", "")), "Smallest investment"),
    }


AccountForm = Annotated[dict, Depends(account_form)]


async def read_form(request: Request) -> FormData:
    """Lets the routes that save values run outside the event loop, which a write could block."""
    return await request.form()


ValuesForm = Annotated[FormData, Depends(read_form)]


@router.get("")
def home(request: Request, database: Database):
    found = portfolio.accounts(database)
    points = portfolio.history(database)
    lines = portfolio.month_lines(database)
    month = portfolio.month(lines, found)
    return page(request, "home", "home", totals=portfolio.totals(found), points=points,
                yearly=portfolio.yearly_return(database), chart=line_chart(points),
                examples=portfolio.has_examples(database), month=month, flow=flow(month),
                income=portfolio.INCOME, colors=portfolio.COLORS, themes=emojis.themes(),
                sections=list(dict.fromkeys(
                    [portfolio.INCOME, *(line["section"] for line in lines)])),
                maps=[way | {"groups": tree_map(way["groups"])}
                      for way in portfolio.splits(found)])


@router.get("/logos/{name}")
def show_logo(name: str):
    folder = config.data_dir() / "logos"
    if name not in {path.name for path in folder.glob("*.png")}:
        raise HTTPException(404, "This logo does not exist.")
    return FileResponse(folder / name, headers={"Cache-Control": "private, max-age=86400"})


def flow_line(section: Annotated[str, Form()] = "", label: Annotated[str, Form()] = "",
              amount: Annotated[str, Form()] = "", color: Annotated[str, Form()] = "",
              emoji: Annotated[str, Form()] = "") -> tuple[str, str, float, str, str]:
    section, label, emoji = section.strip(), label.strip(), emoji.strip()
    value = number(amount, label or "Amount")
    if not section or not label or not value or value < 0:
        raise HTTPException(400, "A line needs a section, a name and a positive amount.")
    if color and not re.fullmatch("#[0-9a-f]{6}", color):
        raise HTTPException(400, "This color is not valid. Type it like #338ced.")
    # Some emojis are made of many characters, but none has a letter.
    if len(emoji) > 16 or any(character.isalpha() for character in emoji):
        raise HTTPException(400, "Type a single emoji, or leave it empty.")
    if section.lower() == portfolio.INCOME.lower():
        section = portfolio.INCOME
    return section, label, value, color, emoji


FlowLine = Annotated[tuple, Depends(flow_line)]


@router.post("/cash-flow")
def add_line(database: Database, line: FlowLine):
    database.execute("""INSERT INTO month_lines (section, label, amount, color, emoji)
                        VALUES (?, ?, ?, ?, ?)""", line)
    return back_to("#cash-flow")


@router.post("/cash-flow/{line_id}")
def edit_line(database: Database, line_id: int, line: FlowLine):
    # A line that changes section goes last, so that the sections keep their order and colors.
    database.execute(
        """UPDATE month_lines SET id = CASE section WHEN ?1 THEN id
               ELSE (SELECT max(id) + 1 FROM month_lines) END,
               section = ?1, label = ?2, amount = ?3, color = ?4, emoji = ?5 WHERE id = ?6""",
        (*line, line_id))
    return back_to("#cash-flow")


@router.post("/cash-flow/{line_id}/delete")
def delete_line(database: Database, line_id: int):
    database.execute("DELETE FROM month_lines WHERE id = ?", (line_id,))
    return back_to("#cash-flow")


@router.post("/accounts/{account_id}/monthly")
def edit_monthly(database: Database, account: ExistingAccount,
                 amount: Annotated[str, Form()] = ""):
    database.execute("UPDATE accounts SET monthly = ? WHERE id = ?",
                     (monthly_amount(amount), account["id"]))
    return back_to("#cash-flow")


@router.post("/examples/delete")
def delete_examples(database: Database):
    database.execute("DELETE FROM entries WHERE example")
    return back_to("")


@router.get("/todo")
def show_tasks(request: Request, database: Database):
    left, done = portfolio.to_do(database, portfolio.accounts(database))
    return page(request, "todo", "todo", left=left, done=done)


@router.post("/todo")
def add_task(database: Database, label: Annotated[str, Form()] = "",
             due: Annotated[str, Form()] = "", platform: Annotated[str, Form()] = ""):
    """The pages only show the tasks: an assistant or a script adds, describes and deletes them."""
    if not label.strip():
        raise HTTPException(400, "Write what there is to do.")
    known = {str(account["id"]): account["id"] for account in portfolio.accounts(database)}
    if platform and platform not in known:
        raise HTTPException(400, "Choose a platform from the list.")
    database.execute("INSERT INTO tasks (label, due, account_id) VALUES (?, ?, ?)",
                     (label.strip(), any_day(due), known.get(platform)))
    return back_to("/todo")


def details_form(stage: Annotated[str, Form()] = "", upcoming: Annotated[str, Form()] = "",
                 notes: Annotated[str, Form()] = "", check_on: Annotated[str, Form()] = "") -> dict:
    return {"stage": stage.strip(), "upcoming": upcoming.strip(), "notes": notes.strip(),
            "check_on": any_day(check_on)}


DetailsForm = Annotated[dict, Depends(details_form)]


def save_details(database: Database, details: dict, task: int | None = None,
                 account: int | None = None) -> None:
    """Where a task or a next step stands. Nothing is kept once everything is empty."""
    owner = {"task": task, "account": account}
    database.execute("DELETE FROM details WHERE task_id = :task OR account_id = :account", owner)
    if any(details.values()):
        database.execute(
            """INSERT INTO details (task_id, account_id, stage, upcoming, notes, check_on)
               VALUES (:task, :account, :stage, :upcoming, :notes, :check_on)""", owner | details)


@router.post("/todo/{task_id}/details")
def describe_task(database: Database, task_id: int, details: DetailsForm):
    changed = database.execute("UPDATE tasks SET due = ? WHERE id = ?",
                               (details["check_on"], task_id))
    if not changed.rowcount:
        raise HTTPException(404, "This task does not exist.")
    save_details(database, details | {"check_on": None}, task=task_id)
    return back_to("/todo")


@router.post("/accounts/{account_id}/step/details")
def describe_step(database: Database, account: ExistingAccount, details: DetailsForm):
    save_details(database, details, account=account["id"])
    return back_to("/todo")


@router.post("/todo/{task_id}/done")
def finish_task(database: Database, task_id: int):
    """Done, or to do again."""
    database.execute("UPDATE tasks SET done_on = iif(done_on IS NULL, ?, NULL) WHERE id = ?",
                     (date.today().isoformat(), task_id))
    return back_to("/todo")


@router.post("/todo/{task_id}/delete")
def delete_task(database: Database, task_id: int):
    database.execute("DELETE FROM tasks WHERE id = ?", (task_id,))
    return back_to("/todo")


@router.post("/accounts/{account_id}/step/done")
def finish_step(database: Database, account: ExistingAccount,
                step: Annotated[str, Form()] = ""):
    """The account waits for its next step, and the finished one stays in the list."""
    if step and step == account["next_step"]:  # another page may have changed it
        task = database.execute(
            "INSERT INTO tasks (label, due, done_on, account_id) VALUES (?, ?, ?, ?)",
            (account["next_step"], account["next_date"], date.today().isoformat(), account["id"]))
        database.execute("UPDATE details SET task_id = ?, account_id = NULL WHERE account_id = ?",
                         (task.lastrowid, account["id"]))
        database.execute("UPDATE accounts SET next_step = '', next_date = NULL WHERE id = ?",
                         (account["id"],))
    return back_to("/todo")


@router.get("/accounts")
def show_accounts(request: Request, database: Database):
    found = sorted(portfolio.accounts(database), key=lambda account: -(account["value"] or 0))
    return page(request, "accounts", "accounts", totals=portfolio.totals(found), found=found,
                examples=portfolio.has_examples(database))


@router.get("/accounts/new")
def new_account(request: Request):
    return page(request, "new", "accounts", account=(
        {"category": "p2p", "status": "testing"} if config.owner() else {"category": "stocks"}))


@router.post("/accounts")
def add_account(database: Database, values: AccountForm, form: ValuesForm):
    value = number(str(form.get("value", "")), "Value")
    names = ", ".join(values)
    marks = ", ".join(f":{name}" for name in values)
    try:
        added = database.execute(f"INSERT INTO accounts ({names}) VALUES ({marks})", values)
    except sqlite3.IntegrityError:
        raise HTTPException(400, SAME_NAME) from None
    if value is not None:
        portfolio.save_entry(database, added.lastrowid, date.today(), value, None)
        if not config.owner():  # show the drawing at once, with the button for the next account
            return back_to("")
    return back_to(f"/accounts/{added.lastrowid}")


@router.get("/accounts/{account_id}")
def show_account(request: Request, database: Database, account: ExistingAccount):
    points = portfolio.history(database, account["id"])
    entries = database.execute(
        "SELECT * FROM entries WHERE account_id = ? ORDER BY day DESC", (account["id"],)).fetchall()
    left, _ = portfolio.to_do(database, [account])
    return page(request, "account", "accounts", account=account, chart=line_chart(points),
                tasks=[task for task in left if task["account"]],
                entries=entries, yearly=portfolio.yearly_return(database, account["id"]),
                shares=banks.held(database, account["id"]),
                examples=any(entry["example"] for entry in entries))


@router.post("/accounts/{account_id}")
def edit_account(database: Database, account: ExistingAccount, values: AccountForm):
    changes = ", ".join(f"{name} = :{name}" for name in values)
    try:
        database.execute(f"UPDATE accounts SET {changes} WHERE id = :id",
                         values | {"id": account["id"]})
    except sqlite3.IntegrityError:
        raise HTTPException(400, SAME_NAME) from None
    if not values["next_step"]:
        database.execute("DELETE FROM details WHERE account_id = ?", (account["id"],))
    return back_to(f"/accounts/{account['id']}")


@router.post("/accounts/{account_id}/delete")
def delete_account(database: Database, account: ExistingAccount):
    database.execute("DELETE FROM accounts WHERE id = ?", (account["id"],))
    return back_to("/accounts")


@router.post("/accounts/{account_id}/entries/delete")
def delete_entry(database: Database, account: ExistingAccount, day: Annotated[str, Form()]):
    database.execute("DELETE FROM entries WHERE account_id = ? AND day = ?", (account["id"], day))
    return back_to(f"/accounts/{account['id']}")


REFERRAL = ("referral", "referral_mine", "referral_friend", "referral_terms", "referral_page")


# The recommended setup: an emoji, a title, why, and the categories of the platforms that it takes.
SETUP = (
    ("📈", "PEA and CTO",
     "Two accounts for stocks and ETFs: the PEA for its lower tax after five years, the CTO for "
     "everything that a PEA cannot hold.", ("stocks",)),
    ("🏦", "A classic bank",
     "Optional: the account and the card that come with your broker can be enough.",
     ("cash", "savings")),
    ("🤝", "Peer-to-peer lending",
     "Loans that can pay more than savings, with a real risk of loss. Several platforms, so "
     "that no single one weighs too much.", ("p2p",)),
    ("✨", "Others", "", ("retirement", "property")),
)


def referrals(database: sqlite3.Connection) -> list[dict]:
    return sorted(
        (account for account in portfolio.accounts(database)
         if any(account[name] for name in (*REFERRAL, "referral_rank"))),
        key=lambda account: (account["referral_rank"] is None, account["referral_rank"] or 0,
                             account["name"].lower()))


def shared_referrals() -> list[dict]:
    """The referrals of the owner for the others: nothing about their money or their notes."""
    with accounts.using(config.OWNER), closing(connect()) as connection:
        found = []
        for account in referrals(connection):
            picture = logo_file(account["name"])
            site = urlsplit(account["link"])
            found.append({name: account[name] for name in (
                "name", "category", "referral", "referral_friend")} | {
                # To join without a link of mine: only the home page, the link can be a private one.
                "site": f"https://{site.hostname}" if site.hostname else "",
                "picture": picture and "data:image/png;base64,"
                                       + b64encode(picture.read_bytes()).decode()})
        return found


@router.get("/referrals")
def show_referrals(request: Request, database: Database):
    """The recommended setup, with what each platform gives and the link to join it."""
    found = referrals(database) if config.owner() else shared_referrals()
    setup = [(emoji, title, text, [one for one in found if one["category"] in kinds])
             for emoji, title, text, kinds in SETUP]
    # The bank is part of the setup even without a referral for it.
    setup = [step for step in setup if step[3] or step[1] == "A classic bank"]
    known = {account["id"] for account in found} if config.owner() else ()
    return page(request, "referrals", "referrals", found=found, setup=setup, others=sorted(
        (account for account in portfolio.accounts(database) if account["id"] not in known),
        key=lambda account: account["name"].lower()) if config.owner() else [])


@router.get("/referrals/{account_id}")
def show_referral(request: Request, account: ExistingAccount):
    return page(request, "referral", "referrals", account=account)


@router.post("/referrals/{account_id}")
def edit_referral(database: Database, account: ExistingAccount, form: ValuesForm):
    values = {name: str(form.get(name, "")).strip() for name in REFERRAL}
    check_link(values["referral_page"])
    rank = str(form.get("referral_rank", "")).strip()
    if rank and not (rank.isdecimal() and len(rank) < 4):
        raise HTTPException(400, "The place in the list must be a whole number, such as 1.")
    values["referral_rank"] = int(rank) if rank else None
    changes = ", ".join(f"{name} = :{name}" for name in values)
    database.execute(f"UPDATE accounts SET {changes} WHERE id = :id",
                     values | {"id": account["id"]})
    return back_to("/referrals")


@router.get("/update")
def show_update(request: Request, database: Database):
    found = [account for account in portfolio.accounts(database)
             if account["status"] != "idea" or account["value"] is not None]
    linked = powens.saved() and banks.links(database)
    if not config.owner():
        return page(request, "update", "update", linked=linked, groups=[("", "", found)])
    return page(request, "update", "update", linked=linked, groups=[
        (title, detail if powens.available() else "Typed by hand.",
         [account for account in found if account["category"] in categories])
        for title, detail, categories in portfolio.SOURCES])


def save_values(database: Database, found: list[dict], form: FormData) -> None:
    """Save the accounts that were filled in; the others keep their last value."""
    day = past_day(str(form.get("day", "")))
    for account in found:
        value, added = (
            number(str(form.get(f"{name}_{account['id']}", "")), account["name"])
            for name in ("value", "added"))
        if value is not None:
            if added is None and account["updated_on"]:  # what was added on its own is no gain
                added = portfolio.estimate(account, day)[1] or None
            portfolio.save_entry(database, account["id"], day, value, added)
        elif added is not None:
            raise HTTPException(
                400, f"{account['name']}: also give its new value. Go back to fix it.")
    portfolio.drop_examples(database)


@router.post("/update")
def update(database: Database, form: ValuesForm):
    save_values(database, portfolio.accounts(database), form)
    return back_to("")


@router.post("/accounts/{account_id}/entries")
def add_entry(database: Database, account: ExistingAccount, form: ValuesForm):
    save_values(database, [account], form)
    return back_to(f"/accounts/{account['id']}")


def banks_available() -> None:
    if not powens.available():
        raise HTTPException(404, "The banks cannot be connected here.")


BANKS = [Depends(banks_available)]
SETTINGS_MESSAGES = {
    "keys": "Keys accepted. You can now connect a bank.",
    "bank": "Bank connected. Its accounts appear below.",
    "linked": "Links saved. The linked accounts now follow the bank.",
    "read": "The banks were read again, and the linked accounts are up to date.",
    "kept": "Powens refused to read a bank again: look at the dates below. "
            "To refresh an old one, sign in to it again.",
    "unread": "A bank could not be read. What it is waiting for is written below.",
    "forgotten": "The connections and the token are deleted.",
    "stopped": "The connection was stopped before the end. Nothing was changed.",
    "failed": "Powens had a problem and the bank is not connected. Try again later.",
    "state": "This answer does not match the last request. Start the connection again.",
}


def settings_page(request: Request, message: str = "", error: str = "", **context):
    saved = powens.saved()
    connected = []
    if saved:
        try:
            connected = powens.connections()
        except powens.PowensError as problem:
            error = error or str(problem)
    return page(request, "settings", "settings", message=message, error=error, saved=saved,
                bank_access=powens.available(),
                banks=connected, callback=str(request.url_for("powens_callback")), **context)


@router.get("/settings")
def settings(request: Request, database: Database, message: str = ""):
    return settings_page(
        request, SETTINGS_MESSAGES.get(message, ""), links=banks.links(database),
        found=sorted(portfolio.accounts(database), key=lambda account: account["name"].lower()))


@router.post("/settings/links", dependencies=BANKS)
def save_links(request: Request, database: Database, form: ValuesForm):
    """Choose which account receives the balance of each bank account, then copy the balances."""
    known = {str(account["id"]): account["id"] for account in portfolio.accounts(database)}
    chosen = {}
    for name, value in form.items():
        bank = name.removeprefix("bank_")
        if bank.isdecimal():
            if value and value not in known:
                raise HTTPException(400, "Choose an account from the list.")
            chosen[int(bank)] = known.get(str(value))
    used = [account for account in chosen.values() if account is not None]
    if len(used) != len(set(used)):
        raise HTTPException(400, "Two bank accounts cannot fill the same account.")
    try:
        connected = powens.connections()
        banks.link(database, chosen)
        banks.copy(database, connected)
    except powens.PowensError as problem:
        raise HTTPException(502, str(problem)) from None
    return back_to("/settings?message=linked")


@router.post("/settings/powens/read", dependencies=BANKS)
def read_banks(database: Database):
    """Read the banks again now, then copy the balances."""
    try:
        accepted = powens.sync()
        connected = powens.connections()
        banks.copy(database, connected)
        banks.follow_prices(database)
    except powens.PowensError as problem:
        raise HTTPException(502, str(problem)) from None
    message = ("unread" if any(bank["needs"] for bank in connected)
               else "read" if accepted else "kept")
    return back_to(f"/settings?message={message}")


@router.post("/settings/powens", dependencies=BANKS)
def save_powens_keys(request: Request, domain: Annotated[str, Form()] = "",
                     client_id: Annotated[str, Form()] = "",
                     client_secret: Annotated[str, Form()] = ""):
    try:
        powens.save_keys(domain, client_id, client_secret)
    except powens.PowensError as problem:
        return settings_page(request, error=str(problem), domain=domain, client_id=client_id)
    return back_to("/settings?message=keys")


@router.post("/settings/powens/connect", dependencies=BANKS)
def connect_bank(request: Request, connection: Annotated[int | None, Form()] = None,
                 savings: Annotated[bool, Form()] = False):
    if not powens.saved():
        return back_to("/settings")
    state = secrets.token_urlsafe(16)
    try:
        address = powens.webview(
            str(request.url_for("powens_callback")), state, connection, savings)
    except powens.PowensError as problem:
        return settings_page(request, error=str(problem))
    answer = RedirectResponse(address, status_code=303)
    answer.set_cookie("powens_state", state, max_age=3600, httponly=True, samesite="lax",
                      path=router.prefix)
    return answer


@router.get("/powens")
def powens_callback(request: Request, state: str = "", error: str = ""):
    """Powens sends the browser back here once the bank is connected."""
    expected = request.cookies.get("powens_state", "")
    known = bool(expected) and secrets.compare_digest(state.encode(), expected.encode())
    message = ("state" if not known else "bank" if not error
               else "stopped" if error in ("access_denied", "tos_declined") else "failed")
    answer = back_to(f"/settings?message={message}")
    answer.delete_cookie("powens_state", path=router.prefix)
    return answer


@router.post("/settings/powens/forget", dependencies=BANKS)
def forget_powens(request: Request, database: Database):
    try:
        powens.forget()
    except powens.PowensError as problem:
        return settings_page(request, error=str(problem))
    database.execute("DELETE FROM bank_links")
    database.execute("DELETE FROM holdings")
    return back_to("/settings?message=forgotten")
