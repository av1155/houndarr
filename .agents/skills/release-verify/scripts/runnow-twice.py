"""Run now clicked a second time while its card still shows Queued.

    uv run --frozen --group e2e python runnow-twice.py BASE --id N [--shot-prefix NAME]

Run from RV_WT. BASE is the server's browser URL (rv_bhost LABEL OFFSET); --id is an enabled
instance whose dashboard card has Run now. Reads RV_PASS and RV_ART from the environment (rv.sh
exports them).

Opens the dashboard as admin, instruments the card, and waits for a status poll so no 30 s
redraw lands inside the runs. Run A clicks Run now, waits until the label reads Queued, waits
500 ms and clicks again. Run B does the same with the second request held 2.5 s in the page
before it is sent, which keeps the second request in flight while the first one's Queued hold
would end. An in-page sampler records every label change every 10 ms, and htmx listeners record
each Run now request's start and end. For each run the summary lists the labels seen while the
second request was in flight and the first label after its response. The held screenshot goes
to $RV_ART/shots/<prefix>-held.png. Prints one JSON object of observations; the scenario file
judges them.

Exit: 0 when both runs ran, 1 when a step failed (the JSON holds an "error" entry and whatever
ran before it), 2 on bad arguments or a missing environment variable.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from playwright.sync_api import Error as PlaywrightError
from playwright.sync_api import Locator, Page, sync_playwright

USER = "admin"

INSTRUMENT = """
(id) => {
  window.__rvEvents = [];
  const t0 = performance.now();
  const now = () => Math.round(performance.now() - t0);
  const sel = `button.dash-run-now[data-instance-id="${id}"]`;
  let last = null;
  const snap = force => {
    const b = document.querySelector(sel);
    const span = b ? b.querySelector('[data-run-now-label]') : null;
    const text = span ? span.textContent.trim() : '';
    const l = b ? text + (b.disabled ? '|disabled' : '|enabled') : 'no button';
    if (force || l !== last) {
      last = l;
      window.__rvEvents.push({ t: now(), type: 'label', v: l });
    }
  };
  setInterval(() => snap(false), 10);
  const mine = e => e.detail.elt && e.detail.elt.matches(sel);
  document.body.addEventListener('htmx:beforeRequest', e => {
    if (mine(e)) window.__rvEvents.push({ t: now(), type: 'beforeRequest' });
  });
  document.body.addEventListener('htmx:afterRequest', e => {
    if (!mine(e)) return;
    // A response faster than the 10 ms poll would leave no label inside the request window.
    snap(true);
    const status = e.detail.xhr ? e.detail.xhr.status : 0;
    window.__rvEvents.push({ t: now(), type: 'afterRequest', v: status });
  });
  window.__rvHold = false;
  const open = XMLHttpRequest.prototype.open;
  const send = XMLHttpRequest.prototype.send;
  XMLHttpRequest.prototype.open = function (method, url) {
    this.__rvUrl = String(url);
    return open.apply(this, arguments);
  };
  XMLHttpRequest.prototype.send = function () {
    const args = arguments;
    const xhr = this;
    if (window.__rvHold && /run-now/.test(xhr.__rvUrl)) {
      window.__rvHold = false;
      window.__rvEvents.push({ t: now(), type: 'held' });
      setTimeout(() => {
        window.__rvEvents.push({ t: now(), type: 'released' });
        send.apply(xhr, args);
      }, 2500);
      return;
    }
    return send.apply(xhr, args);
  };
}
"""

QUEUED = """
(id) => {
  const b = document.querySelector(`button.dash-run-now[data-instance-id="${id}"]`);
  const span = b ? b.querySelector('[data-run-now-label]') : null;
  return !!span && span.textContent.trim() === 'Queued';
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


def _summary(events: list[dict[str, Any]]) -> dict[str, Any]:
    befores = [i for i, e in enumerate(events) if e["type"] == "beforeRequest"]
    afters = [i for i, e in enumerate(events) if e["type"] == "afterRequest"]
    if len(befores) < 2 or len(afters) < 2:
        return {"complete": False, "requests_started": len(befores), "requests_ended": len(afters)}
    start, end = befores[1], afters[1]
    return {
        "complete": True,
        "statuses": [events[i].get("v") for i in afters],
        "second_in_flight_ms": events[end]["t"] - events[start]["t"],
        "labels_while_second_in_flight": [
            e["v"] for e in events[start:end] if e["type"] == "label"
        ],
        "first_label_after_second_response": next(
            (e["v"] for e in events[end:] if e["type"] == "label"), None
        ),
    }


def _one_run(
    page: Page, button: Locator, iid: int, *, hold: bool, shot: Path | None = None
) -> dict[str, Any]:
    first = page.evaluate("window.__rvEvents.length")
    button.click(timeout=5000)
    page.wait_for_function(QUEUED, arg=iid, timeout=5000)
    page.wait_for_timeout(500)
    if hold:
        page.evaluate("window.__rvHold = true")
    button.click(timeout=5000)
    if hold:
        page.wait_for_timeout(1200)
        if shot is not None:
            page.screenshot(path=str(shot))
    page.wait_for_timeout(4200 if hold else 3000)
    events: list[dict[str, Any]] = page.evaluate("window.__rvEvents")[first:]
    return {"hold": hold, "summary": _summary(events), "events": events}


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0] if __doc__ else None)
    parser.add_argument("base", help="browser URL, rv_bhost LABEL OFFSET")
    parser.add_argument("--id", type=int, required=True, help="an enabled instance id")
    parser.add_argument("--shot-prefix", default="runnow-twice")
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
                page = browser.new_context(viewport={"width": 1280, "height": 900}).new_page()
                _login(page, args.base, password)
                page.goto(f"{args.base}/")
                page.wait_for_load_state("networkidle")
                button = page.locator(f'button.dash-run-now[data-instance-id="{args.id}"]')
                button.wait_for(timeout=15000)
                page.evaluate(INSTRUMENT, args.id)
                page.wait_for_event(
                    "response", predicate=lambda r: "/api/status" in r.url, timeout=40000
                )
                page.wait_for_timeout(300)
                out["run_a"] = _one_run(page, button, args.id, hold=False)
                out["run_b"] = _one_run(
                    page, button, args.id, hold=True, shot=shots / f"{args.shot_prefix}-held.png"
                )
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
