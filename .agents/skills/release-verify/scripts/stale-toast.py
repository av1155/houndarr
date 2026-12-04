"""Run now on a stale dashboard right after the master key is lost.

    uv run --frozen --group e2e python stale-toast.py CONTAINER VOLUME BASE HEALTH INSTANCE_ID

Run from RV_WT. CONTAINER is a running, healthy Houndarr container whose API keys all decrypt,
VOLUME its data volume, BASE its browser URL (rv_bhost LABEL OFFSET), HEALTH its /api/health
URL (rv_url OFFSET + /api/health) and INSTANCE_ID an enabled instance whose card has Run now.
CONTAINER and VOLUME must start with RV_PREFIX. Reads RV_PASS, RV_ART, RV_IMAGE, RV_TMP and
RV_PREFIX from the environment (rv.sh exports them).

Opens the dashboard, waits for a status poll, then: docker stop -t 30 CONTAINER, removes the
key file from VOLUME (never reading it), writes $RV_TMP/since-CONTAINER as rv_start does,
docker start CONTAINER, polls HEALTH until it answers (at most 60 s, ending early when the
container is no longer running), and clicks Run now on the card before
the next 30 s poll redraws it. Records the Run now response, the toast, and the card after
the next poll. Screenshots go to $RV_ART/shots/stale-toast-*.png. Prints one JSON object; the
scenario file judges it. When a poll answered between the restart and the click
(polls_answered_before_click > 0) or the button was already disabled, the click no longer
tests a stale card: run again.

Exit: 0 when every step ran, 1 when a step failed (the JSON then holds an "error" entry),
2 on bad arguments.
"""

import json
import os
import subprocess
import sys
import time
import urllib.request
from datetime import UTC, datetime
from pathlib import Path

from playwright.sync_api import Error as PlaywrightError
from playwright.sync_api import Locator, Page, Response, sync_playwright

USAGE = "usage: stale-toast.py CONTAINER VOLUME BASE HEALTH INSTANCE_ID"


def _utc() -> str:
    return datetime.now(UTC).strftime("%H:%M:%S.%f")[:-3]


def _docker(*args: str, timeout: int = 90) -> None:
    # Fixed argv, no shell: the docker CLI with this run's own names.
    subprocess.run(  # noqa: S603
        ["docker", *args],  # noqa: S607
        check=True,
        capture_output=True,
        timeout=timeout,
    )


def _status(container: str) -> str:
    # Fixed argv, no shell: the docker CLI with this run's own container name.
    done = subprocess.run(  # noqa: S603
        ["docker", "inspect", "-f", "{{.State.Status}}", container],  # noqa: S607
        capture_output=True,
        text=True,
        check=False,
        timeout=15,
    )
    return done.stdout.strip() or "missing"


def _health_ok(url: str) -> bool:
    try:
        # A local http:// URL the caller built with rv_url.
        with urllib.request.urlopen(url, timeout=2) as resp:  # noqa: S310
            return bool(resp.status == 200)
    except OSError:
        return False


def _card(page: Page, iid: str) -> Locator:
    return page.locator("article", has=page.locator(f'button[data-instance-id="{iid}"]'))


def _card_state(page: Page, iid: str) -> dict[str, object]:
    card = _card(page, iid)
    return {
        "run_now_disabled": card.locator("button.dash-run-now").is_disabled(),
        "pill": " ".join(card.locator(".dash-pill").first.inner_text().split()),
    }


def _run(args: list[str], out: dict[str, object], events: list[str]) -> None:
    container, volume, base, health, iid = args
    base = base.rstrip("/")
    shots = Path(os.environ["RV_ART"]) / "shots"
    shots.mkdir(parents=True, exist_ok=True)
    since_file = Path(os.environ["RV_TMP"]) / f"since-{container}"
    polls: list[float] = []

    def note(msg: str) -> None:
        events.append(f"{_utc()} {msg}")

    def on_response(resp: Response) -> None:
        if "/api/status" in resp.url:
            polls.append(time.monotonic())

    with sync_playwright() as p:
        browser = p.chromium.launch()
        try:
            page = browser.new_context(viewport={"width": 1280, "height": 900}).new_page()
            page.goto(f"{base}/login")
            page.fill('input[name="username"]', "admin")
            page.fill('input[name="password"]', os.environ["RV_PASS"])
            page.click('button[type="submit"]')
            page.wait_for_load_state("networkidle")
            if "/login" in page.url:
                raise RuntimeError(
                    "login failed: is RV_PASS the password this database was set up with?"
                )
            page.goto(f"{base}/")
            page.wait_for_load_state("networkidle")
            _card(page, iid).wait_for(timeout=15000)
            out["before"] = _card_state(page, iid)
            page.on("response", on_response)
            note("dashboard loaded; waiting for a status poll")
            page.wait_for_event(
                "response", predicate=lambda r: "/api/status" in r.url, timeout=40000
            )
            poll_at = time.monotonic()
            note(f"status poll answered; docker stop -t 30 {container}")
            _docker("stop", "-t", "30", container)
            note("stopped; removing the key file")
            image = os.environ["RV_IMAGE"]
            rm_key = ["-c", "rm /data/houndarr.masterkey"]
            _docker("run", "--rm", "-v", f"{volume}:/data", "--entrypoint", "sh", image, *rm_key)
            since_file.write_text(datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ") + "\n")
            _docker("start", container)
            restarted_at = time.monotonic()
            note("started; polling health")
            deadline = time.monotonic() + 60
            while not _health_ok(health) and time.monotonic() < deadline:
                state = _status(container)
                if state != "running":
                    out["container_state"] = state
                    note(f"container is {state}; health wait ended")
                    break
                time.sleep(0.25)
            out["health_ok"] = _health_ok(health)
            note(f"health answered: {out['health_ok']}")
            if not out["health_ok"]:
                out["error"] = "the container never answered health after the restart"
                return
            out["secs_since_poll_at_click"] = round(time.monotonic() - poll_at, 1)
            out["polls_answered_before_click"] = sum(1 for t in polls if t > restarted_at)
            out["stale"] = _card_state(page, iid)
            button = _card(page, iid).locator("button.dash-run-now")
            with page.expect_response(lambda r: "/run-now" in r.url, timeout=15000) as info:
                button.click()
            note("Run now clicked")
            out["run_now_http"] = info.value.status
            out["run_now_body"] = info.value.text()
            page.wait_for_selector("#toast:not([hidden])", timeout=8000)
            page.wait_for_timeout(400)
            out["toast"] = " ".join(page.locator("#toast .toast__label").inner_text().split())
            note("toast visible")
            page.screenshot(path=str(shots / "stale-toast-toast.png"))
            page.wait_for_event(
                "response", predicate=lambda r: "/api/status" in r.url, timeout=40000
            )
            page.wait_for_timeout(800)
            out["after_poll"] = _card_state(page, iid)
            note("next poll redrew the card")
            page.screenshot(path=str(shots / "stale-toast-after-poll.png"), full_page=True)
        finally:
            browser.close()


def main() -> int:
    if len(sys.argv) != 6 or not sys.argv[5].isdigit():
        print(USAGE, file=sys.stderr)
        return 2
    for key in ("RV_PASS", "RV_ART", "RV_IMAGE", "RV_TMP", "RV_PREFIX"):
        if not os.environ.get(key):
            print(f"stale-toast.py: {key} is not set; source rv.sh first", file=sys.stderr)
            return 2
    prefix = os.environ["RV_PREFIX"]
    if not (sys.argv[1].startswith(prefix) and sys.argv[2].startswith(prefix)):
        print(f"stale-toast.py: CONTAINER and VOLUME must start with {prefix}", file=sys.stderr)
        return 2
    out: dict[str, object] = {}
    events: list[str] = []
    rc = 0
    try:
        _run(sys.argv[1:], out, events)
    except (PlaywrightError, subprocess.SubprocessError, OSError, RuntimeError) as exc:
        out["error"] = f"{type(exc).__name__}: {(str(exc).splitlines() or [''])[0]}"
    if "error" in out:
        rc = 1
    out["events"] = events
    print(json.dumps(out, indent=1))
    return rc


if __name__ == "__main__":
    sys.exit(main())
