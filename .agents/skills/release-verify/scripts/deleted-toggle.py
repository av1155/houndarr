"""Toggle an instance on a stale Settings tab after another tab deleted it.

    uv run --frozen --group e2e python deleted-toggle.py BASE --id N [--shot-prefix NAME]

Run from RV_WT. BASE is the server's browser URL (rv_bhost LABEL OFFSET); --id is a throwaway
instance, since tab A deletes it. Reads RV_PASS and RV_ART from the environment (rv.sh exports
them).

One browser context, two tabs logged in as admin: both open Settings, tab A deletes the
instance through its Delete button and the in-page confirm, then tab B, whose row is now
stale, clicks the instance's Enable or Disable button. Records both responses, every toast tab
B shows, and the rows before and after. The screenshot goes to $RV_ART/shots/<prefix>.png.
Prints one JSON object of observations; the scenario file judges them.

Exit: 0 when every step ran, 1 when a step failed (the JSON holds an "error" entry and whatever
ran before it), 2 on bad arguments or a missing environment variable.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
from datetime import UTC, datetime
from pathlib import Path

from playwright.sync_api import Error as PlaywrightError
from playwright.sync_api import Page, sync_playwright

USER = "admin"

RECORDER = """
() => {
  window.__rvToasts = [];
  const last = new WeakMap();
  setInterval(() => {
    document.querySelectorAll('.toast').forEach(t => {
      const label = t.querySelector('.toast__label');
      const text = label ? label.textContent.trim() : '';
      const key = t.hidden ? '' : text;
      if (last.get(t) !== key) {
        last.set(t, key);
        if (key) window.__rvToasts.push({ text, at: new Date().toISOString() });
      }
    });
  }, 40);
}
"""

CONFIRM_OPEN = (
    "() => { const d = document.getElementById('confirm-dialog');"
    " return !!d && !d.classList.contains('hidden'); }"
)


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


def _run(
    page_a: Page, page_b: Page, args: argparse.Namespace, shots: Path, out: dict[str, object]
) -> None:
    iid = args.id
    for page in (page_a, page_b):
        page.goto(f"{args.base}/settings")
        page.wait_for_load_state("networkidle")
        if not page.locator(f"#instance-row-{iid}").count():
            raise RuntimeError(f"no #instance-row-{iid} on Settings")
    page_b.evaluate(RECORDER)
    row_a = page_a.locator(f"#instance-row-{iid}")
    name = row_a.locator('td[data-col="name"]').inner_text().strip()
    out["name"] = name

    row_a.get_by_role("button", name="Delete", exact=True).click(timeout=5000)
    page_a.wait_for_function(CONFIRM_OPEN, timeout=5000)
    page_a.wait_for_timeout(400)
    body = page_a.locator("#confirm-body").inner_text().strip()
    out["a_confirm_body"] = body
    # The confirm panel keeps the factory-reset text when the Delete click did not land.
    if name not in body:
        raise RuntimeError(f"the confirm panel does not name {name!r}; not confirming")
    with page_a.expect_response(
        lambda r: r.request.method == "DELETE" and r.url.endswith(f"/settings/instances/{iid}"),
        timeout=10000,
    ) as deleted:
        page_a.locator("#confirm-go").click(timeout=5000)
    out["a_delete_http"] = deleted.value.status
    out["a_deleted_at"] = _utc()
    page_a.wait_for_timeout(500)
    out["a_row_count_after"] = row_a.count()

    row_b = page_b.locator(f"#instance-row-{iid}")
    out["b_stale_row_count"] = row_b.count()
    toggle = row_b.get_by_role("button", name=re.compile(r"^\s*(Enable|Disable)\s*$"))
    out["b_toggle_label"] = toggle.inner_text().strip()
    with page_b.expect_response(
        lambda r: (
            r.request.method == "POST" and f"/settings/instances/{iid}/toggle-enabled" in r.url
        ),
        timeout=10000,
    ) as toggled:
        toggle.click(timeout=5000)
    out["b_toggle_http"] = toggled.value.status
    out["b_toggle_body"] = " ".join(toggled.value.text().split())[:80]
    page_b.wait_for_timeout(600)
    out["b_toasts"] = page_b.evaluate("window.__rvToasts")
    page_b.screenshot(path=str(shots / f"{args.shot_prefix}.png"))
    out["b_row_count_after"] = row_b.count()


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0] if __doc__ else None)
    parser.add_argument("base", help="browser URL, rv_bhost LABEL OFFSET")
    parser.add_argument("--id", type=int, required=True, help="a throwaway instance id")
    parser.add_argument("--shot-prefix", default="deleted-toggle")
    args = parser.parse_args()

    password = os.environ.get("RV_PASS", "")
    art = os.environ.get("RV_ART", "")
    if not (password and art):
        print("RV_PASS and RV_ART must be set (source rv.sh)", file=sys.stderr)
        return 2
    shots = Path(art) / "shots"
    shots.mkdir(parents=True, exist_ok=True)

    out: dict[str, object] = {"start": _utc(), "id": args.id}
    rc = 0
    try:
        with sync_playwright() as pw:
            browser = pw.chromium.launch()
            try:
                context = browser.new_context(viewport={"width": 1280, "height": 900})
                page_a = context.new_page()
                _login(page_a, args.base, password)
                _run(page_a, context.new_page(), args, shots, out)
            finally:
                browser.close()
    except (PlaywrightError, RuntimeError) as exc:
        out["error"] = f"{type(exc).__name__}: {str(exc).splitlines()[0][:300]}"
        rc = 1
    out["end"] = _utc()
    print(json.dumps(out, indent=1))
    return rc


if __name__ == "__main__":
    sys.exit(main())
