"""Run Bobine and Coffre on invented data: no TMDB key, no Trakt account, no network.

Titles, people, ratings, posters and accounts are all made up. The data lives in a
temporary folder, so a real one is never touched.

    uv run python scripts/demo.py

With --tmdb, the library holds well-known titles taken from TMDB instead, still
with random ratings. It needs a TMDB key, saved in the app or in TMDB_API_KEY.
"""

import os
import random
import sys
import tempfile
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from urllib.parse import quote

import uvicorn
from starlette.datastructures import QueryParams

sys.path.insert(0, str(Path(__file__).parent.parent))

from repaire import config, database  # noqa: E402
from repaire.films import library, tmdb  # noqa: E402
from repaire.films.filters import GENRES, Filters  # noqa: E402
from repaire.main import app  # noqa: E402
from repaire.money import portfolio  # noqa: E402

PORT = 8485
TODAY = date.today()

# kind: (first genre, titles). The first letter of each line picks film or show.
TITLES = {
    "science-fiction": """
        F The Quiet Orbit|F Salt Moon|F Eleven Minutes of Sun|F Parallax Hotel|F The Glass Tide
        F Last Bus to Titan|F Cold Relay|F A Map of Static|S Meridian Station|S The Long Signal
        S Halflight|S Sector Nine Radio|S Borrowed Gravity""",
    "drama": """
        F The Orchard Keeper's Son|F Winter Tenants|F Small Repairs|F What the River Kept
        F Letters to Room 12|F A Year of Mondays|S Harbour Lane|S The Understudy|S Good Bones
        S North Platform""",
    "crime": """
        F The Ninth Alibi|F Paper Harbour|F Two Keys|F The Ledger|F Dead Letter Street
        S Cold Harbour|S The Inspector of Small Things|S Blackthorn|S Night Shift at the Mint""",
    "comedy": """
        F My Cousin the Mayor|F Seven Weddings Too Many|F The Accidental Choir|F Plan C
        S Flat 4B|S The Worst Bakery in Town|S Office Hours|S Interns""",
    "horror": """
        F The Cellar Door Hums|F Don't Count the Stairs|F Wormwood|F The House Next to Nothing
        F Teeth of Winter|S Hollow Parish""",
    "adventure": """
        F The Cartographer's Daughter|F Kites Over Karst|F The Copper Road|F Storm Season
        S The Lantern Guild|S Islands of Rust""",
    "anime": """
        F The Paper Crane Express|F Fox Rain|F A Whale Above the City|S Ink and Thunder
        S Clockwork Shrine|S Sakura Delivery Service|S The Ninth Apprentice|S Moonlit Dojo""",
    "cartoon": """
        F Pebble and the Giant|F The Snail Who Raced|S Captain Marmalade|S Tiny Dragons""",
    "documentary": """
        F The Bridge Builders|F Deep Blue Archive|F Sand
        S Ordinary Machines|S A History of Bread""",
}
SECOND_GENRES = ["thriller", "mystery", "romance", "fantasy", "family", "action", "history"]
TASTE = {"science-fiction": 1.3, "crime": 0.9, "anime": 0.8, "documentary": 0.4, "drama": 0.1,
         "adventure": 0.0, "cartoon": -0.4, "comedy": -0.8, "horror": -1.7}
HUES = {"science-fiction": 225, "drama": 28, "crime": 350, "comedy": 45, "horror": 275,
        "adventure": 165, "anime": 325, "cartoon": 195, "documentary": 100}
FIRST_NAMES = ["Ada", "Bruno", "Carla", "Dario", "Edith", "Farid", "Greta", "Hugo", "Ines", "Jonas"]
LAST_NAMES = ["Abelow", "Brandt", "Corvo", "Dunmore", "Estrel", "Falk", "Grimaud", "Holt", "Ivers"]
REAL_TITLES = {  # search: number of titles drawn from its first results
    "type=film&sort=votes": 45, "type=series&sort=votes": 20, "type=series&sort=trending": 15,
    "type=anime&sort=votes": 30, "type=documentary&sort=votes": 5,
}
OVERVIEW = "An invented title from the demo library. {} is nowhere to be found in cinemas."

# name, category, status, yearly rate, first value, paid in each month, next step, days left
# Invented platforms, never real ones: this file is public.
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
    ("Income", "Salary", 2100), ("Income", "Private lessons", 180),
    ("Home", "Rent", 620), ("Home", "Electricity", 55), ("Home", "Insurance", 14),
    ("Daily life", "Groceries", 260), ("Daily life", "Going out", 150),
    ("Transport", "Train pass", 42), ("Transport", "Bike repairs", 15),
    ("Subscriptions", "Phone", 12), ("Subscriptions", "Music", 11),
]

TASKS = [
    ("Compare the fees of the two brokers", (TODAY + timedelta(days=12)).isoformat()),
    ("Set the emergency savings aside", None),
]
SITE_TASKS = [("Import the balances of the banks",), ("Choose a colour for the calendar",)]


def drawing(title: str, kind: str, chance: random.Random, wide: bool = False) -> str:
    """A flat landscape under a sun or a moon, as an SVG inside the address itself."""
    width, height = (1280, 720) if wide else (342, 513)
    hue = HUES[kind] + chance.randint(-14, 14)
    horizon = height * chance.uniform(0.5, 0.66)
    shapes = [f"<circle cx='{width * chance.uniform(0.25, 0.8):.0f}' "
              f"cy='{horizon * chance.uniform(0.35, 0.85):.0f}' "
              f"r='{height * chance.uniform(0.07, 0.17):.0f}' fill='hsl({hue + 40},85%,72%)'/>"]
    for layer in range(4):
        base = horizon + layer * (height - horizon) / 4
        points = [f"{width * step / 6:.0f},{base - height * chance.uniform(0, 0.11):.0f}"
                  for step in range(7)]
        shapes.append(f"<polygon points='0,{height} {' '.join(points)} {width},{height}' "
                      f"fill='hsl({hue},48%,{34 - layer * 7}%)'/>")
    lines, line = [], ""
    for word in "" if wide else title.replace("'", "’").split():
        if len(line) + len(word) > 11 and line:
            lines.append(line)
            line = ""
        line = f"{line} {word}".strip()
    for number, text in enumerate([*lines, line] if line else []):
        shapes.append(f"<text x='24' y='{54 + 38 * number}' fill='#fff' "
                      f"font-family='Georgia,serif' font-size='36' font-weight='700'>{text}</text>")
    svg = (f"<svg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 {width} {height}'>"
           f"<rect width='{width}' height='{height}' fill='hsl({hue - 12},45%,48%)'/>"
           f"{''.join(shapes)}</svg>")
    return "data:image/svg+xml," + quote(svg)


def invent_titles(chance: random.Random) -> list[dict]:
    people = [f"{first} {last}" for first in FIRST_NAMES for last in LAST_NAMES]
    chance.shuffle(people)
    directors, actors = people[:9], people[9:30]
    titles = []
    for kind, names in TITLES.items():
        for name in names.replace("\n", "|").split("|"):
            letter, _, title = name.strip().partition(" ")
            if not title:
                continue
            position = 1 if letter == "F" else 2
            genres = [GENRES[key] for key in (kind, chance.choice(SECOND_GENRES)) if key in GENRES]
            numbers = [genre[position] for genre in genres if genre[position]]
            numbers += {"anime": [16], "cartoon": [16], "documentary": [99]}.get(kind, [])
            year = chance.choice([*range(1994, TODAY.year), *[TODAY.year - 1] * 6])
            titles.append({
                "kind": kind,
                "media_type": "movie" if letter == "F" else "show",
                "tmdb_id": 9_000_000 + len(titles),
                "title": title, "original_title": title, "year": year,
                "overview": OVERVIEW.format(title),
                "poster_path": drawing(title, kind, chance),
                "backdrop_path": drawing(title, kind, chance, wide=True),
                "genre_ids": f",{','.join(map(str, dict.fromkeys(numbers)))},",
                "genres": ", ".join(genre[0] for genre in genres),
                "original_language": "ja" if kind == "anime" else "en",
                "is_anime": int(kind == "anime"),
                "directors": chance.choice(directors),
                "actors": ", ".join(chance.sample(actors, 4)),
                "runtime": chance.randint(84, 158) if letter == "F" else chance.randint(24, 58),
                "community_rating": round(chance.gauss(7.0, 0.7), 1),
                "community_votes": chance.randint(300, 20_000),
                "release_date": f"{year}-{chance.randint(1, 12):02d}-15",
                "popularity": chance.random(),
            })
    return titles


def invent_episodes(title: dict, chance: random.Random) -> list[dict]:
    seasons = chance.randint(1, 4)
    days = [(season, number, f"{title['year'] + season - 1}-03-{number:02d}")
            for season in range(1, seasons + 1) for number in range(1, 9)
            if title["year"] + season - 1 < TODAY.year]
    if chance.random() < 0.5:  # a new season is on its way
        start = TODAY + timedelta(days=chance.randint(0, 20))
        days += [(seasons + 1, number, (start + timedelta(weeks=number - 1)).isoformat())
                 for number in range(1, 7)]
    return [{"season": season, "number": number, "name": f"Chapter {number}", "air_date": day,
             "runtime": title["runtime"]} for season, number, day in days]


def add_history(connection, shelf: list[tuple[int, float]], chance: random.Random) -> None:
    """Rate two titles out of three, and plan some of the others."""
    moment = datetime.now(UTC)
    for title_id, expected in shelf:
        fate = chance.random()
        if fate < 0.66:
            moment -= timedelta(hours=chance.randint(20, 300))
            day = moment.strftime("%Y-%m-%dT%H:%M:%S.000Z")
            rating = min(max(round(expected + chance.gauss(0, 0.9)), 1), 10)
            connection.execute(
                "INSERT INTO watches (title_id, watched_at) VALUES (?, ?)", (title_id, day))
            connection.execute(
                "INSERT INTO ratings VALUES (?, -1, ?, ?)", (title_id, rating, day))
        elif fate < 0.8:
            library.toggle_watchlist(connection, title_id)


def fill_with_invented_titles(connection, titles: list[dict], chance: random.Random) -> None:
    fields = [name for name in titles[0] if name not in ("kind", "popularity")]
    shelf = []
    for title in titles:
        title_id = library.save_title(connection, {name: title[name] for name in fields})
        closest = sorted(
            (other for other in titles if other is not title),
            key=lambda other: (other["kind"] != title["kind"]) + chance.random() * 1.3)
        library.save_details(
            connection, title_id, {},
            invent_episodes(title, chance) if title["media_type"] == "show" else (), closest[:12])
        shelf.append((title_id, title["community_rating"] + TASTE[title["kind"]]))
    add_history(connection, shelf, chance)


def fill_from_tmdb(connection, chance: random.Random) -> None:
    """Draw popular titles of every kind, with their real details."""
    chosen = []
    for search, count in REAL_TITLES.items():
        found, _ = tmdb.discover(Filters.from_query(QueryParams(search)))
        chosen += chance.sample(found, min(count, len(found)))
    chosen = tmdb.unique(chosen)
    chance.shuffle(chosen)
    with ThreadPoolExecutor(6) as pool:
        details = list(pool.map(
            lambda title: tmdb.details(title["media_type"], title["tmdb_id"]), chosen))
    shelf = []
    for fields, episodes, related in details:
        title_id = library.save_title(connection, fields)
        library.save_details(connection, title_id, fields, episodes, related)
        shelf.append((title_id, fields["community_rating"] or 6))
    add_history(connection, shelf, chance)


def replace_tmdb(titles: list[dict]) -> None:
    """Answer catalogue pages from the invented titles instead of the network."""
    def matching(filters) -> list[dict]:
        return [dict(title) for title in titles if filters.accepts(title)
                and filters.text.lower() in title["title"].lower()]

    def discover(filters) -> tuple[list[dict], bool]:
        column = tmdb.CATALOGUE_SORTS.get(filters.sort, tmdb.CATALOGUE_SORTS["trending"])[1]
        return sorted(matching(filters), key=lambda title: title[column],
                      reverse=not filters.ascending), False

    tmdb.search, tmdb.discover = matching, discover
    tmdb.on_streaming = lambda found: [title["tmdb_id"] % 5 > 0 for title in found]
    popular = sorted(titles, key=lambda title: -title["popularity"])
    tmdb.trending = lambda: [dict(title) for title in popular[:24]]


def fill_accounts(connection, chance: random.Random) -> None:
    """Two years of monthly values, with livelier swings for the stocks."""
    months = 24
    for name, category, status, rate, value, monthly, step, days in ACCOUNTS:
        account_id = connection.execute(
            """INSERT INTO accounts (name, category, status, rate, monthly, automatic, next_step,
                                     next_date) VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
            (name, category, status, rate, max(monthly or 0, 0), status == "core", step,
             (TODAY + timedelta(days=days)).isoformat() if days else None)).lastrowid
        if value is None:
            continue
        for month in range(months + 1):
            day = TODAY - timedelta(days=round((months - month) * 30.4))
            if month:
                swing = chance.gauss(0, 0.035) if category == "stocks" else 0
                value = value * (1 + rate / 1200 + swing) + monthly
            portfolio.save_entry(connection, account_id, day, round(value, 2), monthly)
    connection.executemany(
        "INSERT INTO month_lines (section, label, amount) VALUES (?, ?, ?)", MONTH)
    connection.executemany("INSERT INTO tasks (label, due) VALUES (?, ?)", TASKS)
    connection.executemany("INSERT INTO tasks (label, site) VALUES (?, 1)", SITE_TASKS)


def main() -> None:
    chance = random.Random(4)
    real = "--tmdb" in sys.argv
    key = config.tmdb_key() if real else "demo"
    if not key:
        sys.exit("No TMDB key: save one in the settings page of the app first.")
    # Windows keeps the database file locked for a moment after the server stops.
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as folder:
        os.environ["REPAIRE_DATA"] = folder
        os.environ["TMDB_API_KEY"] = key
        database.initialise()
        with closing(database.connect()) as connection, connection:
            if real:
                fill_from_tmdb(connection, chance)
            else:
                titles = invent_titles(chance)
                chance.shuffle(titles)
                replace_tmdb(titles)
                fill_with_invented_titles(connection, titles, chance)
            fill_accounts(connection, chance)
        print(f"Demo: http://{config.HOST}:{PORT} (Ctrl+C to stop)")
        uvicorn.run(app, host=config.HOST, port=PORT, log_level="warning")


if __name__ == "__main__":
    main()
