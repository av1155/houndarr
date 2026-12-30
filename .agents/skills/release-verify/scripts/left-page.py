"""Leave a page while Run now is on its way, and click a menu link after signing out elsewhere;
come back with Back each time and judge what the kept page shows.

    uv run --frozen --group e2e python left-page.py TARGET PORT ENGINE [--udid UDID] [--control]

TARGET is a server that is set up with RV_PASS and has one enabled instance on a reachable mock;
left-page.sh starts one. The browser opens PORT, a free port on 127.0.0.1, where phone-proxy.py's
proxy holds each POST back for 1.5 s, so Run now is still open when the page is left. ENGINE is
safari (this Mac's) or iphone (Safari on the booted simulator --udid names): no other browser fails
a request because its page is left.

Pass: both pages came out of the browser's page cache; Run now left no message and its button reads
"Run now"; signed out elsewhere, the click and Back both show the sign-in page and nothing else.
With --control, for an app.js without the lines that see to it, pass means that both faults show.
Prints one line per part, then "left-page-ENGINE: PASS|FAIL|INCONCLUSIVE|NOT RUN".
Exit: 0 PASS, 2 usage, 3 INCONCLUSIVE (a page was not kept, the run broke off or the control showed
no fault), 4 NOT RUN (no Safari, or its remote automation is off), 6 FAIL.
"""

import argparse
import contextlib
import importlib
import json
import os
import signal
import sys
import threading
import time
from http.server import ThreadingHTTPServer
from typing import Any
from urllib.parse import urlsplit

AWAY = "/api/health"
UNREACHABLE = "Could not reach Houndarr"
SIGN_IN_PAGE = {"path": "/login", "menu": 0, "signInForm": 1, "dimmed": 0}

RUN_NOW_AND_LEAVE = """
localStorage.removeItem('rv-left');
const seen = {kept: null, messages: [], labels: []};
const add = (list, item) => { if (!list.includes(item)) list.push(item); };
const look = () => {
  const toast = document.getElementById('toast');
  add(seen.messages, toast.hidden ? '' : toast.textContent.trim().replace(/\\s+/g, ' '));
  add(seen.labels, document.querySelector('.dash-run-now').textContent.trim());
};
addEventListener('pageshow', (event) => {
  seen.kept = event.persisted;
  look();
  const timer = setInterval(look, 20);
  setTimeout(() => {
    clearInterval(timer);
    localStorage.setItem('rv-left', JSON.stringify(seen));
  }, 3000);
});
const button = document.querySelector('.dash-run-now');
if (button.disabled) throw new Error('Run now is disabled');
button.click();
setTimeout(() => { location.href = 'AWAY'; }, 300);
""".replace("AWAY", AWAY)

SIGN_OUT_AND_CLICK = """
localStorage.removeItem('rv-kept');
addEventListener('pageshow', (event) => {
  localStorage.setItem('rv-kept', String(event.persisted));
});
fetch('/logout', {method: 'POST'}).then(() => {
  document.querySelector('.pill-nav a[data-shell-route="/logs"]').click();
});
"""

STATE = """return JSON.stringify({
  path: location.pathname,
  menu: document.querySelectorAll('.pill-nav').length,
  signInForm: document.querySelectorAll('input[name="username"]').length,
  dimmed: document.querySelectorAll('.is-shell-loading').length,
})"""


def run_now_then_leave(driver: Any, front: str) -> dict[str, Any]:
    driver.goto(f"{front}/rv/go?delay=1500&to=/")
    time.sleep(1.5)
    driver.run(RUN_NOW_AND_LEAVE)
    time.sleep(1)
    away = driver.run("return location.pathname")
    driver.run("setTimeout(() => history.back(), 50)")
    for _ in range(32):
        time.sleep(0.25)
        with contextlib.suppress(RuntimeError):
            if text := driver.run("return localStorage.getItem('rv-left')"):
                return {"away": away, **json.loads(text)}
    return {"away": away, "kept": None, "messages": [], "labels": []}


def signed_out_then_back(driver: Any, front: str) -> dict[str, Any]:
    driver.goto(f"{front}/rv/go?delay=0&to=/settings")
    time.sleep(2)
    driver.run(SIGN_OUT_AND_CLICK)
    time.sleep(2.5)
    clicked = json.loads(driver.run(STATE))
    driver.run("setTimeout(() => history.back(), 50)")
    time.sleep(3)
    back = json.loads(driver.run(STATE))
    kept = driver.run("return localStorage.getItem('rv-kept')")
    return {"kept": kept == "true", "after_click": clicked, "after_back": back}


def run_now_ok(seen: dict[str, Any], control: bool) -> bool:
    if control:
        return any(text.startswith(UNREACHABLE) for text in seen["messages"])
    return seen["away"] == AWAY and seen["messages"] == [""] and seen["labels"] == ["Run now"]


def signed_out_ok(seen: dict[str, Any], control: bool) -> bool:
    if control:
        return seen["after_back"]["path"] != "/login" and seen["after_back"]["dimmed"] > 0
    return seen["after_click"] == SIGN_IN_PAGE == seen["after_back"]


PARTS = [
    ("Run now, then leave", run_now_then_leave, run_now_ok),
    ("signed out elsewhere, then Back", signed_out_then_back, signed_out_ok),
]


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("target")
    parser.add_argument("port", type=int)
    parser.add_argument("engine", choices=("safari", "iphone"))
    parser.add_argument("--udid", default="")
    parser.add_argument("--control", action="store_true")
    args = parser.parse_args()
    if not os.environ.get("RV_PASS") or (args.engine == "iphone") != bool(args.udid):
        print("left-page: needs RV_PASS, and --udid with iphone only", file=sys.stderr)
        return 2
    label = f"left-page-{args.engine}{'-control' if args.control else ''}"
    cache, proxy = importlib.import_module("page-cache"), importlib.import_module("phone-proxy")
    # A killed run still has to close its browser: Safari takes one automation window at a time.
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(3))
    proxy.REPORTER = b""
    proxy.Proxy.target = urlsplit(args.target).netloc
    server = ThreadingHTTPServer(("127.0.0.1", args.port), proxy.Proxy)
    # A page that was left has closed its connection by the time its late answer comes.
    server.handle_error = lambda *_: None  # type: ignore[method-assign]
    threading.Thread(target=server.serve_forever, daemon=True).start()
    front = f"http://127.0.0.1:{args.port}"
    try:
        driver = cache.SafariDriver(args.udid)
    except (OSError, RuntimeError) as error:
        missing = cache.cannot_run(error)
        print(f"{label}: {'NOT RUN' if missing else 'INCONCLUSIVE'} ({cache.brief(error)})")
        return 4 if missing else 3
    failed = False
    unproven = ""
    try:
        for name, part, judge in PARTS:
            seen = part(driver, front)
            if seen["kept"] is not True:
                unproven = f"{name}: Safari did not keep the page"
                verdict = "??  "
            elif judge(seen, args.control):
                verdict = "PASS"
            else:
                failed = True
                verdict = "FAIL"
            print(f"{verdict}  {name}: {json.dumps(seen, ensure_ascii=False)}")
    except (OSError, RuntimeError, ValueError) as error:
        unproven = cache.brief(error)
    finally:
        driver.close()
    if failed and not args.control:
        print(f"{label}: FAIL")
        return 6
    if failed or unproven:
        print(f"{label}: INCONCLUSIVE ({unproven or 'a fault the control must show did not show'})")
        return 3
    print(f"{label}: PASS")
    return 0


if __name__ == "__main__":
    sys.exit(main())
