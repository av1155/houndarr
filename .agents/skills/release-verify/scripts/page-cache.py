"""Leave Houndarr for another page, come back with Back, and check that the page the browser
kept still works: a menu link, Run now, the password form and an instance button.

    uv run --frozen --group e2e python page-cache.py BASE ENGINE [--udid UDID]

ENGINE is chromium, firefox, safari (this Mac's, through safaridriver) or iphone (Safari on the
booted simulator --udid names). BASE is a server that is set up with RV_PASS and has one enabled
instance on a reachable mock; page-cache.sh and phone-walk.sh start one. About 15 seconds.

A driver can't steer a page Firefox brought back, and in any browser a step of its own could hide
the fault, so the page acts by itself when it returns and stores what it saw.

Prints one line per case, then "page-cache-ENGINE: PASS|FAIL|INCONCLUSIVE|NOT RUN".
Pass: every case came out of the browser's page cache and did its job.
Exit: 0 PASS, 2 usage, 3 INCONCLUSIVE (a page was not kept, a step could not be taken, the browser
was busy or the run broke off), 4 NOT RUN (the browser is not installed, or Safari's remote
automation is off), 6 FAIL. uv and Python themselves exit 1 when they can't run this, which says
nothing about Houndarr.
"""

import argparse
import contextlib
import json
import os
import signal
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.request
from typing import Any

from playwright.sync_api import Error as PlaywrightError
from playwright.sync_api import Page, Playwright, sync_playwright

KEY = "rv-page-cache"
AWAY = "/api/health"

TOGGLE = """[...document.querySelectorAll('#instance-tbody button')]
  .find((button) => /^(Disable|Enable)$/.test(button.textContent.trim()))"""

SWITCH = f"window.__was = {TOGGLE}.textContent; {TOGGLE}.click()"
SWITCHED = f"!!{TOGGLE} && {TOGGLE}.textContent !== window.__was"

# (path, what a person does, the click, true once it worked)
CASES = [
    (
        "/",
        "menu link to Settings",
        "document.querySelector('.pill-nav a[data-shell-route=\"/settings\"]').click()",
        "!!document.querySelector('#app-content [data-page-key=settings]')",
    ),
    (
        "/logs",
        "menu link to the dashboard",
        "document.querySelector('.pill-nav a[data-shell-route=\"/\"]').click()",
        "!!document.querySelector('#app-content [data-page-key=dashboard]')",
    ),
    (
        "/settings",
        "refused password change",
        """const form = document.querySelector('#admin-security form');
           form.current_password.value = 'RvCacheOld1!';
           form.new_password.value = 'RvCacheNew1!';
           form.new_password_confirm.value = 'RvCacheOther1!';
           form.requestSubmit()""",
        "!!document.querySelector('#admin-security .alert')",
    ),
    (
        "/",
        "Run now",
        """const button = document.querySelector('.dash-run-now');
           if (button.disabled) throw 'Run now is disabled, as it is while an instance fails';
           button.click()""",
        "!!document.querySelector('.dash-run-now.is-success')",
    ),
    ("/settings", "instance switched", SWITCH, SWITCHED),
    ("/settings", "and back again", SWITCH, SWITCHED),
]

ON_RETURN = """
localStorage.removeItem(KEY);
addEventListener('pageshow', () => {
  setTimeout(() => {
    try { ACT } catch (error) { localStorage.setItem(KEY, 'error: ' + error); return; }
    const started = Date.now();
    const timer = setInterval(() => {
      const done = DONE;
      if (!done && Date.now() - started < 5000) return;
      clearInterval(timer);
      localStorage.setItem(KEY, done ? 'works' : 'dead');
    }, 100);
  }, 200);
});
"""


class PlaywrightDriver:
    """Chromium or Firefox with the page cache on, which Playwright switches off."""

    def __init__(self, playwright: Playwright, engine: str, base: str) -> None:
        if engine == "chromium":
            self.browser = playwright.chromium.launch(
                channel="chromium", ignore_default_args=["--disable-back-forward-cache"]
            )
        else:
            self.browser = playwright.firefox.launch(
                firefox_user_prefs={
                    "fission.bfcacheInParent": True,
                    "browser.sessionhistory.max_total_viewers": 4,
                }
            )
        self.context = self.browser.new_context()
        self.page: Page = self.context.new_page()
        # Reads what the returned page stored, since Playwright loses hold of that page itself.
        self.reader: Page = self.context.new_page()
        self.reader.goto(base + AWAY)

    def goto(self, url: str) -> None:
        self.page.close()
        self.page = self.context.new_page()
        self.page.goto(url)

    def leave(self, url: str) -> None:
        self.page.goto(url)
        with contextlib.suppress(PlaywrightError):
            self.page.evaluate("setTimeout(() => history.back(), 50)")

    def run(self, script: str) -> Any:
        return self.page.evaluate(f"() => {{ {script} }}")

    def read(self) -> str | None:
        value: str | None = self.reader.evaluate("(key) => localStorage.getItem(key)", KEY)
        return value

    def close(self) -> None:
        self.browser.close()


class SafariDriver:
    """Safari over the W3C WebDriver protocol, on this Mac or on a booted simulator."""

    def __init__(self, udid: str) -> None:
        with socket.socket() as probe:
            probe.bind(("127.0.0.1", 0))
            self.port = probe.getsockname()[1]
        self.process = subprocess.Popen(  # noqa: S603
            ["safaridriver", "-p", str(self.port)],  # noqa: S607
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        self.session = ""
        wanted: dict[str, Any] = {"browserName": "safari"}
        if udid:
            wanted = {
                "platformName": "iOS",
                "safari:useSimulator": True,
                "safari:deviceUDID": udid,
            }
        try:
            self._wait_until_up()
            reply = self._call("/session", {"capabilities": {"alwaysMatch": wanted}})
            self.session = reply["sessionId"]
        except BaseException:
            self.close()
            raise

    def _wait_until_up(self) -> None:
        for _ in range(100):
            with contextlib.suppress(OSError):
                socket.create_connection(("127.0.0.1", self.port), 1).close()
                return
            time.sleep(0.1)
        raise RuntimeError("safaridriver did not start")

    def _call(self, path: str, body: dict[str, Any] | None, method: str = "POST") -> Any:
        request = urllib.request.Request(  # noqa: S310
            f"http://127.0.0.1:{self.port}{path}",
            data=None if body is None else json.dumps(body).encode(),
            method=method,
            headers={"Content-Type": "application/json"},
        )
        try:
            with urllib.request.urlopen(request, timeout=90) as response:  # noqa: S310
                return json.load(response)["value"]
        except urllib.error.HTTPError as error:
            detail = json.loads(error.read() or b"{}").get("value") or {}
            raise RuntimeError(str(detail.get("message", error))) from error

    def goto(self, url: str) -> None:
        self._call(f"/session/{self.session}/url", {"url": url})

    def leave(self, url: str) -> None:
        self.goto(url)
        self.run("setTimeout(() => history.back(), 50)")

    def run(self, script: str) -> Any:
        return self._call(f"/session/{self.session}/execute/sync", {"script": script, "args": []})

    def read(self) -> str | None:
        value: str | None = self.run(f"return localStorage.getItem({json.dumps(KEY)})")
        return value

    def close(self) -> None:
        if self.session:
            with contextlib.suppress(OSError, RuntimeError):
                self._call(f"/session/{self.session}", None, "DELETE")
        self.process.terminate()
        try:
            self.process.wait(10)
        except subprocess.TimeoutExpired:
            self.process.kill()


def brief(error: Exception) -> str:
    return (str(error).splitlines() or [type(error).__name__])[0][:200]


def cannot_run(error: Exception) -> bool:
    """Not installed or not allowed on this machine, unlike a browser that is only busy."""
    signs = ("remote automation", "Executable doesn't exist")
    return isinstance(error, FileNotFoundError) or any(sign in str(error) for sign in signs)


def check(driver: PlaywrightDriver | SafariDriver, base: str, case: tuple[str, ...]) -> str:
    path, _, act, done = case
    driver.goto(base + path)
    time.sleep(0.5)
    script = ON_RETURN.replace("ACT", act).replace("DONE", done)
    driver.run(script.replace("KEY", json.dumps(KEY)))
    driver.leave(base + AWAY)
    for _ in range(40):
        time.sleep(0.25)
        with contextlib.suppress(RuntimeError, PlaywrightError):
            if seen := driver.read():
                return seen
    return "nothing came back"


def sign_in(driver: PlaywrightDriver | SafariDriver, base: str, password: str) -> bool:
    driver.goto(base + "/login")
    driver.run(
        "const form = document.querySelector('form'); form.username.value = 'admin';"
        f" form.password.value = {json.dumps(password)}; form.requestSubmit()"
    )
    time.sleep(2)
    driver.goto(base + "/")
    return bool(driver.run("return !!document.querySelector('.dash-run-now')"))


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("base")
    parser.add_argument("engine", choices=("chromium", "firefox", "safari", "iphone"))
    parser.add_argument("--udid", default="")
    args = parser.parse_args()
    label = f"page-cache-{args.engine}"
    password = os.environ.get("RV_PASS", "")
    if not password or (args.engine == "iphone") != bool(args.udid):
        print("page-cache: needs RV_PASS, and --udid with iphone only", file=sys.stderr)
        return 2
    base = args.base.rstrip("/")
    # A killed run still has to close its browser: Safari takes one automation window at a time.
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(3))
    seen: list[str] = []
    unproven = ""
    with sync_playwright() as playwright:
        try:
            driver: PlaywrightDriver | SafariDriver
            if args.engine in ("safari", "iphone"):
                driver = SafariDriver(args.udid)
            else:
                driver = PlaywrightDriver(playwright, args.engine, base)
        except Exception as error:  # noqa: BLE001
            missing = cannot_run(error)
            print(f"{label}: {'NOT RUN' if missing else 'INCONCLUSIVE'} ({brief(error)})")
            return 4 if missing else 3
        try:
            if not sign_in(driver, base, password):
                print(f"{label}: INCONCLUSIVE (signed out, or no enabled instance)")
                return 3
            for case in CASES:
                seen.append(check(driver, base, case))
                verdict = {"works": "PASS", "dead": "FAIL"}.get(seen[-1], "??  ")
                print(f"{verdict}  {args.engine} {case[0]}, {case[1]}: {seen[-1]}")
        except Exception as error:  # noqa: BLE001
            unproven = brief(error)
        finally:
            with contextlib.suppress(Exception):
                driver.close()
    if "dead" in seen:
        print(f"{label}: FAIL")
        return 6
    if any(word != "works" for word in seen):
        unproven = unproven or "a page was not kept, or the step could not be taken"
    if unproven:
        print(f"{label}: INCONCLUSIVE ({unproven})")
        return 3
    print(f"{label}: PASS")
    return 0


if __name__ == "__main__":
    sys.exit(main())
