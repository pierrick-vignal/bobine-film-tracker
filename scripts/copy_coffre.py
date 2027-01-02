"""Replace what a database holds of Coffre by what another one holds. Bobine is left as it is.

Stop the app that uses the target first. A target that does not exist is created with Coffre only.

    uv run python scripts/copy_coffre.py <source repaire.db> <target repaire.db>
"""

import sqlite3
import sys
from contextlib import closing
from pathlib import Path

SCHEMA = Path(__file__).parent.parent / "repaire" / "money" / "schema.sql"


def copy_coffre(source: Path, target: Path) -> dict[str, int]:
    """Return how many rows each table received. Nothing changes if one of them fails."""
    schema = SCHEMA.read_text("utf-8")
    with closing(sqlite3.connect(":memory:")) as empty:
        empty.executescript(schema)
        tables = [name for name, in empty.execute(
            "SELECT name FROM sqlite_master WHERE type = 'table'")]
    with closing(sqlite3.connect(target, uri=True)) as copy:
        copy.executescript(schema)
        copy.execute("ATTACH ? AS source", (f"{source.resolve().as_uri()}?mode=ro",))
        counts = {}
        with copy:
            for table in tables:
                # A column that the target lacks is an error, not a silent loss.
                columns = ", ".join(
                    row[1] for row in copy.execute(f"PRAGMA source.table_info({table})"))
                copy.execute(f"DELETE FROM main.{table}")
                counts[table] = copy.execute(f"INSERT INTO main.{table} ({columns}) "
                                             f"SELECT {columns} FROM source.{table}").rowcount
    return counts


if __name__ == "__main__":
    print(copy_coffre(Path(sys.argv[1]), Path(sys.argv[2])))
