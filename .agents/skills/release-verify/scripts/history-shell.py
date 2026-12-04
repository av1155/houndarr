"""Walk Dashboard, Logs and Settings through the nav, then Back, Forward and a reload, and
report whether the app shell survives each step.

    uv run --frozen --group e2e python history-shell.py BASE LABEL [--engine NAME] [--poll-wait S]

Run it from $RV_WT after sourcing rv.sh, which exports RV_PASS and RV_ART. BASE is the browser
base URL with any URL base, for example "$(rv_bhost pass 18)/houndarr"; LABEL names the
evidence files. --engine is chromium (default), firefox or webkit. --poll-wait is how long to
stay on Settings after leaving Logs through the nav (default 40 s, above the Logs page's 30 s
head poll). About a minute and a half.

Writes $RV_ART/logs/history-LABEL.json and $RV_ART/shots/history-LABEL-NN-STEP.png, prints one
JSON line per step, then "history-LABEL: PASS|FAIL|INCONCLUSIVE".
Pass: after login and after every nav, Back, Forward and reload step the page has the header
nav, the Log out button and #app-content, the path is the one history should restore, the
content's page key matches it, and the title equals the content's data-page-title; and no
/api/logs/head request goes out while Settings is shown after Logs was left, beside a control
of at least one head request while Logs was shown.
Exit: 0 PASS, 1 FAIL, 2 usage, 3 INCONCLUSIVE (login refused or a step could not run).
"""

import argparse
import contextlib
import json
import os
import sys
import time
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from playwright.sync_api import Error as PlaywrightError
from playwright.sync_api import Page, Request, sync_playwright

KEYS = {"/": "dashboard", "/logs": "logs", "/settings": "settings"}
NAV = ("/", "/logs", "/settings")
HISTORY = (
    ("back", "/logs"),
    ("back", "/"),
    ("forward", "/logs"),
    ("forward", "/settings"),
    ("back", "/logs"),
)

STATE_JS = """
(mark) => {
  const marker = document.querySelector('#app-content [data-page-key]');
  const titled = document.querySelector('#app-content [data-page-title]');
  const first = document.body.firstElementChild;
  return {
    pathname: location.pathname,
    title: document.title,
    headerNav: !!document.querySelector('header nav'),
    logoutButton: !!document.querySelector('button.nav-logout'),
    appContent: !!document.getElementById('app-content'),
    pageKey: marker ? marker.dataset.pageKey : null,
    pageTitle: titled ? titled.dataset.pageTitle : null,
    bodyFirstChild: first ? first.tagName.toLowerCase() : null,
    sameDocument: window.__rvMark === mark,
    openDialogs: document.querySelectorAll('dialog[open]').length,
  };
}
"""


def utc() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())


def path_of(url: str) -> str:
    return urlsplit(url).path or "/"


class Walk:
    def __init__(self, page: Page, base: str, label: str, shots: Path) -> None:
        self.page = page
        self.base = base.rstrip("/")
        self.prefix = urlsplit(self.base).path.rstrip("/")
        self.label = label
        self.shots = shots
        self.mark = ""
        self.requests: list[tuple[str, Request]] = []
        self.console: list[str] = []
        self.steps: list[dict[str, Any]] = []
        self.problems: list[str] = []
        self.nav_windows: dict[str, tuple[int, int]] = {}

    def relative(self, pathname: str) -> str:
        rel = pathname[len(self.prefix) :] if pathname.startswith(self.prefix) else pathname
        return rel.rstrip("/") or "/"

    def describe(self, start: int) -> list[dict[str, Any]]:
        out = []
        for stamp, req in self.requests[start:]:
            if req.resource_type not in ("document", "xhr", "fetch"):
                continue
            headers = req.headers
            item: dict[str, Any] = {
                "t_utc": stamp,
                "method": req.method,
                "path": path_of(req.url),
                "hx-request": headers.get("hx-request"),
                "hx-history-restore-request": headers.get("hx-history-restore-request"),
            }
            resp = req.response()
            if resp is not None:
                item["status"] = resp.status
                try:
                    item["body_has_html_tag"] = b"<html" in resp.body()
                except PlaywrightError as err:
                    item["body_error"] = str(err)[:120]
            out.append(item)
        return out

    def record(self, name: str, start: int, want: str) -> None:
        with contextlib.suppress(PlaywrightError):
            self.page.wait_for_load_state("networkidle", timeout=10000)
        state = self.page.evaluate(STATE_JS, self.mark)
        rel = self.relative(state["pathname"])
        problems = [k for k in ("headerNav", "logoutButton", "appContent") if not state[k]]
        if rel != want:
            problems.append(f"path {rel}, want {want}")
        if state["pageKey"] != KEYS.get(want):
            problems.append(f"page key {state['pageKey']}, want {KEYS.get(want)}")
        if not state["pageTitle"] or state["title"] != state["pageTitle"]:
            problems.append(f"title {state['title']!r}, content says {state['pageTitle']!r}")
        shot = self.shots / f"history-{self.label}-{len(self.steps):02d}-{name}.png"
        self.page.screenshot(path=str(shot))
        state.update(
            step=name,
            t_utc=utc(),
            want=want,
            shell_ok=not problems,
            problems=problems,
            requests=self.describe(start),
            screenshot=str(shot),
        )
        self.steps.append(state)
        self.problems += [f"{name}: {p}" for p in problems]
        print(json.dumps({k: state[k] for k in ("step", "pathname", "shell_ok", "problems")}))

    def login(self, password: str) -> bool:
        self.page.goto(f"{self.base}/login")
        self.page.fill("input[name=username]", "admin")
        self.page.fill("input[name=password]", password)
        with self.page.expect_navigation(timeout=15000):
            self.page.click("button[type=submit]")
        if self.relative(path_of(self.page.url)) == "/login":
            return False
        self.mark = self.page.evaluate("() => (window.__rvMark = String(Date.now()))")
        return True

    def nav(self, route: str) -> None:
        start = len(self.requests)
        key = KEYS[route]
        self.page.locator(f'.pill-nav a[data-shell-route="{route}"]').click(timeout=10000)
        self.page.wait_for_function(
            "k => { const el = document.querySelector('#app-content [data-page-key]');"
            " return el && el.dataset.pageKey === k; }",
            arg=key,
            timeout=10000,
        )
        self.page.wait_for_timeout(400)
        self.nav_windows[key] = (start, len(self.requests))
        self.record(f"nav-{key}", start, route)

    def head_polls(self, wait_s: int) -> dict[str, Any]:
        start = len(self.requests)
        # Control: Logs polls the head as soon as it loads, so its nav step sent one.
        logs_from, logs_to = self.nav_windows.get(KEYS["/logs"], (0, 0))
        on_logs = sum(
            1
            for _, req in self.requests[logs_from:logs_to]
            if path_of(req.url).endswith("/api/logs/head")
        )
        if not on_logs:
            self.problems.append(
                "head poll control: no /api/logs/head request while Logs was shown"
            )
        self.page.wait_for_timeout(wait_s * 1000)
        polls = [
            stamp
            for stamp, req in self.requests[start:]
            if path_of(req.url).endswith("/api/logs/head")
        ]
        if polls:
            self.problems.append(f"head poll: {len(polls)} /api/logs/head request(s) on Settings")
        return {
            "waited_s": wait_s,
            "on": self.relative(path_of(self.page.url)),
            "head_polls_while_on_logs": on_logs,
            "head_polls": polls,
        }

    def history(self, direction: str, want: str, index: int) -> None:
        start = len(self.requests)
        if direction == "back":
            self.page.go_back(timeout=10000)
        else:
            self.page.go_forward(timeout=10000)
        self.page.wait_for_timeout(1500)
        self.record(f"{direction}-{index}", start, want)


def run(args: argparse.Namespace, password: str, art: Path) -> tuple[str, dict[str, Any]]:
    results: dict[str, Any] = {"base": args.base, "label": args.label, "started": utc()}
    with sync_playwright() as pw:
        browser = getattr(pw, args.engine).launch(headless=True)
        results["engine"] = f"{args.engine} {browser.version}"
        context = browser.new_context(viewport={"width": 1280, "height": 800})
        page = context.new_page()
        walk = Walk(page, args.base, args.label, art / "shots")
        page.on("request", lambda req: walk.requests.append((utc(), req)))
        page.on("console", lambda msg: walk.console.append(f"{msg.type}: {msg.text}"[:200]))
        page.on("pageerror", lambda err: walk.console.append(f"pageerror: {err}"[:200]))
        verdict = "INCONCLUSIVE"
        try:
            if not walk.login(password):
                results["error"] = "login refused"
            else:
                walk.record("login-landing", 0, "/")
                for route in NAV:
                    walk.nav(route)
                results["poll_check"] = walk.head_polls(args.poll_wait)
                print(json.dumps({"poll_check": results["poll_check"]}))
                for index, (direction, want) in enumerate(HISTORY, start=1):
                    walk.history(direction, want, index)
                start = len(walk.requests)
                page.reload()
                walk.record("reload", start, "/logs")
                verdict = "FAIL" if walk.problems else "PASS"
        except PlaywrightError as err:
            results["error"] = str(err).splitlines()[0][:300]
        results.update(steps=walk.steps, problems=walk.problems, console=walk.console)
        browser.close()
    return verdict, results


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("base")
    parser.add_argument("label")
    parser.add_argument("--engine", choices=("chromium", "firefox", "webkit"), default="chromium")
    parser.add_argument("--poll-wait", type=int, default=40)
    args = parser.parse_args()
    password = os.environ.get("RV_PASS", "")
    art = Path(os.environ.get("RV_ART", ""))
    if not password or not os.environ.get("RV_ART") or not art.is_dir():
        print("history-shell: source rv.sh first (RV_PASS and RV_ART)", file=sys.stderr)
        return 2
    (art / "shots").mkdir(exist_ok=True)
    (art / "logs").mkdir(exist_ok=True)
    verdict, results = run(args, password, art)
    out = art / "logs" / f"history-{args.label}.json"
    out.write_text(json.dumps(results, indent=1))
    for problem in results["problems"]:
        print(f"FAIL  {problem}")
    if "error" in results:
        print(f"error: {results['error']}")
    print(f"evidence: {out}")
    print(f"history-{args.label}: {verdict}")
    return {"PASS": 0, "FAIL": 1}.get(verdict, 3)


if __name__ == "__main__":
    sys.exit(main())
