"""Two tabs on the Settings page: an Edit dialog left open on an instance another tab deletes.

    uv run --frozen --group e2e python two-tabs.py BASE X1 X2
    uv run --frozen --group e2e python two-tabs.py BASE --toast-shot X

Run from RV_WT. BASE is the server's browser URL (rv_bhost LABEL OFFSET); X1, X2 and X are
ids of throwaway instances, since every part deletes the instance it uses. One browser
context, two pages (A and B), logged in as admin with RV_PASS. Screenshots go to
$RV_ART/shots/<RV_SHOT_PREFIX>-*.png (prefix default two-tabs). Prints one JSON object of
observations; the scenario file judges them.

Full run:
  part 1 (X1): B opens Edit and tests; A deletes X1 through the in-page confirm; B tests again.
  part 2 (X2): B opens Edit and tests; A deletes X2; B clicks Save, then tests. A failed test
               turns Save off, so Save comes before the second test here.
  part 3 (X2): B closes the dialog and clicks Edit on X2's stale row.
--toast-shot X: part 3 alone, A deleting X first, screenshot 600 ms after the toast shows
(it fades in over about 240 ms; a shot taken sooner catches it half drawn).

Exit: 0 when every part ran, 1 when a page action timed out or failed (the JSON then holds
an "error" entry and whatever ran before it), 2 on bad arguments.
"""

import argparse
import json
import os
import sys
from pathlib import Path

from playwright.sync_api import Error as PlaywrightError
from playwright.sync_api import Locator, Page, sync_playwright

TOASTS = "#toast:visible, #add-instance-modal > .toast:visible"


def _shot(page: Page, name: str) -> str:
    shots = Path(os.environ["RV_ART"]) / "shots"
    shots.mkdir(parents=True, exist_ok=True)
    target = shots / f"{os.environ.get('RV_SHOT_PREFIX', 'two-tabs')}-{name}.png"
    page.screenshot(path=str(target))
    return str(target)


def _status_text(page: Page) -> str:
    return " ".join(page.locator("#instance-connection-status").inner_text().split())


def _login(page: Page, base: str) -> None:
    page.goto(f"{base}/login")
    page.fill('input[name="username"]', "admin")
    page.fill('input[name="password"]', os.environ["RV_PASS"])
    page.click('button[type="submit"]')
    page.wait_for_load_state("networkidle")
    if "/login" in page.url:
        raise RuntimeError("login failed: is RV_PASS the password this database was set up with?")


def _open_settings(page: Page, base: str) -> None:
    page.goto(f"{base}/settings")
    page.wait_for_load_state("networkidle")


def _open_edit(page: Page, iid: int) -> Locator:
    page.locator(f"#instance-row-{iid}").get_by_role("button", name="Edit", exact=True).click()
    form = page.locator('dialog[open] form[data-form-mode="edit"]')
    form.locator('input[name="name"]').wait_for(state="visible", timeout=10000)
    page.wait_for_timeout(400)
    return form


def _test_connection(page: Page, form: Locator) -> dict[str, object]:
    with page.expect_response(lambda r: "/test-connection" in r.url, timeout=20000) as info:
        form.locator("button[data-test-connection-btn]").click()
    page.wait_for_timeout(400)
    return {
        "http": info.value.status,
        "status": _status_text(page),
        "save_enabled": form.locator("#instance-submit-btn").is_enabled(),
    }


def _delete(page: Page, iid: int, label: str) -> dict[str, object]:
    page.locator(f"#instance-row-{iid}").get_by_role("button", name="Delete", exact=True).click()
    dialog = page.locator("#confirm-dialog")
    dialog.wait_for(state="visible", timeout=5000)
    page.wait_for_timeout(350)
    shot = _shot(page, f"{label}-a-confirm")
    confirm_text = " ".join(dialog.inner_text().split())
    with page.expect_response(
        lambda r: r.request.method == "DELETE" and r.url.endswith(f"/settings/instances/{iid}"),
        timeout=10000,
    ) as info:
        page.locator("#confirm-go").click()
    page.wait_for_timeout(600)
    return {
        "http": info.value.status,
        "confirm_text": confirm_text,
        "row_left_in_a": page.locator(f"#instance-row-{iid}").count(),
        "shots": [shot, _shot(page, f"{label}-a-after-delete")],
    }


def _stale_edit(page: Page, iid: int, label: str) -> dict[str, object]:
    out: dict[str, object] = {"stale_row_present": page.locator(f"#instance-row-{iid}").count()}
    with page.expect_response(
        lambda r: r.request.method == "GET" and f"/settings/instances/{iid}/edit" in r.url,
        timeout=10000,
    ) as info:
        page.locator(f"#instance-row-{iid}").get_by_role("button", name="Edit", exact=True).click()
    toast = page.locator("#toast")
    toast.wait_for(state="visible", timeout=4000)
    page.wait_for_timeout(600)
    out["edit_http"] = info.value.status
    out["toast"] = " ".join(toast.inner_text().split())
    out["toast_opacity"] = toast.evaluate("e => getComputedStyle(e).opacity")
    out["dialog_open"] = page.locator("dialog#add-instance-modal[open]").count()
    out["shot"] = _shot(page, f"{label}-b-stale-edit-toast")
    return out


def _full_run(a: Page, b: Page, x1: int, x2: int, out: dict[str, object]) -> None:
    out["b_rows_at_start"] = b.locator("#instance-tbody tr").count()

    form = _open_edit(b, x1)
    out["p1_b_initial_status"] = _status_text(b)
    out["p1_b_test_before_delete"] = _test_connection(b, form)
    _shot(b, "p1-b-edit-tested")
    out["p1_a_delete"] = _delete(a, x1, "p1")
    out["p1_b_test_after_delete"] = _test_connection(b, form)
    out["p1_b_toasts_visible"] = b.locator(TOASTS).count()
    _shot(b, "p1-b-test-not-found")
    form.get_by_role("button", name="Cancel", exact=True).click()
    b.wait_for_timeout(700)

    form = _open_edit(b, x2)
    out["p2_b_test_before_delete"] = _test_connection(b, form)
    out["p2_a_delete"] = _delete(a, x2, "p2")
    submit = form.locator("#instance-submit-btn")
    out["p2_b_save_enabled_before_save"] = submit.is_enabled()
    with b.expect_response(
        lambda r: r.request.method == "POST" and r.url.endswith(f"/settings/instances/{x2}"),
        timeout=15000,
    ) as info:
        submit.click()
    b.wait_for_timeout(400)
    out["p2_b_save"] = {
        "http": info.value.status,
        "status": _status_text(b),
        "save_enabled_after": submit.is_enabled(),
        "toasts_visible": b.locator(TOASTS).count(),
    }
    _shot(b, "p2-b-save-not-found")
    out["p2_b_test_after_save"] = _test_connection(b, form)
    _shot(b, "p2-b-test-not-found")
    form.get_by_role("button", name="Cancel", exact=True).click()
    b.wait_for_timeout(700)

    out["p3_b"] = _stale_edit(b, x2, "p3")
    out["a_rows_end"] = [
        " ".join(t.split()) for t in a.locator("#instance-tbody tr").all_inner_texts()
    ]


def _toast_shot(a: Page, b: Page, x: int, out: dict[str, object]) -> None:
    out["a_delete"] = _delete(a, x, "toast")
    out["b"] = _stale_edit(b, x, "toast")


def main() -> int:
    parser = argparse.ArgumentParser(description="Two tabs: Edit open on a deleted instance.")
    parser.add_argument("base", help="browser URL of the server, rv_bhost LABEL OFFSET")
    parser.add_argument("ids", nargs="+", type=int, help="X1 X2, or X with --toast-shot")
    parser.add_argument("--toast-shot", action="store_true", help="part 3 alone on instance X")
    args = parser.parse_args()
    if len(args.ids) != (1 if args.toast_shot else 2):
        parser.error("give X1 X2, or --toast-shot X")
    for key in ("RV_PASS", "RV_ART"):
        if not os.environ.get(key):
            parser.error(f"{key} is not set; source rv.sh first")
    base = args.base.rstrip("/")

    out: dict[str, object] = {"mode": "toast-shot" if args.toast_shot else "full"}
    rc = 0
    with sync_playwright() as p:
        browser = p.chromium.launch()
        context = browser.new_context(viewport={"width": 1280, "height": 900})
        a = context.new_page()
        try:
            _login(a, base)
            _open_settings(a, base)
            b = context.new_page()
            _open_settings(b, base)
            if args.toast_shot:
                _toast_shot(a, b, args.ids[0], out)
            else:
                _full_run(a, b, args.ids[0], args.ids[1], out)
        except (PlaywrightError, RuntimeError) as exc:
            out["error"] = (str(exc).splitlines() or [type(exc).__name__])[0]
            rc = 1
        finally:
            browser.close()
    print(json.dumps(out, indent=1))
    return rc


if __name__ == "__main__":
    sys.exit(main())
