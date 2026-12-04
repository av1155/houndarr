"""Run now on a stale dashboard after another tab disabled the instance.

    uv run --frozen --group e2e python runnow-refused.py BASE --id N [--shot-prefix NAME]

Run from RV_WT. BASE is the server's browser URL (rv_bhost LABEL OFFSET); --id is an enabled
instance whose dashboard card has Run now. Reads RV_PASS and RV_ART from the environment (rv.sh
exports them). The instance is left disabled; enable it again afterwards.

One browser context, two tabs logged in as admin. Tab B opens the dashboard and waits for a
status poll to answer, since a poll redraws the card as disabled within 30 s. Tab A then
disables the instance on Settings, and tab B clicks the card's Run now at once. Records the
Run now response, every toast and Run now label tab B shows, and how long after the poll the
click came. The screenshot goes to $RV_ART/shots/<prefix>.png. Prints one JSON object of
observations; the scenario file judges them. When secs_since_poll_at_click is 25 or more, or
the button was already disabled, the click did not test a stale card: run again.

Exit: 0 when every step ran, 1 when a step failed (the JSON holds an "error" entry and whatever
ran before it), 2 on bad arguments or a missing environment variable.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import time
from datetime import UTC, datetime
from pathlib import Path

from playwright.sync_api import Error as PlaywrightError
from playwright.sync_api import Page, sync_playwright

USER = "admin"

RECORDER = """
(id) => {
  window.__rvToasts = [];
  window.__rvLabels = [];
  const last = new WeakMap();
  let lastLabel = null;
  setInterval(() => {
    document.querySelectorAll('.toast').forEach(t => {
      const label = t.querySelector('.toast__label');
      const text = label ? label.textContent.trim() : '';
      const key = t.hidden ? '' : text;
      if (last.get(t) !== key) {
        last.set(t, key);
        if (key) window.__rvToasts.push({ text, at: new Date().toISOString() });
      }
    });
    const b = document.querySelector(`button.dash-run-now[data-instance-id="${id}"]`);
    const span = b ? b.querySelector('[data-run-now-label]') : null;
    const text = span ? span.textContent.trim() : '';
    const l = b ? text + (b.disabled ? '|disabled' : '|enabled') : 'no button';
    if (l !== lastLabel) {
      lastLabel = l;
      window.__rvLabels.push({ label: l, at: new Date().toISOString() });
    }
  }, 30);
}
"""


def _utc() -> str:
    return datetime.now(UTC).strftime("%H:%M:%S.%f")[:-3]


def _login(page: Page, base: str, password: str) -> None:
    page.goto(f"{base}/login")
    page.fill('input[name="username"]', USER)
    page.fill('input[name="password"]', password)
    page.click('form:has(input[name="password"]) button[type="submit"]')
    page.wait_for_load_state("networkidle")
    if "/login" in page.url:
        raise RuntimeError("login failed: is RV_PASS the password this database was set up with?")


def _run(
    page_a: Page, page_b: Page, args: argparse.Namespace, shots: Path, out: dict[str, object]
) -> None:
    iid = args.id
    events: list[str] = []
    out["events"] = events
    page_a.goto(f"{args.base}/settings")
    page_a.wait_for_load_state("networkidle")
    toggle = page_a.locator(f"#instance-row-{iid}").get_by_role(
        "button", name="Disable", exact=True
    )
    if not toggle.count():
        raise RuntimeError(f"instance {iid} shows no Disable button: enable it first")

    page_b.goto(f"{args.base}/")
    page_b.wait_for_load_state("networkidle")
    button = page_b.locator(f'button.dash-run-now[data-instance-id="{iid}"]')
    button.wait_for(timeout=15000)
    page_b.evaluate(RECORDER, iid)
    events.append(f"{_utc()} dashboard B loaded; waiting for a status poll")
    page_b.wait_for_event("response", predicate=lambda r: "/api/status" in r.url, timeout=40000)
    poll_at = time.monotonic()
    page_b.wait_for_timeout(300)
    out["b_run_now_disabled_before"] = button.is_disabled()
    events.append(f"{_utc()} poll answered; tab A disables instance {iid}")

    with page_a.expect_response(
        lambda r: (
            r.request.method == "POST" and f"/settings/instances/{iid}/toggle-enabled" in r.url
        ),
        timeout=10000,
    ) as toggled:
        toggle.click(timeout=5000)
    out["a_toggle_http"] = toggled.value.status
    page_a.wait_for_timeout(300)
    out["a_toggle_label_after"] = (
        page_a.locator(f"#instance-row-{iid} td[data-col='actions'] button")
        .first.inner_text()
        .strip()
    )

    out["secs_since_poll_at_click"] = round(time.monotonic() - poll_at, 1)
    out["b_run_now_disabled_at_click"] = button.is_disabled()
    with page_b.expect_response(lambda r: "/run-now" in r.url, timeout=10000) as ran:
        button.click(timeout=5000)
    events.append(f"{_utc()} tab B clicked Run now")
    out["run_now_http"] = ran.value.status
    out["run_now_body"] = ran.value.text()[:200]
    page_b.wait_for_timeout(1500)
    out["b_toasts"] = page_b.evaluate("window.__rvToasts")
    page_b.screenshot(path=str(shots / f"{args.shot_prefix}.png"))
    page_b.wait_for_timeout(1500)
    out["b_labels"] = page_b.evaluate("window.__rvLabels")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0] if __doc__ else None)
    parser.add_argument("base", help="browser URL, rv_bhost LABEL OFFSET")
    parser.add_argument("--id", type=int, required=True, help="an enabled instance id")
    parser.add_argument("--shot-prefix", default="runnow-refused")
    args = parser.parse_args()

    password = os.environ.get("RV_PASS", "")
    art = os.environ.get("RV_ART", "")
    if not (password and art):
        print("RV_PASS and RV_ART must be set (source rv.sh)", file=sys.stderr)
        return 2
    shots = Path(art) / "shots"
    shots.mkdir(parents=True, exist_ok=True)

    out: dict[str, object] = {"start": _utc(), "id": args.id}
    rc = 0
    try:
        with sync_playwright() as pw:
            browser = pw.chromium.launch()
            try:
                context = browser.new_context(viewport={"width": 1280, "height": 900})
                page_a = context.new_page()
                _login(page_a, args.base, password)
                _run(page_a, context.new_page(), args, shots, out)
            finally:
                browser.close()
    except (PlaywrightError, RuntimeError) as exc:
        out["error"] = f"{type(exc).__name__}: {str(exc).splitlines()[0][:300]}"
        rc = 1
    out["end"] = _utc()
    print(json.dumps(out, indent=1))
    return rc


if __name__ == "__main__":
    sys.exit(main())
