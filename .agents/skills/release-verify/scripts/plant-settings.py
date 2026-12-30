"""Give one instance a value other than the default in every setting its table has.

    docker run --rm -i -v VOLUME:/data --entrypoint python "$RV_IMAGE" - NAME < plant-settings.py

Run it on a stopped volume before an upgrade. In a fixture most settings hold their default on
every row, so a migration that drops a value, or copies the wrong column, leaves no trace there.
NAME is the instance, best the disabled one, which no cycle changes. The columns, defaults and
allowed values come from the table itself, so a column a later release adds is planted too.
Every number is different, and stays inside the limits the app enforces on a save.

Prints the planted values as one JSON object, then how many settings kept their default.
Exit: 0 every setting is planted, 1 one could not be (its name is printed), 2 no such instance.
RVDB names another database file.
"""

import json
import os
import re
import sqlite3
import sys

NOT_SETTINGS = {
    "id",
    "name",
    "type",
    "url",
    "encrypted_api_key",
    "enabled",
    "created_at",
    "updated_at",
    "monitored_total",
    "unreleased_count",
    "snapshot_refreshed_at",
}
FIXED = {"allowed_time_window": "01:00-02:00"}


def other_value(column: str, default: str, ddl: str, number: int) -> int | str | None:
    """Return a value COLUMN accepts that is not its default, or None when none is known."""
    plain = default.strip("'")
    allowed = re.search(rf"CHECK\s*\(\s*{column}\s+IN\s*\(([^)]*)\)", ddl)
    if allowed:
        return next((v for v in re.findall(r"'([^']*)'", allowed.group(1)) if v != plain), None)
    if column in FIXED:
        return FIXED[column]
    if column == "search_order":
        # The oldest tables carry no CHECK for it.
        return "random" if plain == "chronological" else "chronological"
    if column.startswith("tag_filter_"):
        return "rv-" + column.removeprefix("tag_filter_").replace("_", "-")
    if plain in ("0", "1") and column.endswith("_enabled"):
        return 1 - int(plain)
    return number if plain.isdigit() else None


def main() -> int:
    """Plant the values and print them."""
    if len(sys.argv) != 2:
        print(__doc__, file=sys.stderr)
        return 2
    name = sys.argv[1]
    con = sqlite3.connect(os.environ.get("RVDB", "/data/houndarr.db"))
    con.row_factory = sqlite3.Row
    if con.execute("SELECT COUNT(*) FROM instances WHERE name = ?", (name,)).fetchone()[0] != 1:
        print(f"no single instance named {name}", file=sys.stderr)
        return 2
    ddl = con.execute("SELECT sql FROM sqlite_master WHERE name = 'instances'").fetchone()[0]
    columns = [
        (row["name"], str(row["dflt_value"]))
        for row in con.execute("PRAGMA table_info(instances)")
        if row["name"] not in NOT_SETTINGS
    ]
    unknown = []
    # From 40 on every number is a valid batch, limit, window and cooldown.
    for number, (column, default) in enumerate(columns, start=40):
        value = other_value(column, default, ddl, number)
        if value is None:
            unknown.append(column)
            continue
        # Column names come from the table itself.
        con.execute(f"UPDATE instances SET {column} = ? WHERE name = ?", (value, name))  # noqa: S608
    con.commit()
    row = con.execute("SELECT * FROM instances WHERE name = ?", (name,)).fetchone()
    print(json.dumps({column: row[column] for column, _ in columns}))
    kept = [column for column, default in columns if str(row[column]) == default.strip("'")]
    print(f"plant-settings: {len(columns) - len(kept)} of {len(columns)} planted, unchanged {kept}")
    if unknown:
        print(f"plant-settings: no rule for {unknown}; add one to this script")
    return 1 if kept else 0


if __name__ == "__main__":
    sys.exit(main())
