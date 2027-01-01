"""Pages and actions of the film and series tracker."""

import random
import sqlite3
from calendar import Calendar
from datetime import date, timedelta
from pathlib import Path
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, Form, HTTPException, Request
from fastapi.responses import RedirectResponse

from .. import config
from ..database import Database, copy_outside
from ..web import templates
from . import availability, enrichment, filters, library, recommendations, stats, tmdb

router = APIRouter(prefix=config.FILMS_PATH)
templates.env.globals["kind_name"] = filters.name_of


def read_filters(request: Request) -> filters.Filters:
    return filters.Filters.from_query(request.query_params)


SearchFilters = Annotated[filters.Filters, Depends(read_filters)]


def page(request: Request, name: str, section: str = "", **context):
    return templates.TemplateResponse(request, f"films/{name}.html", context | {
        "section": section,
        "options": filters,
        "has_key": bool(config.tmdb_key()),
        "progress": enrichment.progress(),
    })


def back_to(path: str) -> RedirectResponse:
    return RedirectResponse(router.prefix + path, status_code=303)


def existing_title(database: Database, title_id: int) -> sqlite3.Row:
    title = library.get_title(database, title_id)
    if title is None:
        raise HTTPException(404, "This title is not in your library.")
    return title


ExistingTitle = Annotated[sqlite3.Row, Depends(existing_title)]


def complete(database: Database, titles: list[dict]) -> list[dict]:
    """My rating and status, plus an estimate for what I have not rated."""
    return recommendations.add_estimates(database, library.add_my_data(database, titles))


def offered(database: Database, titles: list[dict]) -> list[dict]:
    """The same, without the titles I am not interested in."""
    return [title for title in complete(database, titles) if title["status"] != "dismissed"]


@router.get("")
def home(request: Request, database: Database):
    new, releases, error = [], [], ""
    if config.tmdb_key():
        try:
            new = offered(database, tmdb.new_releases(tmdb.trending()[:40]))[:8]
            releases = offered(database, tmdb.releases())
        except tmdb.TmdbError as problem:
            error = str(problem)
    return page(
        request, "home", "home", error=error, new=new, releases=releases,
        suggestions=recommendations.suggest(database)[:20],
        missing=recommendations.missing_ratings(database),
        recent=library.recent_watches(database),
        calendar=library.next_releases(database),
    )


@router.get("/library")
def show_library(request: Request, database: Database, criteria: SearchFilters):
    rows, total = library.search_library(database, criteria)
    return page(
        request, "library", "library", rows=rows, total=total, criteria=criteria,
        sorts=filters.LIBRARY_SORTS, more=criteria.page * library.PAGE_SIZE < total,
    )


@router.get("/watchlist")
def show_watchlist(request: Request, database: Database, criteria: SearchFilters):
    rows, total = library.search_library(database, criteria, planned=True)
    recommendations.add_estimates(database, rows)
    return page(
        request, "watchlist", "watchlist", rows=rows, total=total, criteria=criteria,
        more=criteria.page * library.PAGE_SIZE < total,
    )


@router.get("/surprise")
def surprise(database: Database, criteria: SearchFilters):
    """A random title of the watchlist, among those available on streaming."""
    criteria.page = 1
    rows, _ = library.search_library(database, criteria, planned=True, page_size=-1)
    random.shuffle(rows)
    try:
        for first in range(0, len(rows), 20):
            found = availability.only_streaming(database, rows[first:first + 20])
            if found:
                return back_to(f"/title/{found[0]['id']}")
    except tmdb.TmdbError as problem:
        raise HTTPException(502, str(problem)) from None
    raise HTTPException(404, "No title of your watchlist is on streaming with these filters.")


@router.get("/statistics")
def show_statistics(request: Request, database: Database):
    return page(request, "statistics", "statistics", stats=stats.statistics(database))


@router.get("/explore")
def explore(request: Request, database: Database, criteria: SearchFilters):
    rows, more, error = [], False, ""
    try:
        if criteria.sort == "estimate" and not criteria.text:
            rows, more = best_for_me(database, criteria)
        else:
            if criteria.text:
                rows = tmdb.search(criteria)
            else:
                known = criteria.sort in filters.CATALOGUE_SORTS and criteria.sort != "trending"
                rows, more = (tmdb.discover if known else tmdb.trends)(criteria)
            rows = [title for title in complete(database, rows) if criteria.accepts_for_me(title)]
            if criteria.streaming:
                rows = availability.only_streaming(database, rows)
    except tmdb.TmdbError as problem:
        error = str(problem)
    about_me = criteria.sort == "estimate" or any(criteria.limits("estimate"))
    return page(request, "explore", "explore", rows=rows, more=more, error=error,
                criteria=criteria, sorts=filters.CATALOGUE_SORTS,
                missing=recommendations.missing_ratings(database) if about_me else 0)


def best_for_me(database: Database, criteria: filters.Filters) -> tuple[list[dict], bool]:
    """Recommendations by estimated rating, and whether there is a next page."""
    rows = sorted(
        (title for title in recommendations.recommend(database)
         if criteria.accepts(title) and criteria.accepts_for_me(title)),
        key=lambda title: title["expected"], reverse=not criteria.ascending)
    start, end = (criteria.page - 1) * library.PAGE_SIZE, criteria.page * library.PAGE_SIZE
    if criteria.streaming:  # look up only as many titles as this page needs
        found: list[dict] = []
        for first in range(0, len(rows), library.PAGE_SIZE):
            found += availability.only_streaming(database, rows[first:first + library.PAGE_SIZE])
            if len(found) > end:
                break
        rows = found
    return rows[start:end], len(rows) > end


def find_or_fetch(database: Database, media_type: str, tmdb_id: int) -> int:
    """Our id for a TMDB title. Its details are stored the first time."""
    row = database.execute(
        "SELECT id, details_updated_at FROM titles WHERE media_type = ? AND tmdb_id = ?",
        (media_type, tmdb_id),
    ).fetchone()
    if row and row["details_updated_at"]:
        return row["id"]
    try:
        fields, episodes, related = tmdb.details(media_type, tmdb_id)
    except tmdb.TmdbError as problem:
        if row:  # already in the library: its details can wait
            return row["id"]
        raise HTTPException(502, str(problem)) from None
    title_id = library.save_title(database, fields)
    library.save_details(database, title_id, fields, episodes, related)
    return title_id


@router.get("/tmdb/{media_type}/{tmdb_id}")
def open_from_tmdb(media_type: Literal["movie", "show"], tmdb_id: int, database: Database):
    return back_to(f"/title/{find_or_fetch(database, media_type, tmdb_id)}")


@router.post("/mark")
def mark(database: Database, media_type: Annotated[Literal["movie", "show"], Form()],
         tmdb_id: Annotated[int, Form()],
         action: Annotated[Literal["seen", "planned", "dismissed"], Form()]) -> dict:
    """Buttons on the posters: switch a mark and return the new state."""
    title_id = find_or_fetch(database, media_type, tmdb_id)
    toggle = {"seen": library.toggle_seen, "planned": library.toggle_watchlist,
              "dismissed": library.toggle_dismissed}[action]
    toggle(database, title_id)
    title = library.get_title(database, title_id)
    return {"id": title_id, "seen": title["status"] == "seen",
            "planned": bool(title["planned_at"]), "dismissed": title["status"] == "dismissed",
            "rating": title["rating"],
            "seasons": len(library.aired_seasons(database, title_id))}


@router.get("/title/{title_id}")
def show_title(request: Request, database: Database, title: ExistingTitle):
    related = [dict(row) for row in database.execute(
        """SELECT c.* FROM related r JOIN candidates c USING (media_type, tmdb_id)
           WHERE r.title_id = ? AND c.poster_path IS NOT NULL ORDER BY r.position""",
        (title["id"],))]
    [title] = recommendations.add_estimates(database, [dict(title)])
    return page(request, "title", title=title, related=offered(database, related),
                seasons=library.seasons(database, title["id"]),
                aired=library.aired_seasons(database, title["id"]))


@router.post("/title/{title_id}/seen")
def set_seen(database: Database, title: ExistingTitle):
    library.toggle_seen(database, title["id"])
    return back_to(f"/title/{title['id']}")


@router.post("/title/{title_id}/seasons")
def set_seasons(database: Database, title: ExistingTitle,
                season: Annotated[list[int] | None, Form()] = None):
    library.set_seasons(database, title["id"], set(season or []))
    return back_to(f"/title/{title['id']}")


@router.post("/title/{title_id}/rating")
def set_rating(database: Database, title: ExistingTitle,
               rating: Annotated[int, Form(ge=1, le=10)]):
    library.rate(database, title["id"], rating)
    return back_to(f"/title/{title['id']}")


@router.post("/title/{title_id}/watchlist")
def set_watchlist(database: Database, title: ExistingTitle):
    library.toggle_watchlist(database, title["id"])
    return back_to(f"/title/{title['id']}")


@router.post("/title/{title_id}/dismissed")
def set_dismissed(database: Database, title: ExistingTitle):
    library.toggle_dismissed(database, title["id"])
    return back_to(f"/title/{title['id']}")


@router.get("/calendar")
def show_calendar(request: Request, database: Database):
    """Three month grids, starting with the current week."""
    today = date.today()
    by_day: dict[str, list[dict]] = {}
    months = []
    first = today.replace(day=1)
    for _ in range(3):
        weeks = Calendar().monthdatescalendar(first.year, first.month)
        months.append((first, [week for week in weeks if week[-1] >= today]))
        first = (first + timedelta(days=32)).replace(day=1)
    for row in library.upcoming(database, days=(first - today).days - 1):
        by_day.setdefault(row["day"], []).append(row)
    return page(request, "calendar", months=months, by_day=by_day, today=today,
                minimum=library.CALENDAR_MINIMUM)


def settings_page(request: Request, message: str = "", error: str = "", **context):
    folder = config.read_settings().get("backup_folder", "")
    return page(request, "settings", "settings", message=message, error=error,
                **({"backup_folder": folder} | context))


@router.get("/settings")
def settings(request: Request, message: str = ""):
    messages = {"key": "Key saved. Posters and descriptions are on their way.",
                "backup": "Backup saved in this folder."}
    return settings_page(request, messages.get(message, ""))


@router.post("/settings/key")
def save_key(request: Request, key: Annotated[str, Form()]):
    key = key.strip()
    try:
        if not key:
            raise tmdb.TmdbError("Paste your TMDB key before saving.")
        if not key.isascii():
            raise tmdb.TmdbError("TMDB refuses this key. Copy it again in full.")
        tmdb.request("/configuration", key=key)
    except tmdb.TmdbError as problem:
        return settings_page(request, error=str(problem))
    config.save_setting("tmdb_key", key)
    enrichment.start()
    return back_to("/settings?message=key")


@router.post("/settings/backup")
def save_backup_folder(request: Request, folder: Annotated[str, Form()] = ""):
    folder = folder.strip().strip('"')
    if folder and not Path(folder).is_dir():
        return settings_page(
            request, backup_folder=folder,
            error="This folder does not exist. Copy its full address from the file explorer.")
    try:
        copy_outside(folder)
    except (OSError, sqlite3.Error):
        return settings_page(request, backup_folder=folder,
                             error="Nothing can be written in this folder. Choose another one.")
    config.save_setting("backup_folder", folder)
    return back_to("/settings" + ("?message=backup" if folder else ""))


@router.get("/progress")
def progress() -> dict:
    return enrichment.progress()
