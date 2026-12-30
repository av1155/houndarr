"""A confirm prompt in Settings runs what it asks for, once, and nothing it asked for before.

    uv run --frozen --group e2e python prompts.py BASE ENGINE --delete-id N [--break]

BASE is a server set up with RV_PASS (rv_bhost LABEL OFFSET), ENGINE chromium, firefox or webkit,
--delete-id any instance. Reads RV_PASS from the environment.

  closed_prompt  opens the Delete prompt of --delete-id, closes it with Esc, with Cancel and with
                 a click beside it, then confirms Clear all logs: only that may be sent
  held_enter     holds Enter on the button of the Clear all logs prompt, then on Cancel: one
                 request, then none

Every DELETE is answered inside the browser and never reaches the server, so no instance goes.
--break serves settings.js without the two lines that prevent both faults. It is the control: the
same steps then send the DELETE and several requests. An error "settings.js does not hold once"
means the file changed and LINES needs the new text.
Prints one JSON object with what was sent, and a last line prompts ENGINE: PASS|FAIL; with
--break the last line must be FAIL. "Clear all logs" really clears the server's log.
Exit: 0 PASS, 1 FAIL, 2 bad arguments, 3 a step broke off (its entry holds "error").
"""

import argparse
import json
import os
import re
import sys
from typing import Any

from playwright.sync_api import Browser, Page, Request, Route, sync_playwright
from playwright.sync_api import Error as PlaywrightError

LINES = (
    (
        "      pendingCustomConfirm = null;\n      form.setAttribute('hx-post', copy.endpoint);",
        "      form.setAttribute('hx-post', copy.endpoint);",
    ),
    (
        "[data-confirm-reset], [hx-confirm]')) {\n        event.preventDefault();",
        "[data-confirm-reset], [hx-confirm]')) {",
    ),
)
CLEAR = "POST /settings/admin/clear-logs"


def _open_admin(page: Page, base: str) -> None:
    page.goto(f"{base}/settings")
    page.wait_for_function("() => !document.querySelector('[hx-trigger*=\"load\"]')")
    page.wait_for_function(
        "() => !document.querySelector('.htmx-request, .htmx-settling, .htmx-swapping')"
    )
    if page.locator("#admin-grouped").get_attribute("data-open") != "true":
        page.click("#admin-toggle")
    page.wait_for_function("() => document.getElementById('admin-body').style.height === 'auto'")


def _ask_to_clear_logs(page: Page) -> None:
    page.click('button[data-confirm-reset="logs"]')
    page.wait_for_function("() => document.activeElement.id === 'confirm-go'")


def _closed_prompt(page: Page, base: str, delete_id: int, sent: list[str]) -> dict[str, list[str]]:
    seen = {}
    prompt = page.locator("#confirm-dialog")
    for way in ("Esc", "Cancel", "beside"):
        _open_admin(page, base)
        page.locator(f"#instance-row-{delete_id}").get_by_role("button", name="Delete").click()
        page.wait_for_function("() => document.activeElement.id === 'confirm-go'")
        if way == "Esc":
            page.keyboard.press("Escape")
        elif way == "Cancel":
            prompt.get_by_role("button", name="Cancel").click()
        else:
            page.mouse.click(8, 8)
        prompt.wait_for(state="hidden")
        sent.clear()
        _ask_to_clear_logs(page)
        page.click("#confirm-go")
        page.wait_for_timeout(1500)
        seen[way] = list(sent)
    return seen


def _held_enter(page: Page, base: str, sent: list[str]) -> dict[str, list[str]]:
    seen = {}
    for name, button in (
        ("Clear logs", "#confirm-go"),
        ("Cancel", "[data-dismiss-confirm][type=button]"),
    ):
        _open_admin(page, base)
        _ask_to_clear_logs(page)
        sent.clear()
        page.locator("#confirm-dialog").locator(button).focus()
        for _ in range(8):
            page.keyboard.down("Enter")
            page.wait_for_timeout(120)
        page.keyboard.up("Enter")
        page.wait_for_timeout(500)
        still_open = page.locator("#confirm-dialog").is_visible()
        seen[name] = [*sent, *(["prompt left open"] if still_open else [])]
    return seen


def _without_the_lines(route: Route) -> None:
    text = route.fetch().text()
    for before, after in LINES:
        if text.count(before) != 1:
            raise RuntimeError(f"settings.js does not hold once: {before[:60]!r}")
        text = text.replace(before, after)
    route.fulfill(status=200, content_type="text/javascript", body=text)


def _run(browser: Browser, base: str, delete_id: int, broken: bool) -> dict[str, Any]:
    context = browser.new_context(viewport={"width": 1280, "height": 900})
    context.set_default_timeout(15000)
    page = context.new_page()
    sent: list[str] = []

    def note(request: Request) -> None:
        if request.method != "GET":
            sent.append(f"{request.method} {request.url.removeprefix(base)}")

    page.on("request", note)
    page.route(
        re.compile(r"/settings/instances/\d+$"),
        lambda route: (
            route.fulfill(status=422, body="")
            if route.request.method == "DELETE"
            else route.continue_()
        ),
    )
    if broken:
        page.route("**/static/js/settings.js*", _without_the_lines)
    page.goto(f"{base}/login")
    page.fill('input[name="username"]', "admin")
    page.fill('input[name="password"]', os.environ["RV_PASS"])
    page.click('form:has(input[name="password"]) button[type="submit"]')
    page.wait_for_url(lambda url: "/login" not in url)
    return {
        "closed_prompt": _closed_prompt(page, base, delete_id, sent),
        "held_enter": _held_enter(page, base, sent),
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    parser.add_argument("base")
    parser.add_argument("engine", choices=("chromium", "firefox", "webkit"))
    parser.add_argument("--delete-id", type=int, required=True)
    parser.add_argument("--break", dest="broken", action="store_true")
    args = parser.parse_args()
    if not os.environ.get("RV_PASS"):
        print("prompts.py: RV_PASS is not set; source rv.sh first", file=sys.stderr)
        return 2
    with sync_playwright() as playwright:
        browser = getattr(playwright, args.engine).launch()
        try:
            seen = _run(browser, args.base.rstrip("/"), args.delete_id, args.broken)
        except (PlaywrightError, RuntimeError) as error:
            print(json.dumps({"error": str(error).splitlines()[0][:300]}))
            return 3
        finally:
            browser.close()
    print(json.dumps(seen, indent=1))
    good = seen == {
        "closed_prompt": {way: [CLEAR] for way in ("Esc", "Cancel", "beside")},
        "held_enter": {"Clear logs": [CLEAR], "Cancel": []},
    }
    print(f"prompts {args.engine}{' --break' if args.broken else ''}: {'PASS' if good else 'FAIL'}")
    return 0 if good else 1


if __name__ == "__main__":
    sys.exit(main())
