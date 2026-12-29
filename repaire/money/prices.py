"""Prices in euros of shares and funds, from the public website of Lang & Schwarz.

The site needs no key, but this is not a documented service: it may change without notice.
"""

from datetime import datetime

import httpx

from .. import config

ADDRESS = "https://www.ls-tc.de/_rpc/json"
client = httpx.Client(timeout=20, headers={"User-Agent": "Mozilla/5.0"}, verify=config.TLS)


def ask(path: str, **fields):
    response = client.get(ADDRESS + path, params=fields | {"localeId": 2})
    response.raise_for_status()
    return response.json()


def latest(isin: str) -> tuple[str, float] | None:
    """The last known price and its day; nothing when the site does not know or answer."""
    try:
        found = ask("/.lstc/instrument/search/main", q=isin)
        instrument = next(line["instrumentId"] for line in found if line.get("isin") == isin)
        series = ask("/instrument/chart/dataForInstrument", instrumentId=instrument, marketId=1,
                     quotetype="mid", series="intraday,history")["series"]
        moment, price = max(tuple(point) for name in ("history", "intraday")
                            for point in (series.get(name) or {}).get("data") or [])
        return datetime.fromtimestamp(moment / 1000).date().isoformat(), float(price)
    except (httpx.HTTPError, ValueError, KeyError, TypeError, AttributeError, StopIteration):
        return None
