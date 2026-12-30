"""Does What's new open by itself after an update in Firefox and WebKit, and stay closed afterwards?

    uv run --frozen --group e2e python whatsnew-engines.py BASE VERSION ENGINE

BASE is a preview server set up with RV_PASS whose last seen version is older than VERSION, the one
it runs; set it back before each call. ENGINE is firefox or webkit: the browser suite opens the
window only through the button in Settings, and the other scripts of the scenario use Chromium.
Prints one PASS or FAIL line per check, then "whatsnew-ENGINE: PASS|FAIL|INCONCLUSIVE". A picture
goes to $RV_ART/shots/whatsnew-ENGINE.png.
Exit: 0 PASS, 1 FAIL, 2 usage, 3 INCONCLUSIVE (the browser is missing or a step broke off).
"""

import os
import sys
from pathlib import Path

from playwright.sync_api import Error as PlaywrightError
from playwright.sync_api import Page, sync_playwright

WINDOW = "dialog#changelog-modal[open]"
END = """e => {
  const last = [...e.querySelectorAll('li')].pop().getBoundingClientRect();
  return last.bottom <= e.getBoundingClientRect().bottom + 1;
}"""


def walk(page: Page, base: str, version: str, password: str, picture: str) -> int:
    bad = 0

    def judge(what: str, ok: bool, seen: object = "") -> None:
        nonlocal bad
        bad += not ok
        print(f"{'PASS' if ok else 'FAIL'}  {what}: {seen}", flush=True)

    page.goto(f"{base}/login")
    page.fill("input[name=username]", "admin")
    page.fill("input[name=password]", password)
    with page.expect_response(lambda r: r.url.endswith("/settings/changelog/popup")):
        page.click("button[type=submit]")
    page.wait_for_timeout(1500)
    window = page.locator(WINDOW)
    opened = window.count() == 1
    judge("the window opens by itself", opened)
    if not opened:
        return bad
    page.screenshot(path=picture)
    shown = window.locator("[data-changelog-release]").evaluate_all(
        "all => all.map(e => e.dataset.changelogRelease)"
    )
    judge("it shows the new release", shown == [version], shown)
    text = window.locator("[data-modal-scroll]")
    text.hover()
    for _ in range(60):
        if text.evaluate(END):
            break
        page.mouse.wheel(0, 600)
        page.wait_for_timeout(100)
    judge("the mouse wheel reaches the last entry", text.evaluate(END))
    with page.expect_response(lambda r: r.url.endswith("/settings/changelog/dismiss")) as sent:
        window.get_by_role("button", name="Got it").click()
    page.wait_for_timeout(900)
    locked = page.evaluate("document.body.style.overflow")
    closed = page.locator("dialog[open]").count() == 0 and not locked
    judge("Got it closes it", sent.value.status == 204 and closed, sent.value.status)
    with page.expect_response(lambda r: r.url.endswith("/settings/changelog/popup")):
        page.reload()
    page.wait_for_timeout(1500)
    judge("it stays closed after a reload", page.locator("dialog[open]").count() == 0)
    return bad


def main() -> int:
    password = os.environ.get("RV_PASS")
    if len(sys.argv) != 4 or sys.argv[3] not in ("firefox", "webkit") or not password:
        print("usage: RV_PASS=... whatsnew-engines.py BASE VERSION firefox|webkit", file=sys.stderr)
        return 2
    base, version, engine = sys.argv[1:4]
    picture = str(Path(os.environ["RV_ART"]) / "shots" / f"whatsnew-{engine}.png")
    try:
        with sync_playwright() as playwright:
            browser = getattr(playwright, engine).launch()
            bad = walk(browser.new_page(), base.rstrip("/"), version, password, picture)
            browser.close()
    except PlaywrightError as error:
        # Playwright can quote the value it was typing.
        reason = str(error).splitlines()[0].replace(password, "***")
        print(f"whatsnew-{engine}: INCONCLUSIVE ({reason[:200]})")
        return 3
    print(f"whatsnew-{engine}: {f'FAIL ({bad})' if bad else 'PASS'}")
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
