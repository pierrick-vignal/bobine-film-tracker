"""Copy the Bobine library into a new file, without anything from Coffre.

Only the tables of the films schema are copied, into a file that never held the others.

    uv run python scripts/films_only.py <repaire.db> <new file>
"""

import sqlite3
import sys
from contextlib import closing
from pathlib import Path

FILMS = Path(__file__).parent.parent / "repaire" / "films"


def copy_films(source: Path, target: Path) -> dict[str, int]:
    """Return how many rows each table received."""
    if target.exists():
        raise FileExistsError(target)
    with closing(sqlite3.connect(target, uri=True)) as copy:
        copy.executescript((FILMS / "schema.sql").read_text("utf-8"))
        tables = [name for name, in copy.execute(
            "SELECT name FROM sqlite_master WHERE type = 'table'")]
        copy.execute("ATTACH ? AS source", (f"{source.resolve().as_uri()}?mode=ro",))
        counts = {}
        with copy:
            for table in tables:
                columns = ", ".join(row[1] for row in copy.execute(f"PRAGMA table_info({table})"))
                counts[table] = copy.execute(f"INSERT INTO {table} ({columns}) "
                                             f"SELECT {columns} FROM source.{table}").rowcount
    return counts


if __name__ == "__main__":
    print(copy_films(Path(sys.argv[1]), Path(sys.argv[2])))
