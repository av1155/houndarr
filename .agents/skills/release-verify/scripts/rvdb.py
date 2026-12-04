"""Read, write or snapshot a Houndarr database from inside a container.

Fed on stdin to a container's python, which opens /data/houndarr.db (RVDB overrides):

    python - q "SQL"   read-only query, JSON rows out
    python - x "SQL"   run a write script, print the total changes
    python - snap      schema-generic JSON snapshot for upgrade and rollback checks

A settings query must name its keys, since that table stores secrets. It takes exactly one
shape: SELECT <columns> FROM settings WHERE key = '<key>' | key IN ('<key>', ...) |
key LIKE 'v...complete' [ESCAPE '<c>'], then an optional ORDER BY; any other query that reads
settings (a join, a sub-select, a compound, a widened WHERE) is refused. The snapshot leaves
out instance API keys and shows each settings value as a hash, except the markers listed in
PLAIN_SETTINGS.
"""

import hashlib
import json
import os
import re
import sqlite3
import sys
from typing import Any

DB = os.environ.get("RVDB", "/data/houndarr.db")
SECRET_COLUMNS = {"encrypted_api_key"}
PLAIN_SETTINGS = re.compile(r"^(schema_version|changelog_last_seen_version|v\d+_\w+_complete)$")
SETTINGS_QUERY = re.compile(
    r"\s*select\s+[^;]+?\s+from\s+settings\s+where\s+key\s*"
    r"(=\s*'[^']*'"
    r"|in\s*\(\s*'[^']*'(\s*,\s*'[^']*')*\s*\)"
    r"|like\s+'v[^']*complete'(\s+escape\s+'[^']*')?)"
    r"(\s+order\s+by\s+[\w\s,]+?)?\s*;?\s*",
    re.IGNORECASE,
)
SELECT_WORD = re.compile(r"\bselect\b", re.IGNORECASE)
QUOTE_CLOSERS = {"'": "'", '"': '"', "`": "`", "[": "]"}


def _quote(name: str) -> str:
    return '"' + name.replace('"', '""') + '"'


def _reads_settings(con: sqlite3.Connection, sql: str) -> bool:
    """Prepare SQL under an authorizer: true when it reads the settings table in any spelling."""
    seen = False

    def watch(action: int, arg1: str | None, *_: str | None) -> int:
        nonlocal seen
        if action == sqlite3.SQLITE_READ and (arg1 or "").lower() == "settings":
            seen = True
        return sqlite3.SQLITE_OK

    con.set_authorizer(watch)
    try:
        con.execute("EXPLAIN " + sql)
    finally:
        con.set_authorizer(None)
    return seen


def _guard_text(sql: str) -> str:
    """Drop comments and turn each quoted identifier into ident, keeping string literals.

    The settings guard reads this text, so neither a comment nor a quoted identifier can hide
    a comment, a quote or a second statement from its regex.
    """
    out: list[str] = []
    i = 0
    while i < len(sql):
        close = QUOTE_CLOSERS.get(sql[i])
        if close:
            end = i + 1
            while end < len(sql) and (
                sql[end] != close or (close != "]" and sql[end + 1 : end + 2] == close)
            ):
                end += 2 if sql[end] == close else 1
            out.append(sql[i : end + 1] if close == "'" else " ident ")
            i = end + 1
        elif sql.startswith("--", i):
            end = sql.find("\n", i)
            i = len(sql) if end < 0 else end
            out.append(" ")
        elif sql.startswith("/*", i):
            end = sql.find("*/", i + 2)
            i = len(sql) if end < 0 else end + 2
            out.append(" ")
        else:
            out.append(sql[i])
            i += 1
    return "".join(out)


def _rows(con: sqlite3.Connection, sql: str) -> list[dict[str, Any]]:
    return [dict(r) for r in con.execute(sql)]


def _digest(value: object) -> str:
    return hashlib.sha256(json.dumps(value, default=str).encode()).hexdigest()[:16]


def _table(con: sqlite3.Connection, name: str, ddl: str) -> dict[str, Any]:
    columns = [list(r) for r in con.execute("SELECT * FROM pragma_table_xinfo(?)", (name,))]
    kept = [c[1] for c in columns if c[1] not in SECRET_COLUMNS]
    select = ", ".join(_quote(c) for c in kept) or "1"
    # Table names come from sqlite_master and are quoted.
    data = [list(r) for r in con.execute(f"SELECT {select} FROM {_quote(name)}")]  # noqa: S608
    data.sort(key=lambda r: json.dumps(r, default=str))
    return {
        "sql": ddl,
        "columns": columns,
        "count": len(data),
        "sha": _digest(data),
        "foreign_keys": [
            list(r) for r in con.execute("SELECT * FROM pragma_foreign_key_list(?)", (name,))
        ],
    }


def _orphans(con: sqlite3.Connection, tables: dict[str, dict[str, Any]]) -> dict[str, int]:
    if "instances" not in tables:
        return {}
    found = {}
    for name, info in tables.items():
        cols = {c[1] for c in info["columns"]}
        if name != "instances" and "instance_id" in cols:
            sql = (
                f"SELECT COUNT(*) FROM {_quote(name)} WHERE instance_id IS NOT NULL "  # noqa: S608
                "AND instance_id NOT IN (SELECT id FROM instances)"
            )
            found[name] = con.execute(sql).fetchone()[0]
    return found


def snapshot(con: sqlite3.Connection) -> dict[str, Any]:
    master = con.execute(
        "SELECT type, name, tbl_name, sql FROM sqlite_master WHERE name NOT LIKE 'sqlite_%' "
        "ORDER BY type, name"
    ).fetchall()
    tables = {r[1]: _table(con, r[1], r[3]) for r in master if r[0] == "table"}
    snap: dict[str, Any] = {
        "tables": tables,
        "indexes": [{"name": r[1], "table": r[2], "sql": r[3]} for r in master if r[0] == "index"],
        "triggers": [
            {"name": r[1], "table": r[2], "sql": r[3]} for r in master if r[0] == "trigger"
        ],
        "views": [{"name": r[1], "sql": r[3]} for r in master if r[0] == "view"],
        "orphans": _orphans(con, tables),
        "integrity": [r[0] for r in con.execute("PRAGMA integrity_check")],
        "foreign_key_check": [list(r) for r in con.execute("PRAGMA foreign_key_check")],
    }
    has_seq = con.execute(
        "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'sqlite_sequence'"
    ).fetchone()
    snap["seq"] = (
        {r[0]: r[1] for r in con.execute("SELECT name, seq FROM sqlite_sequence")}
        if has_seq
        else {}
    )
    if "settings" in tables:
        snap["settings"] = {
            key: value if PLAIN_SETTINGS.match(key) else "sha:" + _digest(value)
            for key, value in con.execute("SELECT key, value FROM settings ORDER BY key")
        }
    if "instances" in tables:
        snap["instances"] = [
            {k: v for k, v in row.items() if k not in SECRET_COLUMNS}
            for row in _rows(con, "SELECT * FROM instances ORDER BY id")
        ]
    return snap


def main() -> int:
    mode = sys.argv[1] if len(sys.argv) > 1 else ""
    con = sqlite3.connect(DB)
    con.row_factory = sqlite3.Row
    if mode == "x":
        con.executescript(sys.argv[2])
        con.commit()
        print("total_changes", con.total_changes)
        return 0
    con.execute("PRAGMA query_only = ON")
    if mode == "q":
        sql = sys.argv[2]
        bare = _guard_text(sql)
        keyed = SETTINGS_QUERY.fullmatch(bare) and len(SELECT_WORD.findall(bare)) == 1
        if _reads_settings(con, sql) and not keyed:
            print(
                "rvdb: a settings query must be SELECT <columns> FROM settings WHERE key = '<key>'"
                " (or key IN (...), or key LIKE 'v%\\_complete' for the markers), with nothing"
                " after it but ORDER BY",
                file=sys.stderr,
            )
            return 2
        print(json.dumps(_rows(con, sql), indent=1, default=str))
        return 0
    if mode == "snap":
        print(json.dumps(snapshot(con), indent=1, sort_keys=True, default=str))
        return 0
    print("usage: python - q SQL | x SQL | snap", file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main())
