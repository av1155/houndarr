"""Settings' two password forms in a browser that could not load htmx: no password in an address.

    uv run --frozen --group e2e python no-htmx.py BASE [--change] [--engine chromium]

BASE is the server's browser URL (rv_bhost LABEL OFFSET), set up with user admin and RV_PASS.
With htmx.min.js blocked it types random values, never RV_PASS, into the password form and into
the Factory reset prompt, clicks both buttons, and counts the request addresses and referers
that hold one. It uses at most one wrong attempt of the sign-in limit, and a reset can't happen,
since the password in the prompt is wrong.
--change then changes the password without htmx to a random one, signs in with it and changes it
back, which ends every other session. If the script stops between the two, that account's
password is lost.
Prints one JSON object without a password, and a last line no-htmx ENGINE: PASS|FAIL. Pass rule:
both forms end on /settings (422 for the wrong password, 405 for the prompt) and no address held
a typed value. An image from before the forms had a method must end in FAIL.
Exit: 0 PASS, 1 FAIL, 2 bad arguments, 3 a step broke off.
"""

import argparse
import json
import os
import re
import secrets
import sys
from typing import Any

from playwright.sync_api import Browser, Page, Request, sync_playwright
from playwright.sync_api import Error as PlaywrightError

CURRENT, NEW = "rvleak" + secrets.token_hex(6), "rvleak" + secrets.token_hex(6)


def _sign_in(browser: Browser, base: str, password: str) -> Page:
    page = browser.new_context(viewport={"width": 1280, "height": 900}).new_page()
    page.goto(f"{base}/login")
    page.locator('input[name="username"]').fill("admin")
    page.locator('input[name="password"]').fill(password)
    with page.expect_navigation():
        page.locator('form button[type="submit"]').click()
    return page


def _open_admin(page: Page, base: str) -> None:
    page.goto(f"{base}/settings")
    toggle = page.locator("#admin-toggle")
    if toggle.get_attribute("aria-expanded") != "true":
        toggle.click()
    page.wait_for_function("() => document.getElementById('admin-body')?.style.height === 'auto'")


def _without_htmx(page: Page, addresses: list[str]) -> None:
    def seen(request: Request) -> None:
        addresses.extend((request.url, request.headers.get("referer", "")))

    page.route("**/static/js/htmx.min.js*", lambda route: route.abort())
    page.on("request", seen)


def _shown(address: str) -> str:
    address = re.sub(r"csrf_token=[^&]+", "csrf_token=<token>", address)
    for value, name in ((os.environ["RV_PASS"], "RV_PASS"), (CURRENT, "typed"), (NEW, "typed")):
        address = address.replace(value, f"<{name}>")
    return address


def _submit_password(page: Page, current: str, new: str) -> dict[str, Any]:
    form = page.locator("#admin-security form")
    form.locator('input[name="current_password"]').fill(current)
    form.locator('input[name="new_password"]').fill(new)
    form.locator('input[name="new_password_confirm"]').fill(new)
    with page.expect_navigation() as moved:
        form.locator('button[type="submit"]').click()
    alert = page.locator("#admin-security .alert")
    return {
        "status": moved.value.status,
        "address": _shown(page.url),
        "message": alert.first.inner_text().strip() if alert.count() else None,
    }


def _submit_reset(page: Page) -> dict[str, Any]:
    page.locator('[data-confirm-reset="factory"]').click()
    prompt = page.locator("#confirm-dialog")
    prompt.locator('input[name="confirm_phrase"]').fill("RESET")
    prompt.locator('input[name="current_password"]').fill(CURRENT)
    with page.expect_navigation() as moved:
        prompt.locator("#confirm-go").click()
    return {"status": moved.value.status, "address": _shown(page.url)}


def _run(browser: Browser, base: str, change: bool) -> dict[str, Any]:
    password = os.environ["RV_PASS"]
    out: dict[str, Any] = {}
    addresses: list[str] = []
    page = _sign_in(browser, base, password)
    _without_htmx(page, addresses)
    _open_admin(page, base)
    out["htmx_loaded"] = page.evaluate("typeof window.htmx")
    out["password_form"] = _submit_password(page, CURRENT, NEW)
    _open_admin(page, base)
    out["reset_form"] = _submit_reset(page)
    if change:
        page = _sign_in(browser, base, password)
        _without_htmx(page, addresses)
        _open_admin(page, base)
        out["change"] = _submit_password(page, password, NEW)
        page = _sign_in(browser, base, NEW)
        _without_htmx(page, addresses)
        _open_admin(page, base)
        out["change_back"] = _submit_password(page, NEW, password)
    out["addresses_read"] = len(addresses)
    out["addresses_with_a_password"] = sum(
        value in address for address in addresses for value in (CURRENT, NEW, password)
    )
    return out


def main() -> int:
    parser = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    parser.add_argument("base")
    parser.add_argument("--change", action="store_true")
    parser.add_argument("--engine", default="chromium", choices=("chromium", "firefox", "webkit"))
    args = parser.parse_args()
    if not os.environ.get("RV_PASS"):
        print("no-htmx.py: RV_PASS is not set; source rv.sh first", file=sys.stderr)
        return 2
    base = args.base.rstrip("/")
    with sync_playwright() as playwright:
        browser = getattr(playwright, args.engine).launch()
        try:
            out = _run(browser, base, args.change)
        except PlaywrightError as error:
            print(json.dumps({"error": _shown(str(error).splitlines()[0])[:300]}))
            return 3
        finally:
            browser.close()
    print(json.dumps(out, indent=1, ensure_ascii=False))
    want = {"password_form": 422, "reset_form": 405}
    if args.change:
        want |= {"change": 200, "change_back": 200}
    good = (
        out["htmx_loaded"] == "undefined"
        and out["addresses_read"] > 0
        and out["addresses_with_a_password"] == 0
        and all(
            (out[k]["status"], out[k]["address"]) == (v, f"{base}/settings")
            for k, v in want.items()
        )
    )
    print(f"no-htmx {args.engine}: {'PASS' if good else 'FAIL'}")
    return 0 if good else 1


if __name__ == "__main__":
    sys.exit(main())
