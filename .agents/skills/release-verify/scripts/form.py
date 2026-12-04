"""Build a URL-encoded body for POST /settings/instances or /settings/instances/<id>.

    python form.py add NAME TYPE URL [field=value | field@FILE ...]
    python form.py upd [field=value | field@FILE ...] < row.json

form.sh calls it; run it with the worktree's Python. The field names are the Form() parameters
of src/houndarr/routes/settings/instances.py at the commit under test (under $RV_WT, else the
current folder), so a name the route does not take is refused (exit 2). Fields ending in
_enabled are checkboxes: on, 1, true or yes sends "on", anything else leaves them out, as an
unticked box does. field@FILE reads the value from FILE, so a real API key never reaches argv.

add starts from the fast-cycle values rv_add uses and the route's defaults for the rest.
upd reads one stored row (rv_q output) on stdin, sends every form field that has a column of
the same name, keeps the stored key with the unchanged sentinel, and applies the changes.
The body goes to stdout; warnings go to stderr.
"""

import json
import os
import re
import sys
from pathlib import Path
from urllib.parse import urlencode

ROUTE = Path("src/houndarr/routes/settings/instances.py")
FORM_PARAM = re.compile(r"^\s+(\w+): Annotated\[\w+, Form\(\)\]")
HEAD_FIELDS = ("name", "type", "url", "api_key", "instance_id", "connection_verified")
UNCHANGED_KEY = "__UNCHANGED__"
ADD_DEFAULTS = {
    "missing_enabled": "on",
    "cutoff_enabled": "on",
    "upgrade_enabled": "on",
    "sonarr_search_mode": "episode",
    "batch_size": "5",
    "sleep_interval_mins": "1",
    "hourly_cap": "0",
    "cutoff_batch_size": "3",
    "cutoff_hourly_cap": "0",
    "upgrade_batch_size": "3",
    "upgrade_hourly_cap": "5",
}


def route_fields() -> list[str]:
    path = Path(os.environ.get("RV_WT", ".")) / ROUTE
    names: list[str] = []
    for line in path.read_text().splitlines():
        match = FORM_PARAM.match(line)
        if match and match.group(1) not in names:
            names.append(match.group(1))
    return names


def is_checkbox(field: str) -> bool:
    return field.endswith("_enabled")


def checked(value: object) -> bool:
    return str(value).strip().lower() in ("on", "1", "true", "yes")


def parse_changes(args: list[str], allowed: set[str]) -> dict[str, str]:
    changes: dict[str, str] = {}
    for arg in args:
        split = min((i for i in (arg.find("="), arg.find("@")) if i > 0), default=-1)
        if split < 0:
            raise ValueError(f"expected field=value or field@FILE, got {arg!r}")
        field, value = arg[:split], arg[split + 1 :]
        if field not in allowed:
            raise ValueError(f"the route takes no form field {field!r}")
        changes[field] = Path(value).read_text().strip() if arg[split] == "@" else value
    return changes


def body(head: dict[str, str], values: dict[str, str], fields: list[str]) -> str:
    pairs = [*head.items(), ("connection_verified", "true")]
    for field in fields:
        if field in HEAD_FIELDS or field not in values:
            continue
        if is_checkbox(field):
            if checked(values[field]):
                pairs.append((field, "on"))
        else:
            pairs.append((field, values[field]))
    return urlencode(pairs)


def build_add(args: list[str], fields: list[str]) -> str:
    if len(args) < 3:
        raise ValueError("add needs NAME TYPE URL")
    name, kind, url = args[:3]
    changes = parse_changes(args[3:], set(fields))
    head = {
        "name": changes.pop("name", name),
        "type": kind,
        "url": changes.pop("url", url),
        "api_key": changes.pop("api_key", f"rv-{kind}-key"),
    }
    values = {k: v for k, v in ADD_DEFAULTS.items() if k in fields}
    values.update(changes)
    return body(head, values, fields)


def build_upd(args: list[str], fields: list[str]) -> str:
    loaded: object = json.load(sys.stdin)
    if isinstance(loaded, list) and loaded:
        loaded = loaded[0]
    if not isinstance(loaded, dict):
        raise ValueError("stdin must hold one instances row as JSON (rv_q output)")
    row: dict[str, object] = loaded
    changes = parse_changes(args, set(fields))
    values = {f: str(row[f]) for f in fields if f in row and f not in HEAD_FIELDS}
    missing = [f for f in fields if f not in row and f not in HEAD_FIELDS and f not in changes]
    if missing:
        print(
            f"form.py: no stored column for {', '.join(missing)}; route defaults apply",
            file=sys.stderr,
        )
    values.update(changes)
    head = {
        "name": changes.pop("name", str(row["name"])),
        "type": str(row["type"]),
        "url": changes.pop("url", str(row["url"])),
        "api_key": changes.pop("api_key", UNCHANGED_KEY),
    }
    return body(head, values, fields)


def main() -> int:
    if len(sys.argv) < 2 or sys.argv[1] not in ("add", "upd"):
        print(__doc__, file=sys.stderr)
        return 2
    try:
        fields = route_fields()
        if not fields:
            raise ValueError(f"no Form() fields found in {ROUTE}")
        build = build_add if sys.argv[1] == "add" else build_upd
        sys.stdout.write(build(sys.argv[2:], fields))
    except (OSError, ValueError, KeyError) as exc:
        print(f"form.py: {exc}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
