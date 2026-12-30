"""Try every number field of an instance one below, at and one above its limits.

    python number-limits.py BASE URL

BASE is a set-up Houndarr (rv_url OFFSET), URL a Sonarr as Houndarr reaches it
(http://ALIAS:9100/sonarr with the mock). Signs in as admin with RV_PASS, adds the instance
"Number Limits", switches it off so nothing searches, and saves it once per value. A value
outside the limits must answer 422 with the field's name and limit and leave the stored value
alone; a value at a limit must be stored. The stored value is read from the Edit form, so every
saved limit is the control for the refusals around it. Then: a refused Add adds no row, and a
number no database or parser can hold is refused. The instance is deleted at the end.

The limits below are written out on purpose, not read from the code under test. A number field
the form has and the table doesn't is a FAIL: add it with the limits the release promises.
Prints one line per field and a last line number-limits: PASS|FAIL.
Exit: 0 PASS, 1 FAIL, 2 bad arguments.
"""

import html
import http.client
import os
import re
import sys
from urllib.parse import urlencode, urlsplit

LIMITS = {
    "batch_size": ("Batch Size", 1, 250),
    "sleep_interval_mins": ("Sleep (minutes)", 1, 525600),
    "hourly_cap": ("Hourly Cap", 0, 10000),
    "cooldown_days": ("Cooldown (days)", 0, 3650),
    "post_release_grace_hrs": ("Post-Release Grace (hrs)", 0, 8760),
    "missing_hot_retry_window_hrs": ("Hot Retry Window (hrs)", 0, 8760),
    "missing_hot_retry_interval_hrs": ("Hot Retry Interval (hrs)", 0, 8760),
    "queue_limit": ("Queue Limit", 0, 10000),
    "cutoff_batch_size": ("Cutoff Batch", 1, 250),
    "cutoff_cooldown_days": ("Cutoff Cooldown", 0, 3650),
    "cutoff_hourly_cap": ("Cutoff Cap", 0, 10000),
    "upgrade_batch_size": ("Upgrade Batch", 1, 250),
    "upgrade_cooldown_days": ("Upgrade Cooldown (days)", 7, 3650),
    "upgrade_hourly_cap": ("Upgrade Hourly Cap", 0, 10000),
    "upgrade_series_window_size": ("Upgrade Series Window (per cycle)", 1, 100),
}
NAME = "Number Limits"
FORM = "application/x-www-form-urlencoded"


class Server:
    """A signed-in visitor of one Houndarr."""

    def __init__(self, base: str, password: str) -> None:
        self.address = urlsplit(base)
        self.cookies: dict[str, str] = {}
        status, _, _ = self.send("POST", "/login", {"username": "admin", "password": password})
        if status != 303:
            raise RuntimeError(f"sign-in answered {status}")

    def send(
        self, method: str, path: str, fields: dict[str, str] | None = None, *, htmx: bool = True
    ) -> tuple[int, dict[str, str], str]:
        conn = http.client.HTTPConnection(
            self.address.hostname or "", self.address.port, timeout=60
        )
        headers = {
            "Cookie": "; ".join(f"{k}={v}" for k, v in self.cookies.items()),
            "X-CSRF-Token": self.cookies.get("houndarr_csrf", ""),
        }
        if htmx:
            headers["HX-Request"] = "true"
        if fields is not None:
            headers["Content-Type"] = FORM
        conn.request(method, path, urlencode(fields) if fields is not None else None, headers)
        answer = conn.getresponse()
        text = answer.read().decode(errors="replace")
        for line in answer.headers.get_all("set-cookie") or []:
            name, _, rest = line.partition("=")
            self.cookies[name.strip()] = rest.split(";")[0]
        conn.close()
        return answer.status, {k.lower(): v for k, v in answer.headers.items()}, text

    def rows(self) -> list[int]:
        page = self.send("GET", "/settings")[2]
        return [int(n) for n in re.findall(r'id="instance-row-(\d+)"', page)]


class Edit:
    """The throwaway instance, saved and read through its Edit form."""

    def __init__(self, server: Server, url: str) -> None:
        self.server = server
        self.fields = {
            "name": NAME,
            "type": "sonarr",
            "url": url,
            "api_key": "rv-sonarr-key",
            "sonarr_search_mode": "episode",
            "connection_verified": "true",
        }
        before = set(server.rows())
        status, _, text = server.send("POST", "/settings/instances", self.fields)
        new = [n for n in server.rows() if n not in before]
        if status != 200 or len(new) != 1:
            raise RuntimeError(f"the Add answered {status}: {plain(text)[:200]}")
        self.path = f"/settings/instances/{new[0]}"
        server.send("POST", f"{self.path}/toggle-enabled", {})
        self.fields["api_key"] = "__UNCHANGED__"

    def save(self, field: str, value: str) -> tuple[int, str]:
        status, _, text = self.server.send("POST", self.path, {**self.fields, field: value})
        return status, plain(text)

    def stored(self) -> dict[str, str]:
        page = self.server.send("GET", f"{self.path}/edit")[2]
        found = {}
        for tag in re.findall(r"<input\b[^>]*>", page):
            if 'type="number"' in tag:
                name, value = (re.search(rf'\b{k}="([^"]*)"', tag) for k in ("name", "value"))
                if name and value:
                    found[name[1]] = value[1]
        return found


def plain(page: str) -> str:
    return " ".join(html.unescape(re.sub(r"<[^>]*>", " ", page)).split())


def refusal(label: str, low: int, high: int, value: int) -> str:
    if value > high:
        return f"{label} must be {high} or less."
    return f"{label} must be 0 or greater." if low == 0 else f"{label} must be at least {low}."


def field_problems(edit: Edit, field: str) -> list[str]:
    label, low, high = LIMITS[field]
    problems = []
    for value in (low, low - 1, high, high + 1):
        before = edit.stored()[field]
        status, text = edit.save(field, str(value))
        after = edit.stored()[field]
        if low <= value <= high:
            if status != 200 or after != str(value):
                problems.append(f"{value} answered {status}, stored {after}")
        elif status != 422 or refusal(label, low, high, value) not in text or after != before:
            problems.append(f"{value} answered {status} {text[:120]!r}, stored {before} -> {after}")
    # Back to a value every other field's save accepts.
    edit.save(field, str(low))
    return problems


def other_problems(server: Server, edit: Edit) -> dict[str, list[str]]:
    checks: dict[str, list[str]] = {}
    both = {
        **edit.fields,
        "missing_hot_retry_window_hrs": "5",
        "missing_hot_retry_interval_hrs": "0",
    }
    status, _, text = server.send("POST", edit.path, both)
    want = "Hot Retry Interval (hrs) must be at least 1 while Hot Retry Window (hrs) is above 0."
    checks["no interval while the window is on"] = (
        [] if status == 422 and want in plain(text) else [f"{status} {plain(text)[:120]!r}"]
    )
    rows = server.rows()
    extra = {**edit.fields, "name": "Refused", "api_key": "k", "cooldown_days": "99999"}
    status, headers, _ = server.send("POST", "/settings/instances", extra)
    checks["a refused Add adds no row"] = (
        []
        if status == 422
        and server.rows() == rows
        and headers.get("hx-retarget") == "#instance-connection-status"
        else [f"{status}, rows {rows} -> {server.rows()}, {headers.get('hx-retarget')}"]
    )
    status, text = edit.save("batch_size", str(2**63))
    checks["2**63, which SQLite can't hold"] = (
        [] if status == 422 and "Batch Size must be 250 or less." in text else [f"{status} {text}"]
    )
    # The route's int type refuses it before any limit is read.
    huge = {**edit.fields, "batch_size": "1e30"}
    status, headers, text = server.send("POST", edit.path, huge)
    checks["1e30 from htmx: 422, empty, no swap"] = (
        []
        if (status, text, headers.get("hx-reswap")) == (422, "", "none")
        else [f"{status}, {len(text)} characters, hx-reswap {headers.get('hx-reswap')}"]
    )
    status, _, text = server.send("POST", edit.path, huge, htmx=False)
    checks["1e30 without htmx: 422 as JSON"] = (
        [] if status == 422 and "int_parsing" in text else [f"{status} {text[:120]!r}"]
    )
    return checks


def main() -> int:
    if len(sys.argv) != 3 or not os.environ.get("RV_PASS"):
        print(__doc__, file=sys.stderr)
        return 2
    server = Server(sys.argv[1].rstrip("/"), os.environ["RV_PASS"])
    edit = Edit(server, sys.argv[2])
    try:
        results = {
            f"{field} {low} to {high}": field_problems(edit, field)
            for field, (_, low, high) in LIMITS.items()
        }
        unknown = sorted(set(edit.stored()) - set(LIMITS))
        results["number fields the table doesn't know"] = unknown
        results |= other_problems(server, edit)
    finally:
        server.send("DELETE", edit.path)
    failed = 0
    for name, problems in results.items():
        failed += bool(problems)
        print(f"FAIL  {name}: {'; '.join(problems)}" if problems else f"ok    {name}")
    print(f"number-limits: {f'FAIL ({failed})' if failed else f'PASS ({len(results)})'}")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
