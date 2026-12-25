"""To-do lists: one about the site itself, on the hub, and one for the accounts, in Coffre."""

import sqlite3
from datetime import date
from typing import Annotated

from fastapi import APIRouter, Form, HTTPException, Request
from fastapi.responses import RedirectResponse

from .config import MONEY_PATH
from .database import Database
from .web import templates

router = APIRouter(prefix="/todo")


def any_day(text: str) -> str | None:
    try:
        return date.fromisoformat(text).isoformat() if text else None
    except ValueError:
        raise HTTPException(400, "This date is not valid.") from None


def add(database: sqlite3.Connection, label: str, due: str, site: bool) -> None:
    if not label.strip():
        raise HTTPException(400, "Write what there is to do.")
    database.execute("INSERT INTO tasks (label, due, site) VALUES (?, ?, ?)",
                     (label.strip(), any_day(due), site))


def read(database: sqlite3.Connection, site: bool) -> tuple[list[dict], list[dict]]:
    """What is left to do, the most urgent first. Then what is done, the latest first."""
    rows = [dict(row) for row in database.execute(
        "SELECT * FROM tasks WHERE site = ? ORDER BY done_on DESC, id DESC", (site,))]
    left = [task for task in rows if not task["done_on"]]
    return sorted(left, key=urgency), [task for task in rows if task["done_on"]]


def urgency(task: dict) -> str:
    return task["due"] or "9999"


def back_to_list(database: sqlite3.Connection, task_id: int) -> RedirectResponse:
    task = database.execute("SELECT site FROM tasks WHERE id = ?", (task_id,)).fetchone()
    if task is None:
        raise HTTPException(404, "This task does not exist any more.")
    return RedirectResponse("/todo" if task["site"] else f"{MONEY_PATH}/todo", status_code=303)


@router.get("")
def show_tasks(request: Request, database: Database):
    left, done = read(database, site=True)
    return templates.TemplateResponse(request, "todo.html", {
        "left": left, "done": done, "today": date.today().isoformat()})


@router.post("")
def add_task(database: Database, label: Annotated[str, Form()] = "",
             due: Annotated[str, Form()] = ""):
    add(database, label, due, site=True)
    return RedirectResponse("/todo", status_code=303)


@router.post("/{task_id}/done")
def finish_task(database: Database, task_id: int):
    """Done, or to do again."""
    database.execute("UPDATE tasks SET done_on = iif(done_on IS NULL, ?, NULL) WHERE id = ?",
                     (date.today().isoformat(), task_id))
    return back_to_list(database, task_id)


@router.post("/{task_id}/delete")
def delete_task(database: Database, task_id: int):
    answer = back_to_list(database, task_id)
    database.execute("DELETE FROM tasks WHERE id = ?", (task_id,))
    return answer
