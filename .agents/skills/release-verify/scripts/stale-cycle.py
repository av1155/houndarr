"""Make a Run now cycle wait behind a scheduled one, then check no offset moved backwards.

    uv run --frozen --group e2e python "$RV_BIN/stale-cycle.py" LABEL CONTAINER BASE [ID]

Run it from $RV_WT after rv.sh, beside midcycle.py, whose helpers it imports. CONTAINER is the
Houndarr container, BASE its browser URL (rv_bhost), ID the race fixture (default 1, Upgrade on).

Disable then Enable the instance, so a new scheduled loop starts after its 10 s grace; once
that cycle's first searched row exists, click Run now. The manual cycle reads the instance
while the scheduled one runs and then waits for it, so it starts from offsets the scheduled
cycle has since moved. Records the four offsets before, at each cycle's start and at each end,
and lists every decrease. Writes $RV_ART/logs/stale-cycle-LABEL.json (times, statuses, offsets,
counts of log lines, the cycles in search_log) and $RV_ART/shots/stale-cycle-LABEL-*.png.
Log lines are counted and never stored.

Exit: 0 both cycles ran and no offset decreased, 1 an offset decreased, 2 bad usage or a failed
precondition, 3 no scheduled searched row within 60 s, 4 a cycle's start or end not seen (or the
container stopped while waiting). The caps add up to under 9 minutes (60 + 200 + 30 + 200 s).
"""

import itertools
import json
import os
import sys
import time
from pathlib import Path
from typing import Any

from midcycle import CYCLE_END_CAP, Race, click_run_now, login
from playwright.sync_api import Page, sync_playwright

COLUMNS = ("m", "c", "i", "s")
ORDER = ("before", "scheduled_start", "scheduled_end", "manual_start", "manual_end")


def first_scheduled_after(race: Race, base_id: int, cap: float) -> dict[str, Any] | None:
    deadline = time.monotonic() + cap
    while time.monotonic() < deadline:
        # Only int() values reach this SQL.
        rows = race.q(
            "SELECT id, cycle_id, timestamp FROM search_log "  # noqa: S608
            f"WHERE id > {int(base_id)} AND instance_id = {int(race.iid)} "
            "AND action = 'searched' AND cycle_trigger = 'scheduled' ORDER BY id LIMIT 1"
        )
        if rows:
            return rows[0]
        time.sleep(0.3)
    return None


def toggle_twice(race: Race, page: Page) -> None:
    button = page.locator(f'button[hx-post$="/settings/instances/{race.iid}/toggle-enabled"]')
    for expected in ("Disable", "Enable"):
        label = button.inner_text().strip()
        with page.expect_response(lambda r: "/toggle-enabled" in r.url) as resp:
            button.click()
        race.note("toggle clicked", label=label, expected=expected, status=resp.value.status)
        page.wait_for_timeout(500)


def cycles(race: Race, base_id: int) -> list[dict[str, Any]]:
    # Only int() values reach this SQL.
    return race.q(
        "SELECT cycle_id, cycle_trigger, MIN(id) AS first_id, MAX(id) AS last_id, "  # noqa: S608
        "MIN(timestamp) AS first_ts, MAX(timestamp) AS last_ts, "
        "SUM(action = 'searched') AS searched FROM search_log "
        f"WHERE id > {int(base_id)} AND instance_id = {int(race.iid)} AND cycle_id IS NOT NULL "
        "GROUP BY cycle_id ORDER BY first_id"
    )


def run(race: Race, label: str, shots: Path) -> int:
    snaps: dict[str, dict[str, Any]] = {}
    with sync_playwright() as p:
        browser = p.chromium.launch()
        context = browser.new_context(viewport={"width": 1400, "height": 1000})
        settings = context.new_page()
        login(settings, race.base)
        settings.goto(f"{race.base}/settings")
        settings.wait_for_load_state("networkidle")

        base_id = int(race.q("SELECT COALESCE(MAX(id), 0) AS n FROM search_log")[0]["n"])
        before = race.counts()
        snaps["before"] = race.offsets()
        race.note("before the toggles", base_id=base_id, offsets=snaps["before"], counts=before)
        if not snaps["before"]["upgrade_enabled"]:
            race.note("abort: Upgrade is off, so the cycle-end marker would never come")
            return 2
        toggle_twice(race, settings)

        first = first_scheduled_after(race, base_id, 60)
        race.note("scheduled cycle's first searched row", row=first)
        if first is None:
            return 3
        snaps["scheduled_start"] = race.offsets()
        race.note("scheduled_start", offsets=snaps["scheduled_start"])

        dash = context.new_page()
        dash.goto(f"{race.base}/")
        dash.wait_for_load_state("networkidle")
        race.note(
            "run now clicked during the scheduled cycle", status=click_run_now(dash, race.iid)
        )
        dash.screenshot(path=str(shots / f"stale-cycle-{label}-dash-click.png"))

        marks = (
            ("scheduled_end", "upgrade_end", before["upgrade_end"], CYCLE_END_CAP),
            ("manual_start", "cycle_start", before["cycle_start"] + 1, 30.0),
            ("manual_end", "upgrade_end", before["upgrade_end"] + 1, CYCLE_END_CAP),
        )
        for snap, key, above, cap in marks:
            seen = race.wait_count(key, above, cap)
            if snap == "manual_end":
                time.sleep(1.5)
            snaps[snap] = race.offsets()
            race.note(snap, count=seen, offsets=snaps[snap])
            if seen is None:
                return 4

        decreases = [
            {"column": col, "from": a, "to": b, "a": snaps[a][col], "b": snaps[b][col]}
            for a, b in itertools.pairwise(ORDER)
            for col in COLUMNS
            if snaps[b][col] < snaps[a][col]
        ]
        race.note("decreases", items=decreases)
        race.note("counts", counts=race.counts())
        race.note("cycles in search_log", rows=cycles(race, base_id))
        dash.reload()
        dash.wait_for_load_state("networkidle")
        dash.screenshot(path=str(shots / f"stale-cycle-{label}-dash-end.png"), full_page=True)
        browser.close()
    return 1 if decreases else 0


def main() -> int:
    if len(sys.argv) not in (4, 5):
        print(__doc__, file=sys.stderr)
        return 2
    label, container, base = sys.argv[1:4]
    iid = int(sys.argv[4]) if len(sys.argv) == 5 else 1
    art = Path(os.environ["RV_ART"])
    race = Race(
        container=container,
        base=base.rstrip("/"),
        iid=iid,
        rvdb=(Path(os.environ["RV_BIN"]) / "rvdb.py").read_bytes(),
    )
    # Only int() values reach this SQL.
    race.name = race.q(f"SELECT name FROM instances WHERE id = {int(iid)}")[0]["name"]  # noqa: S608
    out = art / "logs" / f"stale-cycle-{label}.json"
    rc = 1
    try:
        rc = run(race, label, art / "shots")
    finally:
        out.write_text(json.dumps(race.events, indent=1))
        print(f"stale-cycle: events in {out}, exit {rc}", flush=True)
    return rc


if __name__ == "__main__":
    sys.exit(main())
