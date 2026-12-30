"""Act on the race fixture while one of its cycles runs, then record what its offsets did.

    uv run --frozen --group e2e python "$RV_BIN/midcycle.py" ACTION LABEL CONTAINER BASE [ID]

Run it from $RV_WT after rv.sh, which exports RV_PASS, RV_BIN and RV_ART. CONTAINER is the
Houndarr container, BASE its browser URL (rv_bhost), ID the fixture instance (default 1).

ACTION is one of:
    reset        Run now, then Admin > Reset settings > Confirm while the cycle runs
    save         Run now, then Edit > Test Connection > Save Changes with no edits
    upgrade-off  Run now, then Edit > untick Upgrade > Test Connection > Save Changes
    double-run   Run now, then Run now again as soon as the button takes clicks

Every action but double-run acts once this cycle's first searched row exists (in the missing
pass), then waits for the cycle's upgrade pass to end. Writes $RV_ART/logs/midcycle-LABEL.json
(times, HTTP statuses, offsets and counts of log lines) and $RV_ART/shots/midcycle-LABEL-*.png.
Log lines are counted from this script's start on and never stored, so a debug-level log stays out
of every file. midcycle.sh runs this in a scenario and has midcycle-judge.py judge the JSON.

Exit: 0 done (the JSON says how it went), 2 bad usage or a failed precondition, 3 no searched row
within 45 s, 4 the cycle's end not seen within 200 s, or the container stopped while waiting for it.
The caps add up to under 8 minutes (double-run: 45 + 200 + 20 + 200 s).
"""

import json
import os
import subprocess
import sys
import time
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from playwright.sync_api import Page, sync_playwright

ACTIONS = ("reset", "save", "upgrade-off", "double-run")
MARKERS = {
    "cycle_start": "starting search cycle",
    "missing_end": "missing pass complete: ",
    "upgrade_end": "upgrade pass complete: ",
    # The DEBUG lines of an offset write the database refused, one count per offset.
    "refused_missing_page": "missing_page_offset not written: the instance changed",
    "refused_cutoff_page": "cutoff_page_offset not written: the instance changed",
    "refused_upgrade_item": "upgrade_item_offset not written: the instance changed",
    "refused_upgrade_series": "upgrade_series_offset not written: the instance changed",
}
FIRST_ROW_CAP = 45.0
CYCLE_END_CAP = 200.0


def stamp() -> str:
    return datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z"


@dataclass
class Race:
    container: str
    base: str
    iid: int
    rvdb: bytes
    since: str = field(default_factory=stamp)
    name: str = ""
    events: list[dict[str, Any]] = field(default_factory=list)

    def note(self, what: str, **data: object) -> None:
        entry = {"t": stamp(), "event": what, **data}
        self.events.append(entry)
        print(json.dumps(entry), flush=True)

    def q(self, sql: str) -> list[dict[str, Any]]:
        out = docker(["exec", "-i", self.container, "python", "-", "q", sql], self.rvdb)
        if out.returncode != 0:
            raise RuntimeError(out.stderr.decode(errors="replace").strip())
        rows: list[dict[str, Any]] = json.loads(out.stdout)
        return rows

    def offsets(self) -> dict[str, Any]:
        # Only int() values reach this SQL.
        sql = (
            "SELECT missing_page_offset AS m, cutoff_page_offset AS c, "  # noqa: S608
            "upgrade_item_offset AS i, upgrade_series_offset AS s, search_order, "
            "missing_enabled, cutoff_enabled, upgrade_enabled, cooldown_days, batch_size, "
            "sleep_interval_mins, upgrade_hourly_cap, updated_at "
            f"FROM instances WHERE id = {int(self.iid)}"
        )
        return self.q(sql)[0]

    def running(self) -> bool:
        out = docker(["inspect", "-f", "{{.State.Status}}", self.container])
        return out.stdout.decode(errors="replace").strip() == "running"

    def counts(self) -> dict[str, int]:
        out = docker(["logs", "--since", self.since, self.container])
        text = (out.stdout + out.stderr).decode(errors="replace")
        tag = f"[{self.name}] "
        lines = [line for line in text.splitlines() if tag in line]
        return {k: sum(m in line for line in lines) for k, m in MARKERS.items()}

    def wait_count(self, key: str, above: int, cap: float) -> int | None:
        deadline = time.monotonic() + cap
        while time.monotonic() < deadline:
            n = self.counts()[key]
            if n > above:
                return n
            if not self.running():
                self.note("container stopped", container=self.container)
                return None
            time.sleep(1)
        return None

    def first_searched_after(self, base_id: int) -> dict[str, Any] | None:
        deadline = time.monotonic() + FIRST_ROW_CAP
        while time.monotonic() < deadline:
            # Only int() values reach this SQL.
            rows = self.q(
                "SELECT id, cycle_id, cycle_trigger, timestamp, search_kind FROM search_log "  # noqa: S608
                f"WHERE id > {int(base_id)} AND instance_id = {int(self.iid)} "
                "AND action = 'searched' ORDER BY id LIMIT 1"
            )
            if rows:
                return rows[0]
            time.sleep(0.3)
        return None


def docker(args: list[str], stdin: bytes | None = None) -> subprocess.CompletedProcess[bytes]:
    # Fixed docker CLI arguments, no shell.
    return subprocess.run(["docker", *args], input=stdin, capture_output=True, check=False)  # noqa: S603, S607


def login(page: Page, base: str) -> None:
    page.goto(f"{base}/login")
    page.fill('input[name="username"]', "admin")
    page.fill('input[name="password"]', os.environ["RV_PASS"])
    page.click('button[type="submit"]')
    page.wait_for_load_state("networkidle")
    if "/login" in page.url:
        raise RuntimeError("login failed: is RV_PASS the password this database was set up with?")


def click_run_now(dash: Page, iid: int) -> int:
    button = f'button[data-run-now-btn][data-instance-id="{iid}"]'
    with dash.expect_response(lambda r: r.url.endswith(f"/api/instances/{iid}/run-now")) as resp:
        dash.click(button)
    return resp.value.status


def do_reset(page: Page) -> dict[str, Any]:
    page.click("#admin-toggle")
    button = page.locator('[data-confirm-reset="instances"]')
    button.wait_for(state="visible", timeout=5000)
    # The dropdown and the dialog animate in; a click during the animation can miss.
    page.wait_for_timeout(400)
    button.click()
    go = page.locator("#confirm-go")
    go.wait_for(state="visible", timeout=5000)
    page.wait_for_timeout(400)
    with page.expect_response(lambda r: "/settings/admin/reset-instances" in r.url) as resp:
        go.click()
    return {"reset_status": resp.value.status}


def do_save(page: Page, iid: int, upgrade_off: bool) -> dict[str, Any]:
    page.click(f'button[hx-get$="/settings/instances/{iid}/edit"]')
    page.wait_for_selector("#add-instance-modal-content form", timeout=10000)
    page.wait_for_load_state("networkidle")
    result: dict[str, Any] = {}
    if upgrade_off:
        box = page.locator('#add-instance-modal-content input[name="upgrade_enabled"]')
        box.set_checked(False)
        result["upgrade_box_checked"] = box.is_checked()
    with page.expect_response(lambda r: "/settings/instances/test-connection" in r.url) as tr:
        page.click("#instance-test-connection-btn")
    result["test_status"] = tr.value.status
    page.wait_for_function(
        "() => !document.getElementById('instance-submit-btn').disabled", timeout=15000
    )
    with page.expect_response(
        lambda r: r.request.method == "POST" and r.url.endswith(f"/settings/instances/{iid}")
    ) as sr:
        page.click("#instance-submit-btn")
    result["save_status"] = sr.value.status
    return result


def run(race: Race, action: str, label: str, art: Path) -> int:
    shots = art / "shots"
    button = f'button[data-run-now-btn][data-instance-id="{race.iid}"]'
    with sync_playwright() as p:
        browser = p.chromium.launch()
        context = browser.new_context(viewport={"width": 1400, "height": 1000})
        dash = context.new_page()
        login(dash, race.base)
        dash.wait_for_selector(button, timeout=15000)
        settings = context.new_page()
        settings.goto(f"{race.base}/settings")
        settings.wait_for_load_state("networkidle")

        base_id = int(race.q("SELECT COALESCE(MAX(id), 0) AS n FROM search_log")[0]["n"])
        before = race.counts()
        start = race.offsets()
        race.note("before run now", base_id=base_id, offsets=start, counts=before)
        if not start["upgrade_enabled"]:
            race.note("abort: Upgrade is off, so the cycle-end marker would never come")
            return 2

        race.note("run now clicked", status=click_run_now(dash, race.iid))
        dash.screenshot(path=str(shots / f"midcycle-{label}-dash-click.png"))

        if action == "double-run":
            dash.wait_for_function(
                f"() => !document.querySelector('{button}').disabled", timeout=15000
            )
            race.note("second run now clicked", status=click_run_now(dash, race.iid))
            race.note("first searched row", row=race.first_searched_after(base_id))
            end = race.wait_count("upgrade_end", before["upgrade_end"], CYCLE_END_CAP)
            race.note("cycle end", count=end, offsets=race.offsets(), counts=race.counts())
            if end is None:
                return 4
            again = race.wait_count("cycle_start", before["cycle_start"] + 1, 20)
            race.note("another cycle started within 20 s", count=again, counts=race.counts())
            if again is not None:
                end2 = race.wait_count("upgrade_end", before["upgrade_end"] + 1, CYCLE_END_CAP)
                race.note("second cycle end", count=end2, offsets=race.offsets())
        else:
            first = race.first_searched_after(base_id)
            race.note("first searched row", row=first)
            if first is None:
                return 3
            race.note("offsets at the first searched row", offsets=race.offsets())
            if action == "reset":
                outcome = do_reset(settings)
            else:
                outcome = do_save(settings, race.iid, upgrade_off=action == "upgrade-off")
            race.note("action done", outcome=outcome, offsets=race.offsets(), counts=race.counts())
            settings.wait_for_timeout(700)
            settings.screenshot(path=str(shots / f"midcycle-{label}-settings-after-action.png"))
            end = race.wait_count("upgrade_end", before["upgrade_end"], CYCLE_END_CAP)
            race.note("cycle end", count=end, offsets=race.offsets())
            if end is None:
                return 4

        time.sleep(1.5)
        race.note("final", offsets=race.offsets(), counts=race.counts())
        dash.reload()
        dash.wait_for_load_state("networkidle")
        dash.screenshot(path=str(shots / f"midcycle-{label}-dash-end.png"), full_page=True)
        browser.close()
    return 0


def main() -> int:
    if len(sys.argv) not in (5, 6) or sys.argv[1] not in ACTIONS:
        print(__doc__, file=sys.stderr)
        return 2
    action, label, container, base = sys.argv[1:5]
    iid = int(sys.argv[5]) if len(sys.argv) == 6 else 1
    art = Path(os.environ["RV_ART"])
    race = Race(
        container=container,
        base=base.rstrip("/"),
        iid=iid,
        rvdb=(Path(os.environ["RV_BIN"]) / "rvdb.py").read_bytes(),
    )
    # Only int() values reach this SQL.
    race.name = race.q(f"SELECT name FROM instances WHERE id = {int(iid)}")[0]["name"]  # noqa: S608
    out = art / "logs" / f"midcycle-{label}.json"
    rc = 1
    try:
        rc = run(race, action, label, art)
    finally:
        out.write_text(json.dumps(race.events, indent=1))
        print(f"midcycle: events in {out}, exit {rc}", flush=True)
    return rc


if __name__ == "__main__":
    sys.exit(main())
