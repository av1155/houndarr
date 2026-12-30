"""Measure whether Houndarr's pages and dialogs fit an iPhone when an instance has a very long name.

    uv run --frozen --group e2e python phone-fit.py BASE LONG_ID UDID SHOTS

phone-fit.sh starts all of it. BASE is a server set up with RV_PASS whose enabled instance LONG_ID
is named with one word of 54 letters; UDID is a booted simulated iPhone. A script opens each page
and dialog here, so Safari keeps its address bar at full size and shows no keyboard: the least room
a page has without one. phone-walk.py sees the same prompt under a finger, with the bar small.

Pass: no page is wider than the screen, no text or button sticks out of its card, the name stays
clear of its badge, every field is at least 16 px (Safari zooms in on a smaller one), and the
Factory reset prompt opens with both its buttons whole and nothing left to scroll to.
Prints one line per part, then "phone-fit: PASS|FAIL|INCONCLUSIVE". Pictures go to SHOTS.
Exit: 0 PASS, 2 usage, 3 INCONCLUSIVE (no Safari session, or a part broke off), 6 FAIL.
"""

import contextlib
import importlib
import json
import os
import signal
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

HELPERS = """
const wider = () => Math.max(0, document.documentElement.scrollWidth - innerWidth);
// Safari shrinks a page that is too wide, and the window then counts more points than the screen.
const shrunk = () => Math.max(0, innerWidth - screen.width);
const past = (selectors) => {
  const found = new Set();
  document.querySelectorAll(selectors).forEach((box) => {
    const edge = box.getBoundingClientRect();
    if (!edge.width) return;
    box.querySelectorAll('*').forEach((el) => {
      const r = el.getBoundingClientRect();
      if (r.width && (r.right > edge.right + 0.5 || r.left < edge.left - 0.5)) {
        found.add(`${el.tagName} ${el.textContent.trim().replace(/\\s+/g, ' ').slice(0, 30)}`);
      }
    });
  });
  return [...found];
};
const textEnd = (el) => {
  const range = document.createRange();
  range.selectNodeContents(el);
  return Math.max(...[...range.getClientRects()].map((r) => r.right));
};
"""

DASHBOARD = """
return JSON.stringify({
  wider: wider(), shrunk: shrunk(), past: past('#instance-grid article'),
  named: document.querySelector('#instance-grid').textContent.includes('xxxxxxxx'),
});"""

SETTINGS = """
const row = document.getElementById('instance-row-LONG_ID');
const badge = row.querySelector('[data-col="type"] > *').getBoundingClientRect();
const nameEnd = textEnd(row.querySelector('[data-col="name"]'));
const fields = [...document.querySelectorAll('.station-input')];
return JSON.stringify({
  wider: wider(), shrunk: shrunk(),
  past: past('#admin-body .rounded-container, #admin-security form, .neutral-row, .danger-row'),
  nameOverBadge: Math.max(0, Math.round(nameEnd - badge.left)),
  badgePastPage: Math.max(0, Math.round(badge.right - innerWidth)),
  smallFields: fields.filter((e) => parseFloat(getComputedStyle(e).fontSize) < 16).length,
  fields: fields.length,
});"""

PROMPT = """
const panel = document.querySelector('.confirm-dialog__panel');
const box = panel.getBoundingClientRect();
const whole = (el) => {
  const r = el.getBoundingClientRect();
  return r.top >= Math.max(0, box.top) - 1 && r.bottom <= Math.min(innerHeight, box.bottom) + 1;
};
return JSON.stringify({
  title: document.getElementById('confirm-title').textContent.trim(),
  top: Math.round(box.top), bottom: Math.round(box.bottom), window: innerHeight,
  cutOff: Math.max(0, panel.scrollHeight - panel.clientHeight),
  cancelWhole: whole(panel.querySelector('[data-dismiss-confirm]')),
  resetWhole: whole(document.getElementById('confirm-go')),
  past: past('#confirm-form'),
});"""

EDIT = """
const dialog = document.getElementById('add-instance-modal');
return JSON.stringify({
  open: dialog.open, wider: Math.max(0, dialog.scrollWidth - dialog.clientWidth),
  named: document.getElementById('add-instance-modal-subtitle').textContent.includes('xxxxxxxx'),
});"""

HELP = "return JSON.stringify({wider: wider(), shrunk: shrunk(), path: location.pathname});"


class Fit:
    def __init__(self, driver: Any, base: str, long_id: str, udid: str, shots: Path) -> None:
        self.driver, self.base, self.long_id = driver, base, long_id
        self.udid, self.shots = udid, shots
        self.bad = 0

    def shot(self, name: str) -> None:
        subprocess.run(  # noqa: S603
            ["xcrun", "simctl", "io", self.udid, "screenshot", str(self.shots / f"{name}.png")],  # noqa: S607
            check=False,
            capture_output=True,
            timeout=60,
        )

    def judge(self, name: str, script: str, want: dict[str, object]) -> None:
        """Compare what the script reads with *want*; a value *want* leaves out is only printed."""
        seen = json.loads(self.driver.run(HELPERS + script.replace("LONG_ID", self.long_id)))
        self.shot(name.replace(" ", "-"))
        ok = all(seen[key] == value for key, value in want.items())
        self.bad += not ok
        facts = ", ".join(f"{key} {json.dumps(value)}" for key, value in seen.items())
        print(f"{'PASS' if ok else 'FAIL'}  {name}: {facts}", flush=True)

    def click(self, element: str, pause: float = 1.5) -> None:
        self.driver.run(f"{element}.scrollIntoView({{block: 'center'}}); {element}.click()")
        time.sleep(pause)

    def open(self, path: str) -> None:
        self.driver.goto(f"{self.base}{path}")
        time.sleep(1.5)

    def run(self) -> None:
        fits: dict[str, object] = {"wider": 0, "shrunk": 0}
        self.open("/")
        self.judge("dashboard", DASHBOARD, {**fits, "past": [], "named": True})
        self.open("/settings")
        self.click("document.getElementById('admin-toggle')", 1)
        self.driver.run("document.querySelector('.neutral-row').scrollIntoView({block: 'center'})")
        time.sleep(0.5)
        clear = {"past": [], "nameOverBadge": 0, "badgePastPage": 0, "smallFields": 0}
        self.judge("settings", SETTINGS, {**fits, **clear})
        self.click("document.querySelector('[data-confirm-reset=factory]')", 1)
        whole = {"cutOff": 0, "cancelWhole": True, "resetWhole": True, "past": []}
        self.judge("reset prompt", PROMPT, whole)
        self.open("/settings")
        row = f"document.getElementById('instance-row-{self.long_id}')"
        self.click(f"{row}.querySelector('button[hx-get$=\"/edit\"]')")
        self.judge("edit dialog", EDIT, {"open": True, "wider": 0, "named": True})
        self.open("/settings/help")
        self.judge("help page", HELP, {**fits, "path": "/settings/help"})


def main() -> int:
    password = os.environ.get("RV_PASS")
    if len(sys.argv) != 5 or not password:
        print("usage: RV_PASS=... phone-fit.py BASE LONG_ID UDID SHOTS", file=sys.stderr)
        return 2
    base, long_id, udid, shots = sys.argv[1:5]
    Path(shots).mkdir(parents=True, exist_ok=True)
    cache = importlib.import_module("page-cache")
    # A killed run still has to close its browser: Safari takes one automation window at a time.
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(3))
    try:
        driver = cache.SafariDriver(udid)
    except Exception as error:  # noqa: BLE001
        print(f"phone-fit: INCONCLUSIVE (Safari's remote automation: {cache.brief(error)})")
        return 3
    fit = Fit(driver, base.rstrip("/"), long_id, udid, Path(shots))
    stopped = ""
    try:
        if cache.sign_in(driver, fit.base, password):
            fit.run()
        else:
            stopped = "signed out, or no enabled instance on the dashboard"
    except Exception as error:  # noqa: BLE001
        stopped = cache.brief(error)
        with contextlib.suppress(Exception):
            fit.shot("stopped")
    finally:
        driver.close()
    if fit.bad:
        print(f"phone-fit: FAIL ({fit.bad})")
        return 6
    if stopped:
        print(f"phone-fit: INCONCLUSIVE ({stopped})")
        return 3
    print("phone-fit: PASS")
    return 0


if __name__ == "__main__":
    sys.exit(main())
