"""Templates and their formatting helpers."""

from datetime import date, datetime

from fastapi.templating import Jinja2Templates

from . import config


def to_day(value: str) -> date:
    if "T" in value:  # stored in UTC, shown in local time
        return datetime.fromisoformat(value.replace("Z", "+00:00")).astimezone().date()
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


def image(path: str | None, size: str = "w342") -> str:
    if path and path.startswith("data:"):  # posters drawn by scripts/demo.py
        return path
    return f"https://image.tmdb.org/t/p/{size}{path}" if path else ""


templates = Jinja2Templates(directory=config.PACKAGE_DIR / "templates")
templates.env.filters.update(
    short_date=short_date, to_day=to_day, countdown=countdown, duration=duration, image=image,
    number=lambda value: f"{value or 0:,}", score=lambda value: f"{value:.1f}",
)
templates.env.globals.update(
    hub_name=config.HUB_NAME, films_name=config.FILMS_NAME, films_path=config.FILMS_PATH,
    money_name=config.MONEY_NAME,
)
