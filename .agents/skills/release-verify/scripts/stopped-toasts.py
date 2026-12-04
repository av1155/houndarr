"""Save, toggle and delete on the Settings page while the Houndarr container is stopped.

    uv run --frozen --group e2e python stopped-toasts.py BASE CONTAINER \
        --edit-id N --toggle-id N --delete-id N [--health URL] [--shot-prefix NAME]

Run from RV_WT. BASE is the server's browser URL (rv_bhost LABEL OFFSET); CONTAINER is the
scenario's own Houndarr container and must start with RV_PREFIX. --edit-id is an instance whose
Test Connection passes, --toggle-id any instance, --delete-id a throwaway instance (the delete
must fail, but a server that answered would remove it). --health defaults to
http://127.0.0.1:<BASE's port>/api/health. Reads RV_PASS, RV_ART, RV_PREFIX and RV_TMP from
the environment (rv.sh exports them).

Logs in as admin, opens Settings, opens the Edit dialog of --edit-id and tests the connection,
then runs docker stop -t 30 CONTAINER and clicks Save Changes, the Enable or Disable button of
--toggle-id, and Delete on --delete-id followed by the in-page confirm. Every toast shown and
every htmx:sendError is recorded. Then it writes $RV_TMP/since-CONTAINER as rv_start does,
runs docker start CONTAINER, and polls --health for up to 90 s while the container runs. The
container is started again on every exit path once the script stopped it. Screenshots go to
$RV_ART/shots/<prefix>-*.png.
Prints one JSON object of observations; the scenario file judges them.

Exit: 0 when every step ran, 1 when a step failed (the JSON holds an "error" entry and whatever
ran before it), 2 on bad arguments or a missing environment variable.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
import time
import urllib.request
from datetime import UTC, datetime
from pathlib import Path
from urllib.parse import urlsplit

from playwright.sync_api import Error as PlaywrightError
from playwright.sync_api import Page, sync_playwright

USER = "admin"

RECORDER = """
() => {
  window.__rvToasts = [];
  window.__rvSendErrors = [];
  const last = new WeakMap();
  setInterval(() => {
    document.querySelectorAll('.toast').forEach(t => {
      const label = t.querySelector('.toast__label');
      const text = label ? label.textContent.trim() : '';
      const key = t.hidden ? '' : text;
      if (last.get(t) !== key) {
        last.set(t, key);
        const at = new Date().toISOString();
        if (key) window.__rvToasts.push({ text, inDialog: !!t.closest('dialog'), at });
      }
    });
  }, 40);
  document.body.addEventListener('htmx:sendError', e => {
    const c = e.detail.requestConfig || {};
    window.__rvSendErrors.push({ verb: c.verb, path: c.path, at: new Date().toISOString() });
  });
}
"""

ROWS = """
() => [...document.querySelectorAll('#instance-tbody tr[id^="instance-row-"]')].map(r => ({
  id: r.id.replace('instance-row-', ''),
  name: ((r.querySelector('td[data-col="name"]') || {}).innerText || '').trim(),
  toggle: ((r.querySelector('td[data-col="actions"] button') || {}).innerText || '').trim(),
}))
"""

CONFIRM_OPEN = (
    "() => { const d = document.getElementById('confirm-dialog');"
    " return !!d && !d.classList.contains('hidden'); }"
)


def _utc() -> str:
    return datetime.now(UTC).strftime("%H:%M:%S.%f")[:-3]


def _docker(*args: str) -> subprocess.CompletedProcess[str]:
    # Arguments are fixed verbs plus the scenario's own container name, checked against RV_PREFIX.
    return subprocess.run(  # noqa: S603
        ["docker", *args],  # noqa: S607
        capture_output=True,
        text=True,
        check=False,
    )


def _state(container: str) -> str:
    return _docker("inspect", "-f", "{{.State.Status}}", container).stdout.strip()


def _healthy(url: str) -> bool:
    try:
        # A loopback URL built from the scenario's own port.
        with urllib.request.urlopen(url, timeout=2) as resp:  # noqa: S310
            return bool(resp.status == 200)
    except OSError:
        return False


def _login(page: Page, base: str, password: str) -> None:
    page.goto(f"{base}/login")
    page.fill('input[name="username"]', USER)
    page.fill('input[name="password"]', password)
    page.click('form:has(input[name="password"]) button[type="submit"]')
    page.wait_for_load_state("networkidle")
    if "/login" in page.url:
        raise RuntimeError("login failed: is RV_PASS the password this database was set up with?")


def _wait_toast(page: Page, count: int, timeout_s: float = 6.0) -> object:
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        toasts = page.evaluate("window.__rvToasts")
        if len(toasts) >= count:
            return toasts[count - 1]
        page.wait_for_timeout(50)
    return None


def _wait_toast_gone(page: Page, timeout_s: float = 8.0) -> None:
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        if not page.evaluate("[...document.querySelectorAll('.toast')].some(t => !t.hidden)"):
            return
        page.wait_for_timeout(100)


def _run(
    page: Page, args: argparse.Namespace, password: str, shots: Path, out: dict[str, object]
) -> bool:
    """Drive the page; return whether the container was stopped (the caller starts it again)."""
    events: list[str] = []
    out["events"] = events
    _login(page, args.base, password)
    page.goto(f"{args.base}/settings")
    page.wait_for_load_state("networkidle")
    out["rows_before"] = page.evaluate(ROWS)
    for iid in (args.edit_id, args.toggle_id, args.delete_id):
        if not page.locator(f"#instance-row-{iid}").count():
            raise RuntimeError(f"no #instance-row-{iid} on Settings")
    page.evaluate(RECORDER)

    page.locator(f"#instance-row-{args.edit_id}").get_by_role(
        "button", name="Edit", exact=True
    ).click()
    form = page.locator("dialog[open] form[data-form-mode]").first
    form.locator('[data-instance-field="name"]').wait_for(timeout=8000)
    page.wait_for_timeout(500)
    with page.expect_response(
        lambda r: "/settings/instances/test-connection" in r.url, timeout=20000
    ) as tc:
        form.locator("button[data-test-connection-btn]").click(timeout=5000)
    page.wait_for_timeout(700)
    out["test_http"] = tc.value.status
    out["save_enabled_before_stop"] = not page.locator("#instance-submit-btn").is_disabled()
    if not out["save_enabled_before_stop"]:
        raise RuntimeError(
            "Save stayed disabled after Test Connection; pick an --edit-id whose test passes"
        )

    events.append(f"{_utc()} docker stop -t 30 {args.container}")
    stop = _docker("stop", "-t", "30", args.container)
    out["state_after_stop"] = _state(args.container)
    events.append(f"{_utc()} stop exit {stop.returncode}, state {out['state_after_stop']}")
    if out["state_after_stop"] != "exited":
        raise RuntimeError(f"{args.container} is {out['state_after_stop']} after docker stop")

    events.append(f"{_utc()} click Save Changes")
    page.locator("#instance-submit-btn").click(timeout=5000)
    out["save_toast"] = _wait_toast(page, 1)
    page.wait_for_timeout(400)
    page.screenshot(path=str(shots / f"{args.shot_prefix}-save.png"))
    out["dialogs_after_save"] = page.locator("dialog[open]").count()
    _wait_toast_gone(page)
    page.keyboard.press("Escape")
    page.wait_for_timeout(600)
    out["dialogs_after_escape"] = page.locator("dialog[open]").count()

    toggle = page.locator(f"#instance-row-{args.toggle_id}").get_by_role(
        "button", name=re.compile(r"^\s*(Enable|Disable)\s*$")
    )
    out["toggle_label"] = toggle.inner_text().strip()
    events.append(f"{_utc()} click {out['toggle_label']} on instance {args.toggle_id}")
    toggle.click(timeout=5000)
    out["toggle_toast"] = _wait_toast(page, 2)
    page.wait_for_timeout(400)
    page.screenshot(path=str(shots / f"{args.shot_prefix}-toggle.png"))
    _wait_toast_gone(page)

    row = page.locator(f"#instance-row-{args.delete_id}")
    name = row.locator('td[data-col="name"]').inner_text().strip()
    events.append(f"{_utc()} click Delete on instance {args.delete_id}, then the in-page confirm")
    row.get_by_role("button", name="Delete", exact=True).click(timeout=5000)
    page.wait_for_function(CONFIRM_OPEN, timeout=5000)
    page.wait_for_timeout(400)
    body = page.locator("#confirm-body").inner_text().strip()
    out["delete_panel"] = body
    # The confirm panel keeps the factory-reset text when the Delete click did not land.
    if name not in body:
        raise RuntimeError(f"the confirm panel does not name {name!r}; not confirming")
    page.locator("#confirm-go").click(timeout=5000)
    out["delete_toast"] = _wait_toast(page, 3)
    page.wait_for_timeout(400)
    page.screenshot(path=str(shots / f"{args.shot_prefix}-delete.png"))

    out["toasts"] = page.evaluate("window.__rvToasts")
    out["send_errors"] = page.evaluate("window.__rvSendErrors")
    out["rows_after"] = page.evaluate(ROWS)
    return True


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0] if __doc__ else None)
    parser.add_argument("base", help="browser URL, rv_bhost LABEL OFFSET")
    parser.add_argument("container", help="the scenario's Houndarr container")
    parser.add_argument("--edit-id", type=int, required=True)
    parser.add_argument("--toggle-id", type=int, required=True)
    parser.add_argument("--delete-id", type=int, required=True)
    parser.add_argument("--health", help="the container's /api/health URL")
    parser.add_argument("--shot-prefix", default="stopped-toasts")
    args = parser.parse_args()

    password = os.environ.get("RV_PASS", "")
    art = os.environ.get("RV_ART", "")
    prefix = os.environ.get("RV_PREFIX", "")
    tmp = os.environ.get("RV_TMP", "")
    if not (password and art and prefix and tmp):
        print("RV_PASS, RV_ART, RV_PREFIX and RV_TMP must be set (source rv.sh)", file=sys.stderr)
        return 2
    if not args.container.startswith(prefix):
        print(
            f"{args.container} does not start with RV_PREFIX {prefix}; refusing to stop it",
            file=sys.stderr,
        )
        return 2
    port = urlsplit(args.base).port
    health = args.health or (f"http://127.0.0.1:{port}/api/health" if port else "")
    if not health:
        print("BASE has no port; pass --health", file=sys.stderr)
        return 2
    shots = Path(art) / "shots"
    shots.mkdir(parents=True, exist_ok=True)

    out: dict[str, object] = {"start": _utc(), "container": args.container}
    rc = 0
    stopped = False
    try:
        with sync_playwright() as pw:
            browser = pw.chromium.launch()
            try:
                page = browser.new_context(viewport={"width": 1280, "height": 900}).new_page()
                stopped = _run(page, args, password, shots, out)
            finally:
                stopped = stopped or _state(args.container) == "exited"
                browser.close()
    except (PlaywrightError, RuntimeError) as exc:
        out["error"] = f"{type(exc).__name__}: {str(exc).splitlines()[0][:300]}"
        rc = 1
    finally:
        if stopped:
            Path(tmp, f"since-{args.container}").write_text(
                datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ") + "\n"
            )
            out["start_exit"] = _docker("start", args.container).returncode
            deadline = time.monotonic() + 90
            while (
                not _healthy(health)
                and time.monotonic() < deadline
                and _state(args.container) == "running"
            ):
                time.sleep(0.5)
            out["state_after_start"] = _state(args.container)
            out["healthy_after_start"] = _healthy(health)
            out["restarted_at"] = _utc()
            if not out["healthy_after_start"]:
                rc = 1
    out["end"] = _utc()
    print(json.dumps(out, indent=1))
    return rc


if __name__ == "__main__":
    sys.exit(main())
