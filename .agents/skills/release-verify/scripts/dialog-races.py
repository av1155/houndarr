"""Races in the instance Edit dialog while the *arr answers slowly.

    uv run --frozen --group e2e python dialog-races.py BASE --slow-id N --other-id N \
        [--shot-prefix NAME] [test-change] [cancelled-save] [toggle-during-save]

Run from RV_WT. BASE is the server's browser URL (rv_bhost LABEL OFFSET). --slow-id is an
enabled instance behind a fault rule that delays /system/status (8 s works), so its Test
Connection and its Save each take that long; --other-id is an instance whose dialog opens
normally. Reads RV_PASS and RV_ART from the environment (rv.sh exports them). With no part
named, all three run, in this order:

  test-change         For the URL, then the API key, then the Type: start Test Connection on
                      the slow instance, change that field before the result returns, and read
                      the dialog after the late result lands.
  cancelled-save      Test, click Save Changes, cancel the dialog while the save is pending,
                      open the other instance's dialog and type in its Name; read that dialog
                      after the late save lands, with what the save swapped into the page and
                      whether it replaced the slow instance's row.
  toggle-during-save  Test, click Save Changes, and while the save is pending flip the slow
                      instance's Enable or Disable button in a second tab; read the table after
                      the late save lands. The slow instance ends disabled when it started
                      enabled.

Nothing typed in the dialogs is saved except the slow instance's unchanged form. Screenshots go
to $RV_ART/shots/<prefix>-*.png. Prints one JSON object of observations; the scenario file
judges them, with the stored row read by rv_q.

Exit: 0 when every part ran, 1 when a step failed (the JSON holds an "error" entry and whatever
ran before it), 2 on bad arguments or a missing environment variable.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from playwright.sync_api import BrowserContext, Locator, Page, Response, sync_playwright
from playwright.sync_api import Error as PlaywrightError

USER = "admin"
PARTS = ("test-change", "cancelled-save", "toggle-during-save")
TOGGLE_NAME = re.compile(r"^\s*(Enable|Disable)\s*$")

UI = """
() => ({
  status: ((document.getElementById('instance-connection-status') || {}).innerText || '')
    .replace(/\\s+/g, ' ').trim(),
  saveDisabled: (document.getElementById('instance-submit-btn') || {}).disabled,
  verified: (document.getElementById('instance-connection-verified') || {}).value,
  openDialogs: document.querySelectorAll('dialog[open]').length,
})
"""

# An open dialog looks the same when the late answer never reached the page, so this records what
# the save swapped, marks the row it should replace, and keeps every toast.
WATCH = """
(id) => {
  window.__rvSwaps = [];
  window.__rvToasts = [];
  document.getElementById('instance-row-' + id).setAttribute('data-rv-old', '1');
  document.body.addEventListener('htmx:afterSwap', e => {
    const c = e.detail.requestConfig;
    if (!c || c.verb.toLowerCase() !== 'post') return;
    window.__rvSwaps.push({
      target: e.detail.target.id,
      http: e.detail.xhr.status,
      formInOpenDialog: !!c.elt.closest('dialog[open]'),
    });
  });
  const last = new WeakMap();
  setInterval(() => document.querySelectorAll('.toast').forEach(t => {
    const text = (t.querySelector('.toast__label') || {}).textContent || '';
    const key = t.hidden ? '' : text.trim();
    if (last.get(t) !== key) {
      last.set(t, key);
      if (key) window.__rvToasts.push(key);
    }
  }), 40);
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


def _ui(page: Page) -> dict[str, Any]:
    result: dict[str, Any] = page.evaluate(UI)
    return result


def _row_state(page: Page, iid: int) -> dict[str, str]:
    row = page.locator(f"#instance-row-{iid}")
    return {
        "name": row.locator('td[data-col="name"]').inner_text().strip(),
        "toggle": row.get_by_role("button", name=TOGGLE_NAME).inner_text().strip(),
    }


def _open_edit(page: Page, base: str, iid: int) -> Locator:
    page.goto(f"{base}/settings")
    page.wait_for_load_state("networkidle")
    page.locator(f"#instance-row-{iid}").get_by_role("button", name="Edit", exact=True).click(
        timeout=5000
    )
    form = page.locator("dialog[open] form[data-form-mode]").first
    form.locator('[data-instance-field="name"]').wait_for(timeout=8000)
    page.wait_for_timeout(500)
    return form


def _cancel(page: Page) -> None:
    page.locator("dialog[open] [data-close-add-instance-modal='true']").filter(
        has_text="Cancel"
    ).first.click(timeout=5000)
    page.wait_for_timeout(600)


def _test(page: Page, form: Locator) -> dict[str, Any]:
    with page.expect_response(
        lambda r: "/settings/instances/test-connection" in r.url, timeout=30000
    ) as tested:
        form.locator("button[data-test-connection-btn]").click(timeout=5000)
    page.wait_for_timeout(700)
    return {"http": tested.value.status, "ui": _ui(page)}


def _is_save(iid: int) -> Callable[[Response], bool]:
    return lambda r: r.request.method == "POST" and r.url.endswith(f"/settings/instances/{iid}")


def _test_change(page: Page, args: argparse.Namespace, kind: str, shots: Path) -> dict[str, Any]:
    out: dict[str, Any] = {"field": kind}
    form = _open_edit(page, args.base, args.slow_id)
    out["ui_open"] = _ui(page)
    with page.expect_response(
        lambda r: "/settings/instances/test-connection" in r.url, timeout=30000
    ) as tested:
        out["test_clicked"] = _utc()
        form.locator("button[data-test-connection-btn]").click(timeout=5000)
        page.wait_for_timeout(400)
        if kind == "url":
            url = form.locator('[data-instance-field="url"]')
            url.fill(url.input_value().rstrip("/") + "/")
        elif kind == "key":
            form.locator('[name="api_key"]').fill("rv-changed-key")
        else:
            select = form.locator('[data-instance-field="type"]')
            current = select.input_value()
            values: list[str] = select.evaluate("s => [...s.options].map(o => o.value)")
            out["type_from_to"] = [current, next(v for v in values if v != current)]
            select.select_option(out["type_from_to"][1])
        out["changed_at"] = _utc()
        page.wait_for_timeout(400)
        out["ui_after_change"] = _ui(page)
    late = tested.value
    out["late_result"] = {
        "at": _utc(),
        "http": late.status,
        "body": " ".join(late.text().split())[:160],
    }
    page.wait_for_timeout(1000)
    out["ui_after_late_result"] = _ui(page)
    page.screenshot(path=str(shots / f"{args.shot_prefix}-test-change-{kind}.png"))
    _cancel(page)
    return out


def _cancelled_save(page: Page, args: argparse.Namespace, shots: Path) -> dict[str, Any]:
    out: dict[str, Any] = {}
    form = _open_edit(page, args.base, args.slow_id)
    out["test"] = _test(page, form)
    if out["test"]["ui"]["saveDisabled"]:
        raise RuntimeError("Save stayed disabled after Test Connection on the slow instance")
    page.evaluate(WATCH, args.slow_id)
    with page.expect_response(_is_save(args.slow_id), timeout=30000) as saved:
        out["save_clicked"] = _utc()
        page.locator("#instance-submit-btn").click(timeout=5000)
        page.wait_for_timeout(500)
        _cancel(page)
        out["dialogs_after_cancel"] = page.locator("dialog[open]").count()
        page.locator(f"#instance-row-{args.other_id}").get_by_role(
            "button", name="Edit", exact=True
        ).click(timeout=5000)
        other = page.locator("dialog[open] form[data-form-mode]").first
        name = other.locator('[data-instance-field="name"]')
        name.wait_for(timeout=8000)
        page.wait_for_timeout(400)
        out["other_name_before"] = name.input_value()
        name.fill("typed by rv")
        out["typed_at"] = _utc()
        out["swaps_before_answer"] = page.evaluate("window.__rvSwaps")
    out["late_save"] = {"at": _utc(), "http": saved.value.status}
    page.wait_for_timeout(1500)
    dialogs = page.locator("dialog[open]")
    out["after_late_save"] = {
        "openDialogs": dialogs.count(),
        "name": dialogs.first.locator('[data-instance-field="name"]').input_value()
        if dialogs.count()
        else None,
        "title": page.evaluate(
            "((document.getElementById('add-instance-modal-title') || {}).innerText || '').trim()"
        ),
        "subtitle": page.locator("#add-instance-modal-subtitle").inner_text().strip(),
        "swaps": page.evaluate("window.__rvSwaps"),
        "rows": page.locator(f"#instance-row-{args.slow_id}").count(),
        "old_rows_left": page.locator(f"#instance-row-{args.slow_id}[data-rv-old]").count(),
        "toasts": page.evaluate("window.__rvToasts"),
    }
    page.screenshot(path=str(shots / f"{args.shot_prefix}-cancelled-save.png"))
    if dialogs.count():
        _cancel(page)
    out["dialogs_after_final_cancel"] = page.locator("dialog[open]").count()
    return out


def _toggle_during_save(
    context: BrowserContext, page: Page, args: argparse.Namespace, shots: Path
) -> dict[str, Any]:
    out: dict[str, Any] = {}
    other_tab = context.new_page()
    try:
        other_tab.goto(f"{args.base}/settings")
        other_tab.wait_for_load_state("networkidle")
        out["b_row_before"] = _row_state(other_tab, args.slow_id)
        form = _open_edit(page, args.base, args.slow_id)
        out["test"] = _test(page, form)
        if out["test"]["ui"]["saveDisabled"]:
            raise RuntimeError("Save stayed disabled after Test Connection on the slow instance")
        is_save = _is_save(args.slow_id)
        save_answered: list[str] = []

        def stamp_save(r: Response) -> None:
            if is_save(r):
                save_answered.append(_utc())

        page.on("response", stamp_save)
        with page.expect_response(is_save, timeout=30000) as saved:
            out["save_clicked"] = _utc()
            page.locator("#instance-submit-btn").click(timeout=5000)
            other_tab.wait_for_timeout(1000)
            toggle = other_tab.locator(f"#instance-row-{args.slow_id}").get_by_role(
                "button", name=TOGGLE_NAME
            )
            with other_tab.expect_response(
                lambda r: (
                    r.request.method == "POST"
                    and f"/settings/instances/{args.slow_id}/toggle-enabled" in r.url
                ),
                timeout=10000,
            ) as toggled:
                toggle.click(timeout=5000)
            out["b_toggle"] = {"at": _utc(), "http": toggled.value.status}
            other_tab.wait_for_timeout(300)
            out["b_row_after_toggle"] = _row_state(other_tab, args.slow_id)
        page.remove_listener("response", stamp_save)
        # "at" is when the save's response arrived, so it can precede b_toggle.at.
        out["a_save"] = {
            "at": save_answered[0] if save_answered else None,
            "http": saved.value.status,
        }
        page.wait_for_timeout(1500)
        out["a_after_save"] = {
            "openDialogs": page.locator("dialog[open]").count(),
            "row": _row_state(page, args.slow_id),
        }
        page.screenshot(path=str(shots / f"{args.shot_prefix}-toggle-during-save.png"))
    finally:
        other_tab.close()
    return out


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0] if __doc__ else None)
    parser.add_argument("base", help="browser URL, rv_bhost LABEL OFFSET")
    parser.add_argument("--slow-id", type=int, required=True)
    parser.add_argument("--other-id", type=int, required=True)
    parser.add_argument("--shot-prefix", default="dialog-races")
    parser.add_argument("parts", nargs="*", help=f"any of {', '.join(PARTS)}; all when none")
    args = parser.parse_args()
    unknown = [p for p in args.parts if p not in PARTS]
    if unknown:
        parser.error(f"unknown part(s) {' '.join(unknown)}; choose from {' '.join(PARTS)}")
    parts = [p for p in PARTS if p in args.parts] or list(PARTS)

    password = os.environ.get("RV_PASS", "")
    art = os.environ.get("RV_ART", "")
    if not (password and art):
        print("RV_PASS and RV_ART must be set (source rv.sh)", file=sys.stderr)
        return 2
    shots = Path(art) / "shots"
    shots.mkdir(parents=True, exist_ok=True)

    out: dict[str, object] = {"start": _utc(), "parts": parts}
    rc = 0
    try:
        with sync_playwright() as pw:
            browser = pw.chromium.launch()
            try:
                context = browser.new_context(viewport={"width": 1280, "height": 900})
                page = context.new_page()
                _login(page, args.base, password)
                if "test-change" in parts:
                    out["test-change"] = [
                        _test_change(page, args, kind, shots) for kind in ("url", "key", "type")
                    ]
                if "cancelled-save" in parts:
                    out["cancelled-save"] = _cancelled_save(page, args, shots)
                if "toggle-during-save" in parts:
                    out["toggle-during-save"] = _toggle_during_save(context, page, args, shots)
            finally:
                browser.close()
    except (PlaywrightError, RuntimeError, StopIteration) as exc:
        out["error"] = f"{type(exc).__name__}: {str(exc).splitlines()[0][:300] if str(exc) else ''}"
        rc = 1
    out["end"] = _utc()
    print(json.dumps(out, indent=1))
    return rc


if __name__ == "__main__":
    sys.exit(main())
