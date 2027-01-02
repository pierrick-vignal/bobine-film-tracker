"""Templates and their formatting helpers."""

import re
import unicodedata
from datetime import date, datetime
from functools import lru_cache
from pathlib import Path

from fastapi.templating import Jinja2Templates

from . import config


def to_day(value: str) -> date:
    if "T" in value:  # stored in UTC, shown in local time
        moment = datetime.fromisoformat(value.replace("Z", "+00:00"))
        try:
            return moment.astimezone().date()
        except OSError:  # Windows has no local time before 1970
            return moment.date()
    return date.fromisoformat(value)


def short_date(value: str | None) -> str:
    if not value:
        return "No date"
    day = to_day(value)
    return f"{day.day} {day:%b %Y}"


def countdown(value: str) -> str:
    distance = (date.fromisoformat(value) - date.today()).days
    return ("Today", "Tomorrow")[distance] if distance in (0, 1) else f"In {distance} days"


def duration(minutes: int | None) -> str:
    if not minutes:
        return ""
    hours, rest = divmod(minutes, 60)
    return f"{hours}h {rest:02d}m" if hours else f"{rest} min"


def euros(value: float | None, signed: bool = False) -> str:
    if value is None:
        return "–"
    amount = round(value)
    sign = "−" if amount < 0 else "+" if signed and amount else ""
    return f"{sign}€{abs(amount):,}"


def image(path: str | None, size: str = "w342") -> str:
    if path and path.startswith("data:"):  # posters drawn by scripts/demo.py
        return path
    return f"https://image.tmdb.org/t/p/{size}{path}" if path else ""


def file_time(path: Path) -> int | None:
    return path.stat().st_mtime_ns if path.is_file() else None


# Online, a logo only changes with a restart, and a page asks for dozens of them.
known_time = lru_cache(maxsize=2000)(file_time)


def logo_time(path: Path) -> int | None:
    return known_time(path) if config.online() else file_time(path)


def logo_file(name: str) -> Path | None:
    """The logo of a platform, when data/logos holds one named after it.

    "Northbank · Savings" uses northbank.png. Logos belong to their owners, so none is published.
    """
    plain = unicodedata.normalize("NFKD", name.split(" · ")[0]).encode("ascii", "ignore").decode()
    slug = re.sub("[^a-z0-9]+", "-", plain.lower()).strip("-")
    path = config.data_dir() / "logos" / f"{slug}.png"
    return path if slug and logo_time(path) else None


def logo(name: str) -> str | None:
    """Its address. The time of the file is part of it: a new picture shows up at once."""
    path = logo_file(name)
    return path and f"{config.MONEY_PATH}/logos/{path.name}?v={logo_time(path)}"


templates = Jinja2Templates(directory=config.PACKAGE_DIR / "templates")
templates.env.filters.update(
    short_date=short_date, to_day=to_day, countdown=countdown, duration=duration, image=image,
    euros=euros, logo=logo, platform=lambda name: name.split(" · ")[0],
    number=lambda value: f"{value or 0:,}", score=lambda value: f"{value:.1f}",
)
templates.env.auto_reload = not config.online()  # no look at the disk for each template
templates.env.globals.update(
    hub_name=config.HUB_NAME, films_name=config.FILMS_NAME, films_path=config.FILMS_PATH,
    money_name=config.MONEY_NAME, money_path=config.MONEY_PATH, online=config.online,
    guest=config.guest, owner=config.owner,
    # Part of the address of the style and of the script: a browser never keeps the former ones.
    version=max(path.stat().st_mtime_ns for path in (config.PACKAGE_DIR / "static").glob("*.*")),
)
