"""Say what a later copy of a Houndarr database lost or changed of an earlier one's rows.

db-same.sh feeds this on stdin to a container of the image under test, with the earlier volume at
/a and the later one at /b, both read-only. Counts and a snapshot digest can't do this once a
server has run in between: a row that went is hidden by the ones that came.

One JSON line for each part:
    search_log      rows of A, those gone, and how many differ in B, by column and instance
    cooldowns       keys of A (instance, item type, item), those gone, by instance and shape
                    (single, or grouped for a season, artist or author), and those whose kind or
                    date changed though B logged no later search of that item
    cooldown_kinds  B's cooldowns against the kind of the item's newest logged search
    settings        key names gone, changed or new (never a value)
    instances       ids gone or new, columns that changed by id, columns only one side has. The
                    page and upgrade offsets, the refresh columns and updated_at are left out
    api_keys        ids whose opened key differs, whose stored text was written again, and groups
                    of instances that share a key (a swap inside a group can't show)
    controls        one changed log row and one swapped key must be seen

Exit: 0 nothing of A is gone or changed but the schema version, 1 the lines above list something,
2 bad usage, 3 a control failed, so a clean result means nothing.
"""

import json
import shutil
import sqlite3
import sys
import tempfile
from collections import Counter
from pathlib import Path
from typing import Any

from houndarr.crypto import decrypt

RUNTIME = {
    "updated_at",
    "snapshot_refreshed_at",
    "monitored_total",
    "unreleased_count",
    "missing_page_offset",
    "cutoff_page_offset",
    "upgrade_item_offset",
    "upgrade_series_offset",
}
Row = dict[str, Any]


class Side:
    """One volume: its rows and opened keys."""

    def __init__(self, folder: Path, scratch: Path) -> None:
        # A stop can leave a write-ahead log, which SQLite can't read from a read-only mount.
        for suffix in ("", "-wal"):
            source = folder / f"houndarr.db{suffix}"
            if source.exists():
                shutil.copy(source, scratch / source.name)
        con = sqlite3.connect(scratch / "houndarr.db")
        con.row_factory = sqlite3.Row
        self.log = {row["id"]: row for row in rows(con, "search_log")}
        self.cooldowns = {
            (row["instance_id"], row["item_type"], row["item_id"]): row
            for row in rows(con, "cooldowns")
        }
        self.settings = {row["key"]: row["value"] for row in rows(con, "settings")}
        self.instances = {row["id"]: row for row in rows(con, "instances")}
        self.tokens = {i: row.pop("encrypted_api_key") for i, row in self.instances.items()}
        master = (folder / "houndarr.masterkey").read_bytes()
        self.keys = {i: opened(token, master) for i, token in self.tokens.items()}


def rows(con: sqlite3.Connection, table: str) -> list[Row]:
    """Return every row of one of the four tables named above."""
    return [dict(row) for row in con.execute(f"SELECT * FROM {table}")]  # noqa: S608


def opened(token: str, master: bytes) -> str | None:
    """Return the key behind a stored token, or None when the master key can't open it."""
    try:
        return decrypt(token, master)
    except Exception:  # noqa: BLE001
        return None


def differing(a: Row, b: Row) -> list[str]:
    """Return the columns both rows have that hold different values."""
    return [column for column in a if column in b and a[column] != b[column]]


def log_part(a: Side, b: Side) -> dict[str, Any]:
    """Compare A's log rows with the same ids in B."""
    kept = [(row, b.log[i]) for i, row in a.log.items() if i in b.log]
    changed = [(old, columns) for old, new in kept if (columns := differing(old, new))]
    return {
        "rows": len(a.log),
        "gone": len(a.log) - len(kept),
        "changed": len(changed),
        "changed_columns": Counter(column for _, columns in changed for column in columns),
        "changed_instances": Counter(str(old["instance_id"]) for old, _ in changed),
    }


def newest_searches(side: Side) -> dict[tuple[int, str, int], str]:
    """Return the kind of every item's newest search in the log."""
    found: dict[tuple[int, str, int], str] = {}
    searched = [row for row in side.log.values() if row["action"] == "searched"]
    for row in sorted(searched, key=lambda row: (row["timestamp"], row["id"])):
        found[(row["instance_id"], row["item_type"], row["item_id"])] = row["search_kind"]
    return found


def cooldown_parts(a: Side, b: Side) -> tuple[dict[str, Any], dict[str, Any]]:
    """Compare A's cooldowns with B's, and B's kinds with B's log."""
    gone = [key for key in a.cooldowns if key not in b.cooldowns]
    top = max(a.log, default=0)
    later = {
        (row["instance_id"], row["item_type"], row["item_id"])
        for i, row in b.log.items()
        if i > top and row["action"] == "searched"
    }
    kept = [
        (key, differing(row, b.cooldowns[key]))
        for key, row in a.cooldowns.items()
        if key in b.cooldowns and key not in later
    ]
    newest = newest_searches(b)
    kinds = Counter(
        "no logged search"
        if key not in newest
        else "same"
        if row.get("search_kind") == newest[key]
        else f"{row.get('search_kind')}, newest search {newest[key]}"
        for key, row in b.cooldowns.items()
    )
    return (
        {
            "keys": len(a.cooldowns),
            "grouped": sum(key[2] < 0 for key in a.cooldowns),
            "gone": Counter(f"{key[0]} {'grouped' if key[2] < 0 else 'single'}" for key in gone),
            "kind_changed": sum("search_kind" in columns for _, columns in kept),
            "date_changed": sum("searched_at" in columns for _, columns in kept),
        },
        dict(kinds),
    )


def instance_part(a: Side, b: Side) -> dict[str, Any]:
    """Compare the instance settings, without what a running server moves."""
    both = [i for i in a.instances if i in b.instances]
    in_a = {column for row in a.instances.values() for column in row}
    in_b = {column for row in b.instances.values() for column in row}
    changed = {
        i: columns
        for i in both
        if (columns := sorted(set(differing(a.instances[i], b.instances[i])) - RUNTIME))
    }
    return {
        "ids": len(a.instances),
        "compared_columns": len((in_a & in_b) - RUNTIME),
        "gone": [i for i in a.instances if i not in b.instances],
        "new": [i for i in b.instances if i not in a.instances],
        "changed": changed,
        "only_in_a": sorted(in_a - in_b),
        "only_in_b": sorted(in_b - in_a),
    }


def key_part(a: Side, b: Side) -> dict[str, Any]:
    """Compare the opened API keys; the result names ids only."""
    both = [i for i in a.keys if i in b.keys]
    owners: dict[str | None, list[int]] = {}
    for i, key in a.keys.items():
        owners.setdefault(key, []).append(i)
    return {
        "same": sum(a.keys[i] is not None and a.keys[i] == b.keys[i] for i in both),
        "differ": [i for i in both if a.keys[i] != b.keys[i]],
        "unreadable": [i for side in (a, b) for i, key in side.keys.items() if key is None],
        "written_again": [i for i in both if a.tokens[i] != b.tokens[i]],
        "sharing_a_key": [ids for ids in owners.values() if len(ids) > 1],
    }


def controls(a: Side) -> dict[str, bool]:
    """Show that a changed log row and a swapped key would be seen."""
    row = next(iter(a.log.values()), None)
    distinct = [key for key in dict.fromkeys(a.keys.values()) if key is not None]
    return {
        "log": row is not None and differing(row, {**row, "message": "changed"}) == ["message"],
        "api_key": len(distinct) > 1,
    }


def main() -> int:
    """Print the comparison and return its exit code."""
    if len(sys.argv) != 1:
        print(__doc__, file=sys.stderr)
        return 2
    with tempfile.TemporaryDirectory() as one, tempfile.TemporaryDirectory() as two:
        a, b = Side(Path("/a"), Path(one)), Side(Path("/b"), Path(two))
    log = log_part(a, b)
    cooldowns, kinds = cooldown_parts(a, b)
    settings = {
        "keys": len(a.settings),
        "gone": sorted(set(a.settings) - set(b.settings)),
        "changed": sorted(differing(a.settings, b.settings)),
        "new": sorted(set(b.settings) - set(a.settings)),
    }
    instances, keys, seen = instance_part(a, b), key_part(a, b), controls(a)
    parts = {
        "search_log": log,
        "cooldowns": cooldowns,
        "cooldown_kinds": kinds,
        "settings": settings,
        "instances": instances,
        "api_keys": keys,
        "controls": seen,
    }
    for name, part in parts.items():
        print(name, json.dumps(part))
    if not all(seen.values()):
        print("db-same: CONTROL FAILED")
        return 3
    differences = [
        log["gone"],
        log["changed"],
        cooldowns["gone"],
        cooldowns["kind_changed"],
        cooldowns["date_changed"],
        settings["gone"],
        [key for key in settings["changed"] if key != "schema_version"],
        instances["gone"],
        instances["changed"],
        instances["only_in_a"],
        keys["differ"],
        keys["unreadable"],
    ]
    print("db-same:", "DIFFERENCES, explain each" if any(differences) else "SAME")
    return 1 if any(differences) else 0


if __name__ == "__main__":
    sys.exit(main())
