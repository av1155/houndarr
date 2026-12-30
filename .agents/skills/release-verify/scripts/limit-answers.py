"""The two rate-limit answers of Settings in a real page: Update Password, then Factory reset.

    uv run --frozen --group e2e python limit-answers.py BASE [--shot-prefix NAME]

Run from RV_WT with an empty limit, 65 s after the last wrong password. BASE is the server's
browser URL (rv_bhost LABEL OFFSET). Reads RV_PASS and RV_ART from the environment (rv.sh exports
them). Signs in, opens the Admin panel and sends the password form six times with a wrong current
password: tries 1 to 5 fill the limit, try 6 is refused by it. With the limit still full it opens
the Factory reset prompt, types RESET and a wrong password and confirms. The limiter refuses
before the password is read, and the right password never goes into either form, so nothing can
be reset.

Records each answer's status and X-Houndarr-Swap-Error header, app.js's own decision to swap it
(htmx:beforeSwap), the message where the page shows it, whether the prompt closed, the instance
rows, and every toast. Ends with a toast of its own, which the recorder must see. Screenshots go
to $RV_ART/shots/<prefix>-*.png. Prints one JSON object; the scenario file judges it.
Exit: 0 when every step ran, 1 when one failed (the JSON holds "error"), 2 on bad arguments.
"""

import argparse
import json
import os
import sys
from collections.abc import Callable
from pathlib import Path
from typing import Any

from playwright.sync_api import Error as PlaywrightError
from playwright.sync_api import Page, sync_playwright

IDLE = "() => !document.querySelector('.htmx-request, .htmx-settling, .htmx-swapping, .htmx-added')"
RECORDER = """
() => {
  window.__rvToasts = [];
  window.__rvSwaps = [];
  const last = new WeakMap();
  setInterval(() => {
    document.querySelectorAll('.toast').forEach(t => {
      const label = t.querySelector('.toast__label');
      const text = label ? label.textContent.trim() : '';
      const key = t.hidden ? '' : text;
      if (last.get(t) !== key) {
        last.set(t, key);
        if (key) window.__rvToasts.push(text);
      }
    });
  }, 40);
  document.body.addEventListener('htmx:beforeSwap', e => {
    const d = e.detail;
    const path = String((d.requestConfig || {}).path || '');
    if (!/\\/settings\\/(account\\/password|admin\\/factory-reset)$/.test(path)) return;
    window.__rvSwaps.push(path.split('/').pop() + ' ' + d.xhr.status + ' ' + d.shouldSwap);
  });
}
"""
SECTION = """
() => {
  const all = document.querySelectorAll('#admin-security');
  const alert = all.length ? all[0].querySelector('.alert') : null;
  return {
    sections: all.length,
    message: alert ? alert.textContent.replace(/\\s+/g, ' ').trim() : null,
    form_present: !!document.querySelector(
      '#admin-security form[hx-post$="/settings/account/password"]'
    ),
  };
}
"""
FLASH = """
() => {
  const flash = document.querySelector('#admin-flash [data-admin-flash]');
  return {
    message: flash ? flash.textContent.replace(/\\s+/g, ' ').trim() : null,
    tone: flash ? flash.getAttribute('data-admin-flash-tone') : null,
    prompt_open: document.getElementById('confirm-dialog').open,
    rows: document.querySelectorAll('#instance-tbody tr[id^="instance-row-"]').length,
    on: location.pathname,
  };
}
"""


def _post(page: Page, path: str, click: Callable[[], None]) -> dict[str, Any]:
    with page.expect_response(
        lambda r: r.request.method == "POST" and r.url.endswith(path), timeout=10000
    ) as answered:
        click()
    page.wait_for_function(IDLE, timeout=10000)
    page.wait_for_timeout(600)
    answer = answered.value
    return {"http": answer.status, "swap_header": answer.header_value("x-houndarr-swap-error")}


def _open_admin(page: Page, base: str) -> None:
    page.goto(f"{base}/login")
    page.fill("input[name=username]", "admin")
    page.fill("input[name=password]", os.environ["RV_PASS"])
    with page.expect_navigation(timeout=15000):
        page.click('form:has(input[name="password"]) button[type="submit"]')
    page.goto(f"{base}/settings")
    page.wait_for_load_state("networkidle")
    page.evaluate(RECORDER)
    if page.locator("#admin-grouped").get_attribute("data-open") != "true":
        page.locator("#admin-toggle").click()
    page.wait_for_function(
        "() => document.getElementById('admin-body')?.style.height === 'auto'", timeout=5000
    )


def _password_try(page: Page, number: int) -> dict[str, Any]:
    section = page.locator("#admin-security")
    section.locator("#current-password").fill(f"wrong-{number}")
    section.locator("#new-password").fill("NotUsed-1x")
    section.locator("#confirm-password").fill("NotUsed-1x")
    button = section.get_by_role("button", name="Update Password", exact=True)
    answer = _post(page, "/settings/account/password", lambda: button.click(timeout=5000))
    return {"try": number, **answer, **page.evaluate(SECTION)}


def _factory_try(page: Page) -> dict[str, Any]:
    page.locator('button[data-confirm-reset="factory"]').click(timeout=5000)
    prompt = page.locator("#confirm-dialog")
    prompt.wait_for(state="visible", timeout=5000)
    page.wait_for_timeout(300)
    button = prompt.locator("#confirm-go")
    seen: dict[str, Any] = {
        "title": prompt.locator("#confirm-title").inner_text().strip(),
        "button_off_before_the_phrase": button.is_disabled(),
    }
    prompt.locator("#confirm-phrase-input").fill("RESET")
    prompt.locator("#confirm-password-input").fill("wrong-7")
    answer = _post(page, "/settings/admin/factory-reset", lambda: button.click(timeout=5000))
    return {**seen, **answer, **page.evaluate(FLASH)}


def _run(page: Page, base: str, shots: str, out: dict[str, Any]) -> None:
    _open_admin(page, base)
    out["rows_before"] = page.evaluate(FLASH)["rows"]
    out["tries"] = []
    for number in range(1, 7):
        out["tries"].append(_password_try(page, number))
    page.locator("#admin-security").screenshot(path=f"{shots}-password.png")
    out["factory"] = _factory_try(page)
    page.screenshot(path=f"{shots}-factory.png")
    page.wait_for_timeout(1500)
    out["toasts"] = page.evaluate("window.__rvToasts")
    out["swaps"] = page.evaluate("window.__rvSwaps")
    page.evaluate(
        "document.body.dispatchEvent(new CustomEvent('houndarr-toast', { detail: 'rv control' }))"
    )
    page.wait_for_timeout(500)
    out["toasts_with_the_control"] = page.evaluate("window.__rvToasts")


def main() -> int:
    parser = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    parser.add_argument("base", help="browser URL, rv_bhost LABEL OFFSET")
    parser.add_argument("--shot-prefix", default="limit-answers")
    args = parser.parse_args()
    if not (os.environ.get("RV_PASS") and os.environ.get("RV_ART")):
        print("RV_PASS and RV_ART must be set (source rv.sh)", file=sys.stderr)
        return 2
    shots = Path(os.environ["RV_ART"]) / "shots"
    shots.mkdir(parents=True, exist_ok=True)
    out: dict[str, Any] = {}
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        page = browser.new_context(viewport={"width": 1280, "height": 900}).new_page()
        try:
            _run(page, args.base.rstrip("/"), str(shots / args.shot_prefix), out)
        except PlaywrightError as error:
            out["error"] = str(error).splitlines()[0][:300]
        finally:
            browser.close()
    print(json.dumps(out, indent=1))
    return 1 if "error" in out else 0


if __name__ == "__main__":
    sys.exit(main())
