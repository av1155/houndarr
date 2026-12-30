"""Browser end-to-end flows driven by pytest-playwright.

Parametrised by the ``--browser`` flag; the workflow runs chromium,
firefox, and webkit as separate matrix jobs.  Console errors and page
errors are caught by an autouse fixture in ``conftest.py``.
"""

from __future__ import annotations

import json
import re
import uuid
from collections.abc import Callable, Generator
from contextlib import suppress
from datetime import UTC, datetime, timedelta
from http.client import HTTPConnection
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from threading import Event, Thread
from time import sleep
from typing import Any
from urllib.parse import urlsplit

import pytest
from playwright.sync_api import Locator, Page, Request, Route, expect

from houndarr.config import DEFAULT_BATCH_SIZE, DEFAULT_SLEEP_INTERVAL_MINUTES


def _wait_for_connection_ui_idle(page: Page) -> None:
    """Wait until ``#instance-connection-status`` has no status update pending.

    An edit to the type, URL or API key adds ``is-updating`` and queues the
    "Test connection before ..." prompt on an 80 ms timer; a server response
    that lands first cancels it.  Asserting the status text after this wait
    proves no queued prompt is left to overwrite it.
    """
    page.wait_for_function(
        "() => !document.querySelector('#instance-connection-status')"
        "?.classList.contains('is-updating')"
    )


def _wait_for_htmx_idle(page: Page) -> None:
    """Wait until all HTMX request/swap/settle classes are gone.

    Follows the maintainer-suggested pattern from bigskysoftware/htmx
    discussion #2360 for reliable Playwright assertions after HTMX.
    """
    expect(
        page.locator(".htmx-request, .htmx-settling, .htmx-swapping, .htmx-added")
    ).to_have_count(0)


def _wait_until_restored_settings_react(page: Page) -> None:
    """htmx wires a page Back restored after it shows it; a click before that does nothing."""
    page.wait_for_function(
        "() => 'htmx-internal-data' in document.querySelector('[data-open-add-instance-modal]')"
    )


def _expect_dialog_ready(page: Page, form: Locator) -> None:
    """Wait for the instance dialog's form and for htmx to wire its controls.

    htmx 2 processes swapped-in content in its settle step, 20 ms after
    the dialog opens, so a click before that sends no request.
    """
    expect(form).to_be_visible()
    _wait_for_htmx_idle(page)


def _test_connection_and_wait_for_success(page: Page, form: Locator, button: Locator) -> None:
    """Click Test Connection the way a user does and wait for the success state.

    The click blurs the field filled last, and the response from the mock
    on the same Docker network often lands inside the 80 ms that field's
    change event queues its prompt for, so "Connected" next to an enabled
    Save proves the response won (#931).

    The response filter matches any status for the test-connection URL.
    Filtering on ``status == 200`` would hang for the full Playwright
    timeout on a 422 (connection failure) and surface as an opaque
    wait-timeout instead of a legible status code.
    """
    with page.expect_response(
        lambda r: "/settings/instances/test-connection" in r.url
    ) as resp_info:
        button.click()
    resp = resp_info.value
    assert resp.status == 200, f"test-connection returned {resp.status}: {resp.text()}"
    _wait_for_connection_ui_idle(page)
    _wait_for_htmx_idle(page)
    expect(page.locator("#instance-connection-status")).to_contain_text("Connected to")
    expect(form.locator("#instance-submit-btn")).to_be_enabled(timeout=10_000)


def _expect_blocked_url_error_to_stay(page: Page, form: Locator) -> None:
    """Type a loopback URL and click Test Connection at once; the server's error must stay.

    The click blurs the URL field, and the 422 for a blocked address comes
    back faster than the prompt its change event queues (#931).
    """
    form.locator('input[name="url"]').fill("http://127.0.0.1")
    with page.expect_response(
        lambda r: "/settings/instances/test-connection" in r.url
    ) as resp_info:
        form.locator("button[data-test-connection-btn]").click()
    assert resp_info.value.status == 422, resp_info.value.status
    _wait_for_connection_ui_idle(page)
    _wait_for_htmx_idle(page)
    expect(page.locator("#instance-connection-status")).to_contain_text("blocked address range")
    expect(form.locator("#instance-submit-btn")).to_be_disabled()


def _open_filled_add_form(page: Page, mock_sonarr_url: str, name: str) -> Locator:
    """Open the Add Instance dialog and fill a Sonarr instance against the mock."""
    page.get_by_role("button", name=re.compile(r"add\s*instance", re.I)).first.click()
    add_form = page.locator('form[data-form-mode="add"]')
    _expect_dialog_ready(page, add_form)
    add_form.locator('input[name="name"]').fill(name)
    add_form.locator('select[name="type"]').select_option("sonarr")
    add_form.locator('input[name="url"]').fill(mock_sonarr_url)
    add_form.locator('input[name="api_key"]').fill("e2e-sonarr-key")
    return add_form


def _submit_form(form: Locator) -> None:
    """Submit the form via ``HTMLFormElement.requestSubmit``.

    Clicking the submit button fires a blur/change event on the
    previously focused field, which the settings JS interprets as
    ``connection details changed`` and disables the submit button
    before the native browser can forward the click to the form's
    submit handler.  ``requestSubmit`` bypasses the click chain and
    dispatches a real ``submit`` event that HTMX intercepts, without
    the blur side effect.
    """
    form.evaluate("form => form.requestSubmit()")


def _open_admin_dropdown(page: Page) -> None:
    """Click the Admin toggle and wait for the panel to stop moving.

    Commit fdeeb74 made ``#admin-body`` start at ``height:0; opacity:0``
    on every page load, so any test that clicks into an element nested
    inside the dropdown needs to open it first. Playwright would
    otherwise wait 30s for a zero-height element to become actionable
    and fail with ``pointer events intercepted``.

    ``data-open`` is not a settled signal on its own. ``setOpen`` in
    static/js/settings.js flips it at the *start* of the 260ms expand,
    then animates the height, so releasing on the attribute hands back
    control while the controls at the bottom of the panel are still
    travelling. Playwright decides a target is stable by comparing its
    box across two frames, and late in an eased transition the per-frame
    delta is small enough for that to pass, so the click dispatches
    against coordinates that go stale before the event lands. It reports
    success and the page handler never fires.

    Both branches of ``setOpen`` finish by writing an inline
    ``height: auto``: the animated one in its end-of-transition timer,
    the prefers-reduced-motion one immediately. That makes the inline
    height the one observable meaning "geometry is final" in either
    mode. Read the CSSOM property rather than the computed style, which
    resolves ``auto`` to pixels and so can never match.
    """
    panel = page.locator("#admin-grouped")
    if panel.get_attribute("data-open") != "true":
        page.locator("#admin-toggle").click()
    # Keep asserting the attribute: it is what proves the toggle click
    # registered at all rather than being swallowed by setOpen's
    # re-entrancy guard, and it fails with a clearer message than the
    # settle wait below would.
    expect(panel).to_have_attribute("data-open", "true")
    page.wait_for_function(
        "() => document.getElementById('admin-body')?.style.height === 'auto'",
        timeout=5_000,
    )


def _open_admin_without_htmx(page: Page, houndarr_url: str, console_guard) -> None:
    """Open Settings > Admin in a browser that could not load htmx."""
    for p in (r"Failed to load resource", r"htmx"):
        console_guard.allow(p)
    page.route("**/static/js/htmx.min.js*", lambda route: route.abort())
    page.goto(f"{houndarr_url}/settings")
    _open_admin_dropdown(page)


# Every type-gated control in the instance form, with the types that show it.
_TYPE_GATED_CONTROLS: tuple[tuple[str, frozenset[str]], ...] = (
    ('p:has-text("Sonarr-based, focuses on studios.")', frozenset({"whisparr_v2"})),
    ('p:has-text("Radarr-based, focuses on scenes.")', frozenset({"whisparr_v3"})),
    ('[name="sonarr_search_mode"]', frozenset({"sonarr"})),
    ('[name="lidarr_search_mode"]', frozenset({"lidarr"})),
    ('[name="readarr_search_mode"]', frozenset({"readarr"})),
    ('[name="whisparr_v2_search_mode"]', frozenset({"whisparr_v2"})),
    ('[name="cutoff_sonarr_search_mode"]', frozenset({"sonarr"})),
    ('[name="cutoff_lidarr_search_mode"]', frozenset({"lidarr"})),
    ('[name="cutoff_readarr_search_mode"]', frozenset({"readarr"})),
    ('[name="upgrade_series_window_size"]', frozenset({"sonarr", "whisparr_v2"})),
    ('[name="upgrade_sonarr_search_mode"]', frozenset({"sonarr"})),
    ('[name="upgrade_lidarr_search_mode"]', frozenset({"lidarr"})),
    ('[name="upgrade_readarr_search_mode"]', frozenset({"readarr"})),
    ('[name="upgrade_whisparr_v2_search_mode"]', frozenset({"whisparr_v2"})),
)


def _assert_type_gated_controls(form: Locator, instance_type: str) -> None:
    """Assert each type-gated control is shown exactly for the types that use it."""
    for selector, types in _TYPE_GATED_CONTROLS:
        control = form.locator(selector)
        expect(control).to_have_count(1)
        if instance_type in types:
            expect(control, f"{selector} hidden for {instance_type}").to_be_visible()
        else:
            expect(control, f"{selector} shown for {instance_type}").to_be_hidden()


def _assert_hiding_restores_series_window(form: Locator, rendered_value: str) -> None:
    """Switch a Sonarr form with an out-of-range window to Radarr; no hidden field may be invalid.

    The browser cannot point at a hidden invalid field, so it would block Save silently.
    """
    window = form.locator('[name="upgrade_series_window_size"]')
    window.fill("0")
    expect(window).to_have_value("0")
    form.locator('select[name="type"]').select_option("radarr")
    expect(window).to_be_hidden()
    expect(window).to_have_value(rendered_value)
    hidden_invalid = form.evaluate(
        "f => [...f.elements]"
        ".filter((el) => el.willValidate && !el.validity.valid && !el.checkVisibility())"
        ".map((el) => el.name)"
    )
    assert hidden_invalid == [], f"hidden fields fail validation: {hidden_invalid}"


@pytest.mark.integration
def test_full_instance_lifecycle(
    logged_in_page: Page, houndarr_url: str, mock_sonarr_url: str, console_guard
) -> None:
    """Add an instance against the mock *arr, then flip search_order and verify persistence.

    Combines add and edit into one linear user story so the test does
    not depend on any sibling test's state.

    The instance name is randomised per invocation so that a
    ``pytest-rerunfailures`` retry (the CI job runs ``--reruns 2``) does
    not collide with the row the previous attempt left behind.  The
    edit-flow row lookup then targets the row by this unique name
    instead of ``.first``, so retries remain idempotent.
    """
    for p in _EXPECTED_422_CONSOLE_NOISE:
        console_guard.allow(p)
    page = logged_in_page
    instance_name = f"E2E Sonarr {uuid.uuid4().hex[:8]}"
    page.goto(f"{houndarr_url}/settings")

    # Open the add modal.
    page.get_by_role("button", name=re.compile(r"add\s*instance", re.I)).first.click()
    add_form = page.locator('form[data-form-mode="add"]')
    _expect_dialog_ready(page, add_form)

    # Fill in the form against the mock Sonarr.
    add_form.locator('input[name="name"]').fill(instance_name)
    add_form.locator('select[name="type"]').select_option("sonarr")
    add_form.locator('input[name="url"]').fill(mock_sonarr_url)
    add_form.locator('input[name="api_key"]').fill("e2e-sonarr-key")

    # Test Connection must succeed before Save is enabled.
    _test_connection_and_wait_for_success(
        page, add_form, add_form.locator("button[data-test-connection-btn]")
    )

    # Save.
    _submit_form(add_form)
    expect(page.locator("#instance-tbody")).to_contain_text(instance_name, timeout=10_000)

    # Re-open to verify the default persisted as Random.  Scope the
    # row lookup by the unique name so retries cannot open the wrong row.
    row = page.locator("#instance-tbody tr").filter(has_text=instance_name)
    row.locator('button[hx-get^="/settings/instances/"]').click()
    edit_form = page.locator('form[data-form-mode="edit"]')
    _expect_dialog_ready(page, edit_form)
    expect(edit_form.locator('select[name="search_order"]')).to_have_value("random")

    # Flip to Chronological.  The edit form always starts with
    # connection_verified=false, so re-run the connection test first.
    edit_form.locator('select[name="search_order"]').select_option("chronological")
    edit_form.locator('select[name="cutoff_sonarr_search_mode"]').select_option("season_context")
    # Not the default 5, so the hide check below can tell the stored value from the default.
    edit_form.locator('[name="upgrade_series_window_size"]').fill("37")
    _expect_blocked_url_error_to_stay(page, edit_form)
    edit_form.locator('input[name="url"]').fill(mock_sonarr_url)
    _test_connection_and_wait_for_success(
        page, edit_form, edit_form.locator("button[data-test-connection-btn]")
    )
    _submit_form(edit_form)
    expect(edit_form).to_be_hidden(timeout=10_000)

    # Re-open the same row and verify persistence.
    row.locator('button[hx-get^="/settings/instances/"]').click()
    reopened = page.locator('form[data-form-mode="edit"]')
    _expect_dialog_ready(page, reopened)
    expect(reopened.locator('select[name="search_order"]')).to_have_value("chronological")
    cutoff_mode = reopened.locator('select[name="cutoff_sonarr_search_mode"]')
    expect(cutoff_mode).to_have_value("season_context")
    expect(reopened.locator('[name="upgrade_series_window_size"]')).to_have_value("37")

    # The Edit form's Type select stays editable, so its gated controls follow it too.
    _assert_type_gated_controls(reopened, "sonarr")
    _assert_hiding_restores_series_window(reopened, "37")
    _assert_type_gated_controls(reopened, "radarr")
    reopened.locator('select[name="type"]').select_option("whisparr_v2")
    _assert_type_gated_controls(reopened, "whisparr_v2")

    reopened.locator("[data-reset-instance-form]").click()
    expect(cutoff_mode).to_have_value("episode")


@pytest.mark.integration
def test_add_form_type_gated_controls_follow_type(logged_in_page: Page, houndarr_url: str) -> None:
    """Each Type pick in the Add form shows that type's controls and hides the rest."""
    page = logged_in_page
    page.goto(f"{houndarr_url}/settings")
    page.get_by_role("button", name=re.compile(r"add\s*instance", re.I)).first.click()
    add_form = page.locator('form[data-form-mode="add"]')
    _expect_dialog_ready(page, add_form)
    type_select = add_form.locator('select[name="type"]')
    expect(type_select).to_have_value("radarr")
    _assert_type_gated_controls(add_form, "radarr")

    for instance_type in (
        "sonarr",
        "radarr",
        "whisparr_v2",
        "lidarr",
        "readarr",
        "whisparr_v3",
        "sonarr",
    ):
        type_select.select_option(instance_type)
        _assert_type_gated_controls(add_form, instance_type)

    _assert_hiding_restores_series_window(add_form, "5")


# ---------------------------------------------------------------------------
# 4xx error surface regression guards
#
# HTMX 2.x defaults ``responseHandling`` to ``swap: false`` for 4xx/5xx.
# Houndarr's routes return 422 with ``HX-Retarget`` / ``HX-Reswap`` /
# ``HX-Trigger`` headers and a rendered error body; those headers are
# no-ops unless the client config says 4xx should swap.  ``base.html``
# overrides ``htmx.config.responseHandling`` via a meta tag so the
# server-emitted retargets actually land.  Each test below triggers a
# different 4xx surface and asserts the error body is visible, so a
# future meta-tag edit can't silently regress the whole app to silent
# failure again.
# ---------------------------------------------------------------------------


_EXPECTED_422_CONSOLE_NOISE = [
    r"Failed to load resource: the server responded with a status of 422",
    r"Response Status Error Code 422",
]


@pytest.mark.integration
def test_save_instance_4xx_renders_error(
    logged_in_page: Page,
    houndarr_url: str,
    mock_sonarr_url: str,
    console_guard,
) -> None:
    """Saving the add form without a verified connection should render the
    server-provided error text in ``#instance-connection-status``."""
    for p in _EXPECTED_422_CONSOLE_NOISE:
        console_guard.allow(p)
    page = logged_in_page
    page.goto(f"{houndarr_url}/settings")
    page.get_by_role("button", name=re.compile(r"add\s*instance", re.I)).first.click()
    add_form = page.locator('form[data-form-mode="add"]')
    _expect_dialog_ready(page, add_form)

    add_form.locator('input[name="name"]').fill(f"E2E Guard {uuid.uuid4().hex[:8]}")
    add_form.locator('select[name="type"]').select_option("sonarr")
    add_form.locator('input[name="url"]').fill(mock_sonarr_url)
    add_form.locator('input[name="api_key"]').fill("guard-key")

    # requestSubmit with ``connection_verified=false`` in the hidden input
    # triggers the 422 guard path in routes/settings/instances.py
    # (instance_create, the connection_verified != "true" branch).
    with page.expect_response(
        lambda r: r.url.endswith("/settings/instances") and r.request.method == "POST"
    ) as resp_info:
        _submit_form(add_form)
    assert resp_info.value.status == 422, resp_info.value.status
    _wait_for_connection_ui_idle(page)
    _wait_for_htmx_idle(page)

    expect(page.locator("#instance-connection-status")).to_contain_text(
        "Test connection successfully before adding.",
        timeout=5_000,
    )


@pytest.mark.integration
def test_number_typed_in_exponent_form_saves_its_value(
    logged_in_page: Page, houndarr_url: str, mock_sonarr_url: str
) -> None:
    """``1e2`` is a whole number to a step-1 number input, which submits the text as typed.

    The server rejects exponent notation, so the form must send the parsed
    value; otherwise the save fails and the dialog closes with nothing saved.
    """
    page = logged_in_page
    instance_name = f"E2E Exponent {uuid.uuid4().hex[:8]}"
    page.goto(f"{houndarr_url}/settings")
    page.get_by_role("button", name=re.compile(r"add\s*instance", re.I)).first.click()
    add_form = page.locator('form[data-form-mode="add"]')
    _expect_dialog_ready(page, add_form)

    add_form.locator('input[name="name"]').fill(instance_name)
    add_form.locator('select[name="type"]').select_option("sonarr")
    add_form.locator('input[name="url"]').fill(mock_sonarr_url)
    add_form.locator('input[name="api_key"]').fill("e2e-exponent-key")
    add_form.locator('input[name="batch_size"]').fill("1e2")
    _test_connection_and_wait_for_success(
        page, add_form, add_form.locator("button[data-test-connection-btn]")
    )

    with page.expect_response(
        lambda r: r.url.endswith("/settings/instances") and r.request.method == "POST"
    ) as resp_info:
        _submit_form(add_form)
    assert resp_info.value.status == 200, resp_info.value.status
    expect(page.locator("#instance-tbody")).to_contain_text(instance_name, timeout=10_000)

    row = page.locator("#instance-tbody tr").filter(has_text=instance_name)
    row.locator('button[hx-get^="/settings/instances/"]').click()
    edit_form = page.locator('form[data-form-mode="edit"]')
    _expect_dialog_ready(page, edit_form)
    expect(edit_form.locator('input[name="batch_size"]')).to_have_value("100")


@pytest.mark.integration
def test_test_connection_4xx_renders_error(
    logged_in_page: Page, houndarr_url: str, console_guard
) -> None:
    """Test Connection against an SSRF-blocked URL (loopback) should render
    the server-provided error text in ``#instance-connection-status``."""
    for p in _EXPECTED_422_CONSOLE_NOISE:
        console_guard.allow(p)
    page = logged_in_page
    page.goto(f"{houndarr_url}/settings")
    page.get_by_role("button", name=re.compile(r"add\s*instance", re.I)).first.click()
    add_form = page.locator('form[data-form-mode="add"]')
    _expect_dialog_ready(page, add_form)

    add_form.locator('input[name="name"]').fill(f"E2E SSRF {uuid.uuid4().hex[:8]}")
    add_form.locator('select[name="type"]').select_option("sonarr")
    add_form.locator('input[name="api_key"]').fill("guard-key")
    _expect_blocked_url_error_to_stay(page, add_form)


@pytest.mark.integration
@pytest.mark.parametrize(
    ("tested_url", "result_status"),
    [(None, 200), ("http://127.0.0.1", 422)],
    ids=["success", "failure"],
)
def test_connection_result_for_edited_details_is_dropped(
    logged_in_page: Page,
    houndarr_url: str,
    mock_sonarr_url: str,
    console_guard,
    tested_url: str | None,
    result_status: int,
) -> None:
    """A test result that lands after the URL was edited neither verifies nor fails the new URL."""
    for p in _EXPECTED_422_CONSOLE_NOISE:
        console_guard.allow(p)
    page = logged_in_page
    page.goto(f"{houndarr_url}/settings")
    add_form = _open_filled_add_form(page, mock_sonarr_url, f"E2E Stale {uuid.uuid4().hex[:8]}")
    if tested_url is not None:
        add_form.locator('input[name="url"]').fill(tested_url)
    status = page.locator("#instance-connection-status")
    prompt = "Test connection before adding this instance."

    held: list[Route] = []

    def hold(route: Route) -> None:
        held.append(route)

    pattern = re.compile(r"/settings/instances/test-connection$")
    page.route(pattern, hold)
    try:
        test_btn = add_form.locator("button[data-test-connection-btn]")
        test_btn.click()
        expect(test_btn).to_have_class(re.compile(r"\bis-testing\b"))
        add_form.locator('input[name="url"]').fill("http://10.255.255.1:8989")
        # The edit's prompt is on screen before the old result arrives.
        _wait_for_connection_ui_idle(page)
        expect(status).to_contain_text(prompt)
        assert len(held) == 1, f"expected one held test-connection request, got {len(held)}"

        with page.expect_response(
            lambda r: "/settings/instances/test-connection" in r.url
        ) as resp_info:
            held[0].continue_()
        assert resp_info.value.status == result_status, resp_info.value.status
        _wait_for_htmx_idle(page)

        expect(status).to_contain_text(prompt)
        expect(status).not_to_contain_text("Connected")
        expect(status).not_to_contain_text("blocked")
        expect(add_form.locator("#instance-submit-btn")).to_be_disabled()
        expect(add_form.locator("#instance-connection-verified")).to_have_value("false")
        expect(test_btn).not_to_have_class(re.compile(r"\bis-(success|error)\b"))
    finally:
        page.unroute(pattern)


@pytest.mark.integration
def test_save_refusal_for_edited_details_is_dropped(
    logged_in_page: Page, houndarr_url: str, mock_sonarr_url: str, console_guard
) -> None:
    """A save refusal that lands after the URL was edited keeps the edit's prompt."""
    for p in _EXPECTED_422_CONSOLE_NOISE:
        console_guard.allow(p)
    page = logged_in_page
    page.goto(f"{houndarr_url}/settings")
    add_form = _open_filled_add_form(
        page, mock_sonarr_url, f"E2E Stale save {uuid.uuid4().hex[:8]}"
    )
    _test_connection_and_wait_for_success(
        page, add_form, add_form.locator("button[data-test-connection-btn]")
    )
    add_form.locator('input[name="cooldown_days"]').fill("99999")
    status = page.locator("#instance-connection-status")
    changed = "Connection details changed. Test again to enable Add Instance."

    held: list[Route] = []

    def hold(route: Route) -> None:
        if route.request.method == "POST":
            held.append(route)
        else:
            route.continue_()

    pattern = re.compile(r"/settings/instances$")
    page.route(pattern, hold)
    try:
        add_form.locator("#instance-submit-btn").click()
        add_form.locator('input[name="url"]').fill("http://10.255.255.1:8989")
        _wait_for_connection_ui_idle(page)
        expect(status).to_contain_text(changed)
        assert len(held) == 1, f"expected one held save request, got {len(held)}"

        with page.expect_response(
            lambda r: r.url.endswith("/settings/instances") and r.request.method == "POST"
        ) as resp_info:
            held[0].continue_()
        assert resp_info.value.status == 422, resp_info.value.status
        _wait_for_htmx_idle(page)

        expect(status).to_contain_text(changed)
        expect(status).not_to_contain_text("Cooldown (days)")
        expect(add_form.locator("#instance-submit-btn")).to_be_disabled()
    finally:
        page.unroute(pattern)


@pytest.mark.integration
def test_double_click_on_add_instance_saves_once(
    logged_in_page: Page, houndarr_url: str, mock_sonarr_url: str
) -> None:
    """The second click of a double-click on Save must not add a second copy."""
    page = logged_in_page
    instance_name = f"E2E Double {uuid.uuid4().hex[:8]}"
    page.goto(f"{houndarr_url}/settings")
    add_form = _open_filled_add_form(page, mock_sonarr_url, instance_name)
    _test_connection_and_wait_for_success(
        page, add_form, add_form.locator("button[data-test-connection-btn]")
    )

    saves: list[str] = []

    def record(request: Request) -> None:
        if request.method == "POST" and request.url.endswith("/settings/instances"):
            saves.append(request.url)

    page.on("request", record)
    add_form.locator("#instance-submit-btn").dblclick()
    rows = page.locator("#instance-tbody tr").filter(has_text=instance_name)
    expect(rows).to_have_count(1, timeout=10_000)
    expect(page.locator("dialog#add-instance-modal[open]")).to_have_count(0)
    _wait_for_htmx_idle(page)
    assert len(saves) == 1, f"double-click sent {len(saves)} saves"

    page.reload()
    expect(page.locator("#instance-tbody tr").filter(has_text=instance_name)).to_have_count(1)


@pytest.mark.integration
@pytest.mark.parametrize(
    ("failure", "message"),
    [("http-404", "Request failed (HTTP 404)"), ("network", "Could not reach Houndarr")],
)
def test_instance_dialog_that_fails_to_open_shows_a_toast(
    logged_in_page: Page, houndarr_url: str, console_guard, failure: str, message: str
) -> None:
    """A dialog whose form fails to load (a 404 or no answer) shows a toast instead of nothing.

    Edit on a row deleted in another tab gets that 404; the Add button's
    request takes the same path and needs no instance to exist.
    """
    for p in [
        r"Failed to load resource: the server responded with a status of 404",
        r"Response Status Error Code 404",
        r"net::ERR_FAILED",
    ]:
        console_guard.allow(p)
    page = logged_in_page
    page.goto(f"{houndarr_url}/settings")

    def fail(route: Route) -> None:
        if failure == "http-404":
            route.fulfill(status=404, body="Not found")
        else:
            route.abort("failed")

    pattern = re.compile(r"/settings/instances/add-form$")
    page.route(pattern, fail)
    try:
        page.get_by_role("button", name=re.compile(r"add\s*instance", re.I)).first.click()
        expect(page.locator("#toast")).to_be_visible(timeout=4_000)
        expect(page.locator("#toast")).to_contain_text(message)
        expect(page.locator("dialog#add-instance-modal[open]")).to_have_count(0)
    finally:
        page.unroute(pattern)


@pytest.mark.integration
def test_refused_setting_keeps_save_enabled(
    logged_in_page: Page, houndarr_url: str, mock_sonarr_url: str, console_guard
) -> None:
    """A save refused for a setting needs no new connection test once the setting is fixed."""
    for p in _EXPECTED_422_CONSOLE_NOISE:
        console_guard.allow(p)
    page = logged_in_page
    instance_name = f"E2E Setting {uuid.uuid4().hex[:8]}"
    page.goto(f"{houndarr_url}/settings")
    add_form = _open_filled_add_form(page, mock_sonarr_url, instance_name)
    _test_connection_and_wait_for_success(
        page, add_form, add_form.locator("button[data-test-connection-btn]")
    )

    cooldown = add_form.locator('input[name="cooldown_days"]')
    save = add_form.locator("#instance-submit-btn")
    cooldown.fill("99999")
    with page.expect_response(
        lambda r: r.url.endswith("/settings/instances") and r.request.method == "POST"
    ) as resp_info:
        # From the keyboard: Save turns off while it runs, so it must get its focus back.
        save.focus()
        page.keyboard.press("Enter")
    assert resp_info.value.status == 422, resp_info.value.status
    _wait_for_htmx_idle(page)
    expect(page.locator("#instance-connection-status")).to_contain_text(
        "Cooldown (days) must be 3650 or less."
    )
    expect(save).to_be_enabled()
    expect(save).to_be_focused()
    expect(add_form.locator("#instance-connection-verified")).to_have_value("true")
    # The refusal ended the save, so a later test result can turn Save on again.
    _test_connection_and_wait_for_success(
        page, add_form, add_form.locator("button[data-test-connection-btn]")
    )

    cooldown.fill("7")
    with page.expect_response(
        lambda r: r.url.endswith("/settings/instances") and r.request.method == "POST"
    ) as resp_info:
        save.click()
    assert resp_info.value.status == 200, resp_info.value.status
    expect(page.locator("#instance-tbody")).to_contain_text(instance_name, timeout=10_000)


@pytest.mark.integration
def test_connection_result_during_a_save_keeps_save_off(
    logged_in_page: Page, houndarr_url: str, mock_sonarr_url: str
) -> None:
    """A test result that lands while a save runs must not turn Save on.

    A second click would then queue another save and add a second copy.
    Save must also still be off once the save succeeds and the dialog closes.
    """
    page = logged_in_page
    instance_name = f"E2E Save lock {uuid.uuid4().hex[:8]}"
    page.goto(f"{houndarr_url}/settings")
    add_form = _open_filled_add_form(page, mock_sonarr_url, instance_name)
    test_btn = add_form.locator("button[data-test-connection-btn]")
    _test_connection_and_wait_for_success(page, add_form, test_btn)
    save = add_form.locator("#instance-submit-btn")
    # Runs after settings.js's own listener, so it sees Save as the dialog starts to close.
    page.evaluate(
        """() => {
            window.__saveDisabledAfterSave = [];
            document.body.addEventListener('htmx:afterRequest', (evt) => {
                if (evt.detail.elt.matches('form[data-form-mode]')) {
                    window.__saveDisabledAfterSave.push(
                        document.querySelector('#instance-submit-btn').disabled,
                    );
                }
            });
        }"""
    )

    tests: list[Route] = []
    saves: list[Route] = []

    def hold(route: Route) -> None:
        if route.request.url.endswith("/test-connection"):
            tests.append(route)
        elif route.request.method == "POST":
            saves.append(route)
        else:
            route.continue_()

    pattern = re.compile(r"/settings/instances(/test-connection)?$")
    page.route(pattern, hold)
    try:
        test_btn.click()
        expect(test_btn).to_have_class(re.compile(r"\bis-testing\b"))
        save.click()
        expect(save).to_be_disabled()

        with page.expect_response(lambda r: "/settings/instances/test-connection" in r.url):
            tests[0].continue_()
        expect(test_btn).to_have_class(re.compile(r"\bis-success\b"))
        expect(save).to_be_disabled()
        assert len(saves) == 1, f"expected one held save, got {len(saves)}"

        with page.expect_response(
            lambda r: r.url.endswith("/settings/instances") and r.request.method == "POST"
        ) as resp_info:
            saves[0].continue_()
        assert resp_info.value.status == 200, resp_info.value.status
        page.wait_for_function("() => window.__saveDisabledAfterSave.length === 1")
        assert page.evaluate("() => window.__saveDisabledAfterSave") == [True]
        expect(page.locator("#instance-tbody tr").filter(has_text=instance_name)).to_have_count(1)
    finally:
        page.unroute(pattern)


@pytest.mark.integration
def test_save_from_a_cancelled_dialog_leaves_the_next_one_open(
    logged_in_page: Page, houndarr_url: str, mock_sonarr_url: str
) -> None:
    """A save that finishes after its dialog was cancelled must not close the next dialog.

    Cancel does not stop a running save, so it still adds its row; the dialog
    opened since then keeps what the user typed.
    """
    page = logged_in_page
    first_name = f"E2E Cancelled {uuid.uuid4().hex[:8]}"
    page.goto(f"{houndarr_url}/settings")
    add_form = _open_filled_add_form(page, mock_sonarr_url, first_name)
    _test_connection_and_wait_for_success(
        page, add_form, add_form.locator("button[data-test-connection-btn]")
    )

    held: list[Route] = []

    def hold(route: Route) -> None:
        if route.request.method == "POST":
            held.append(route)
        else:
            route.continue_()

    pattern = re.compile(r"/settings/instances$")
    page.route(pattern, hold)
    try:
        add_form.locator("#instance-submit-btn").click()
        page.locator('#add-instance-modal [data-close-add-instance-modal="true"]').first.click()
        expect(page.locator("dialog#add-instance-modal[open]")).to_have_count(0)

        page.get_by_role("button", name=re.compile(r"add\s*instance", re.I)).first.click()
        next_form = page.locator('form[data-form-mode="add"]')
        _expect_dialog_ready(page, next_form)
        next_form.locator('input[name="name"]').fill("Typed after cancel")
        assert len(held) == 1, f"expected one held save, got {len(held)}"

        with page.expect_response(
            lambda r: r.url.endswith("/settings/instances") and r.request.method == "POST"
        ) as resp_info:
            held[0].continue_()
        assert resp_info.value.status == 200, resp_info.value.status
        expect(page.locator("#instance-tbody")).to_contain_text(first_name, timeout=10_000)
        _wait_for_htmx_idle(page)
        page.wait_for_timeout(500)  # past the dialog's 160 ms close animation

        expect(page.locator("dialog#add-instance-modal[open]")).to_have_count(1)
        expect(next_form.locator('input[name="name"]')).to_have_value("Typed after cancel")
        # Checked once, not retried: a toast fades on its own.
        toasts = page.locator("#toast:visible, #add-instance-modal > .toast:visible")
        assert toasts.count() == 0, toasts.all_inner_texts()
    finally:
        page.unroute(pattern)


@pytest.mark.integration
def test_save_for_a_deleted_instance_says_so_and_moves_focus(
    logged_in_page: Page, houndarr_url: str, mock_sonarr_url: str, console_guard
) -> None:
    """Save Changes on an instance deleted in another tab shows why and asks for a new test.

    Save stays off, so keyboard focus moves to Test Connection instead of the page.
    """
    for p in _EXPECTED_422_CONSOLE_NOISE:
        console_guard.allow(p)
    page = logged_in_page
    instance_name = f"E2E Deleted {uuid.uuid4().hex[:8]}"
    page.goto(f"{houndarr_url}/settings")
    add_form = _open_filled_add_form(page, mock_sonarr_url, instance_name)
    _test_connection_and_wait_for_success(
        page, add_form, add_form.locator("button[data-test-connection-btn]")
    )
    _submit_form(add_form)
    row = page.locator("#instance-tbody tr").filter(has_text=instance_name)
    expect(row).to_have_count(1, timeout=10_000)

    row.locator('button[hx-get^="/settings/instances/"]').click()
    edit_form = page.locator('form[data-form-mode="edit"]')
    _expect_dialog_ready(page, edit_form)
    test_btn = edit_form.locator("button[data-test-connection-btn]")
    _test_connection_and_wait_for_success(page, edit_form, test_btn)

    other = page.context.new_page()
    other.goto(f"{houndarr_url}/settings")
    other_row = other.locator("#instance-tbody tr").filter(has_text=instance_name)
    other_row.locator("button[hx-delete]").click()
    other.locator("#confirm-go").click()
    expect(other_row).to_have_count(0, timeout=5_000)
    other.close()

    save = edit_form.locator("#instance-submit-btn")
    with page.expect_response(
        lambda r: r.request.method == "POST" and re.search(r"/settings/instances/\d+$", r.url)
    ) as resp_info:
        save.focus()
        page.keyboard.press("Enter")
    assert resp_info.value.status == 422, resp_info.value.status
    expect(page.locator("#instance-connection-status")).to_contain_text("Instance not found.")
    expect(save).to_be_disabled()
    expect(test_btn).to_be_focused()
    # Checked once, not retried: a toast fades on its own. With the dialog open it is drawn
    # as a copy inside the dialog.
    toasts = page.locator("#toast:visible, #add-instance-modal > .toast:visible")
    assert toasts.count() == 0, toasts.all_inner_texts()


@pytest.mark.integration
def test_run_now_clicked_again_stays_running_until_its_own_response(
    logged_in_page: Page, houndarr_url: str, mock_sonarr_url: str
) -> None:
    """A second Run now during the Queued hold stays Running while its request is in flight.

    The first request's hold timer used to reset the button to an enabled
    Run now 900 ms after Queued, with the second request still running.
    """
    page = logged_in_page
    instance_name = f"E2E Run now {uuid.uuid4().hex[:8]}"
    page.goto(f"{houndarr_url}/settings")
    add_form = _open_filled_add_form(page, mock_sonarr_url, instance_name)
    _test_connection_and_wait_for_success(
        page, add_form, add_form.locator("button[data-test-connection-btn]")
    )
    _submit_form(add_form)
    expect(page.locator("#instance-tbody")).to_contain_text(instance_name, timeout=10_000)

    accepted = {"status": 202, "content_type": "application/json", "body": '{"status":"accepted"}'}
    calls: list[Route] = []

    def respond(route: Route) -> None:
        calls.append(route)
        if len(calls) == 1:
            route.fulfill(**accepted)

    pattern = re.compile(r"/api/instances/\d+/run-now$")
    page.route(pattern, respond)
    try:
        page.goto(f"{houndarr_url}/")
        card = page.locator(".dash-card").filter(
            has=page.locator(".dash-card__name", has_text=instance_name)
        )
        button = card.locator('[data-run-now-btn="true"]')
        label = button.locator("[data-run-now-label]")
        expect(button).to_be_enabled()
        instance_id = button.get_attribute("data-instance-id")

        button.click()
        # Polls every frame: the Queued hold is the only window a second click can land in.
        page.wait_for_function(
            """id => document.querySelector(
                `[data-run-now-btn][data-instance-id="${id}"] [data-run-now-label]`
            )?.textContent === 'Queued'""",
            arg=instance_id,
        )
        button.click()
        expect(label).to_have_text("Running…")

        page.wait_for_timeout(1_500)
        expect(label).to_have_text("Running…")
        expect(button).to_be_disabled()
        assert len(calls) == 2, f"expected two run-now requests, got {len(calls)}"

        calls[1].fulfill(**accepted)
        expect(label).to_have_text("Queued")
        expect(label).to_have_text("Run now")
        expect(button).to_be_enabled()
    finally:
        for route in calls[1:]:
            with suppress(Exception):
                route.fulfill(**accepted)
        page.unroute(pattern)


_EXPECTED_409_CONSOLE_NOISE = [
    r"Failed to load resource: the server responded with a status of 409",
    r"Response Status Error Code 409",
]
_EXPECTED_404_CONSOLE_NOISE = [
    r"Failed to load resource: the server responded with a status of 404",
    r"Response Status Error Code 404",
]


def _add_instance_and_open_its_card(
    page: Page, houndarr_url: str, mock_sonarr_url: str, instance_name: str
) -> Locator:
    """Add a Sonarr instance, open the dashboard, return its Run now button."""
    page.goto(f"{houndarr_url}/settings")
    add_form = _open_filled_add_form(page, mock_sonarr_url, instance_name)
    _test_connection_and_wait_for_success(
        page, add_form, add_form.locator("button[data-test-connection-btn]")
    )
    _submit_form(add_form)
    expect(page.locator("#instance-tbody")).to_contain_text(instance_name, timeout=10_000)
    page.goto(f"{houndarr_url}/")
    card = page.locator(".dash-card").filter(
        has=page.locator(".dash-card__name", has_text=instance_name)
    )
    button = card.locator('[data-run-now-btn="true"]')
    expect(button).to_be_enabled()
    return button


@pytest.mark.integration
def test_run_now_refusal_shows_the_reason(
    logged_in_page: Page, houndarr_url: str, mock_sonarr_url: str, console_guard
) -> None:
    """Run now on an instance disabled in another tab shows the server's 409 reason (#941).

    The card keeps its button enabled until the dashboard's next poll, which
    is held here so the click always reaches the server.
    """
    for p in _EXPECTED_409_CONSOLE_NOISE:
        console_guard.allow(p)
    page = logged_in_page
    instance_name = f"E2E Refused {uuid.uuid4().hex[:8]}"
    button = _add_instance_and_open_its_card(page, houndarr_url, mock_sonarr_url, instance_name)

    held: list[Route] = []
    status_pattern = re.compile(r"/api/status")
    page.route(status_pattern, lambda route: held.append(route))
    try:
        other = page.context.new_page()
        other.goto(f"{houndarr_url}/settings")
        toggle = (
            other.locator("#instance-tbody tr")
            .filter(has_text=instance_name)
            .locator('button[hx-post*="/toggle-enabled"]')
        )
        toggle.click()
        expect(toggle).to_have_text(re.compile(r"Enable", re.I), timeout=5_000)
        other.close()

        with page.expect_response(lambda r: r.url.endswith("/run-now")) as resp_info:
            button.click()
        assert resp_info.value.status == 409, resp_info.value.status
        expect(page.locator("#toast")).to_have_text("Instance is disabled")
    finally:
        page.unroute(status_pattern)
        for route in held:
            with suppress(Exception):
                route.continue_()


@pytest.mark.integration
def test_run_now_failure_without_a_reason_keeps_the_generic_toast(
    logged_in_page: Page, houndarr_url: str, mock_sonarr_url: str, console_guard
) -> None:
    """Only a 409 with a JSON ``detail`` replaces the generic text, never a 404's or plain text."""
    for p in _EXPECTED_409_CONSOLE_NOISE + _EXPECTED_404_CONSOLE_NOISE:
        console_guard.allow(p)
    page = logged_in_page
    instance_name = f"E2E Generic {uuid.uuid4().hex[:8]}"
    button = _add_instance_and_open_its_card(page, houndarr_url, mock_sonarr_url, instance_name)
    label = button.locator("[data-run-now-label]")

    responses = [
        {"status": 409, "content_type": "text/plain", "body": "Conflict"},
        {"status": 404, "content_type": "application/json", "body": '{"detail":"Not Found"}'},
    ]
    pattern = re.compile(r"/api/instances/\d+/run-now$")
    page.route(pattern, lambda route: route.fulfill(**responses.pop(0)))
    try:
        for status in (409, 404):
            expect(label).to_have_text("Run now")
            button.click()
            expect(page.locator("#toast")).to_have_text(
                f"Request failed (HTTP {status}). Reload the page and try again."
            )
    finally:
        page.unroute(pattern)


@pytest.mark.integration
def test_password_change_4xx_renders_error(
    logged_in_page: Page, houndarr_url: str, console_guard
) -> None:
    """Submitting the password form with the wrong current password should
    render the admin-security error in-place."""
    for p in _EXPECTED_422_CONSOLE_NOISE:
        console_guard.allow(p)
    page = logged_in_page
    page.goto(f"{houndarr_url}/settings")
    section = page.locator("#admin-security")
    expect(section).to_be_visible()

    pw_form = section.locator('form[hx-post="/settings/account/password"]')
    pw_form.locator('input[name="current_password"]').fill("WrongOldPass1!")
    pw_form.locator('input[name="new_password"]').fill("NewValidPass1!")
    pw_form.locator('input[name="new_password_confirm"]').fill("NewValidPass1!")

    with page.expect_response(
        lambda r: "/settings/account/password" in r.url and r.request.method == "POST"
    ) as resp_info:
        pw_form.evaluate("f => f.requestSubmit()")
    assert resp_info.value.status == 422, resp_info.value.status
    _wait_for_htmx_idle(page)

    expect(page.locator("#admin-security")).to_contain_text(
        "Current password is incorrect.",
        timeout=5_000,
    )
    # Focus is restored to the first password input so keyboard users do
    # not land on document.body after the submit button is replaced.
    expect(page.locator("#current-password")).to_be_focused(timeout=5_000)


@pytest.mark.integration
def test_password_button_stays_usable_when_the_request_is_lost(
    logged_in_page: Page, houndarr_url: str, console_guard
) -> None:
    """The submit lock skips forms htmx sends: no page load follows to unlock them."""
    for p in (r"Failed to load resource", r"htmx"):
        console_guard.allow(p)
    page = logged_in_page
    page.goto(f"{houndarr_url}/settings")
    _open_admin_dropdown(page)
    page.route("**/settings/account/password", lambda route: route.abort())

    form = page.locator("#admin-security form")
    form.locator('input[name="current_password"]').fill("WrongOldPass1!")
    form.locator('input[name="new_password"]').fill("NewValidPass1!")
    form.locator('input[name="new_password_confirm"]').fill("NewValidPass1!")
    button = form.get_by_role("button", name="Update Password")
    with page.expect_event("requestfailed", lambda r: r.url.endswith("/settings/account/password")):
        button.click()
    _wait_for_htmx_idle(page)

    expect(button).to_be_enabled()


@pytest.mark.integration
def test_password_form_works_without_htmx(
    logged_in_page: Page, houndarr_url: str, console_guard
) -> None:
    """When htmx does not load, the browser submits the form itself (#1055).

    The passwords have to stay out of the address, the route has to get
    them, and the answer has to be visible.  New passwords that differ
    change nothing and use up no sign-in.
    """
    from tests.e2e_browser.conftest import ADMIN_PASS

    page = logged_in_page
    _open_admin_without_htmx(page, houndarr_url, console_guard)

    form = page.locator("#admin-security form")
    form.locator('input[name="current_password"]').fill(ADMIN_PASS)
    form.locator('input[name="new_password"]').fill("NewValidPass1!")
    form.locator('input[name="new_password_confirm"]').fill("OtherValidPass1!")
    posts: list[str] = []
    page.on("request", lambda r: posts.append(r.url) if r.method == "POST" else None)
    with page.expect_navigation() as navigation:
        # Chromium merges two clicks without a delay into one post.
        form.get_by_role("button", name="Update Password").dblclick(delay=60)

    # A second post would check the old password against the new one, and its
    # answer is the one the browser shows.
    assert posts == [f"{houndarr_url}/settings/account/password"]
    assert navigation.value.status == 422
    message = page.locator("#admin-security").get_by_text("New passwords do not match.")
    expect(message).to_be_in_viewport()
    expect(page.locator("#admin-toggle")).to_have_attribute("aria-expanded", "true")

    # Only that page opens the panel by itself, and htmx may restore it later.
    assert page.locator("[data-start-open]").count() == 0

    # htmx reloads the page this way after a successful change, if it loads
    # by then.  At the form's own address that ends on an error page.
    expect(page).to_have_url(f"{houndarr_url}/settings")
    with page.expect_navigation() as reloaded:
        page.evaluate("location.reload()")
    assert reloaded.value.status == 200
    expect(page.locator("#admin-toggle")).to_have_attribute("aria-expanded", "false")


@pytest.mark.integration
def test_password_form_is_sent_once_while_htmx_still_loads(
    logged_in_page: Page, houndarr_url: str, console_guard
) -> None:
    """The browser sends the form itself until htmx is there."""
    for p in (r"Failed to load resource", r"htmx"):
        console_guard.allow(p)
    page = logged_in_page
    loading: list[Route] = []
    page.route("**/static/js/htmx.min.js*", loading.append)
    page.goto(f"{houndarr_url}/settings", wait_until="commit")
    _open_admin_dropdown(page)
    posts: list[str] = []
    page.on("request", lambda r: posts.append(r.url) if r.method == "POST" else None)

    form = page.locator("#admin-security form")
    form.locator('input[name="current_password"]').fill("WrongOldPass1!")
    form.locator('input[name="new_password"]').fill("NewValidPass1!")
    form.locator('input[name="new_password_confirm"]').fill("OtherValidPass1!")
    form.get_by_role("button", name="Update Password").dblclick(delay=60)
    expect(page.get_by_text("Current password is incorrect.")).to_be_visible()

    assert posts == [f"{houndarr_url}/settings/account/password"]
    for route in loading:
        route.abort()


@pytest.mark.integration
def test_the_submit_button_works_after_the_back_button(page: Page, houndarr_url: str) -> None:
    """Browsers can bring a page back the way its submit left it."""
    page.goto(f"{houndarr_url}/login")
    page.get_by_role("textbox", name="Username").fill("nobody")
    page.get_by_role("textbox", name="Password").fill("WrongPass1!")
    page.route("**/login", lambda route: route.abort())

    # In one step, because Playwright can't look at a page that is being left.
    disabled = page.evaluate(
        """() => {
            const button = document.querySelector('form button[type="submit"]');
            const shown = (persisted) => {
                dispatchEvent(new PageTransitionEvent('pageshow', {persisted}));
                return button.disabled;
            };
            button.click();
            return [button.disabled, shown(false), shown(true)];
        }"""
    )

    assert disabled == [True, True, False]


@pytest.mark.integration
def test_links_work_after_the_back_button_brings_the_page_back(logged_in_page: Page) -> None:
    """Browsers can keep a page that is left and show it again as it was (#1068)."""
    page = logged_in_page
    page.evaluate(
        """() => {
            dispatchEvent(new PageTransitionEvent('pagehide', {persisted: true}));
            dispatchEvent(new PageTransitionEvent('pageshow', {persisted: true}));
        }"""
    )

    _nav_to(page, "Settings", "settings")


@pytest.mark.integration
def test_a_page_being_left_sends_no_request(logged_in_page: Page) -> None:
    """WebKit reports a request cut off by leaving the page as an error."""
    page = logged_in_page
    sent: list[str] = []
    page.on("request", lambda r: sent.append(r.url))

    page.evaluate(
        """() => {
            dispatchEvent(new PageTransitionEvent('pagehide', {persisted: true}));
            htmx.trigger(document.querySelector('.pill-nav a[href$="/settings"]'), 'click');
        }"""
    )
    page.wait_for_timeout(200)

    assert not [url for url in sent if url.endswith("/settings")]


@pytest.mark.integration
@pytest.mark.parametrize(("width", "height"), [(375, 667), (375, 740)])
def test_refused_password_message_scrolls_into_view(
    logged_in_page: Page, houndarr_url: str, console_guard, width: int, height: int
) -> None:
    """A phone stacks the fields, so the message lands below the window (#1069)."""
    page = logged_in_page
    page.set_viewport_size({"width": width, "height": height})
    page.goto(f"{houndarr_url}/settings")

    message = _refuse_a_password_change(page, console_guard)

    expect(message).to_be_in_viewport(ratio=1)
    expect(page.locator("#current-password")).to_be_focused()


@pytest.mark.integration
@pytest.mark.parametrize(("width", "height"), [(375, 667), (683, 310)])
def test_refused_password_message_stays_in_view_the_second_time(
    logged_in_page: Page, houndarr_url: str, console_guard, width: int, height: int
) -> None:
    """Some browsers scroll to a focused field only after the script has run (#1069)."""
    page = logged_in_page
    page.set_viewport_size({"width": width, "height": height})
    page.goto(f"{houndarr_url}/settings")
    _refuse_a_password_change(page, console_guard)

    # With the first field above the window, a scroll back to it would hide the message.
    button = page.locator("#admin-security").get_by_role("button", name="Update Password")
    button.evaluate("e => scrollBy(0, e.getBoundingClientRect().top - innerHeight / 3)")
    message = _refuse_a_password_change(page, console_guard)

    page.wait_for_timeout(200)
    expect(message).to_be_in_viewport(ratio=1)


@pytest.mark.integration
@pytest.mark.parametrize(("width", "height"), [(375, 667), (1280, 720)])
def test_refused_password_message_stops_below_the_header(
    logged_in_page: Page, houndarr_url: str, console_guard, width: int, height: int
) -> None:
    """The page can be scrolled past the form when the answer comes (#1069)."""
    page = logged_in_page
    page.set_viewport_size({"width": width, "height": height})
    page.goto(f"{houndarr_url}/settings")
    message = _refuse_a_password_change_from_the_end_of_the_page(page, console_guard)

    header = page.locator("header").bounding_box()
    assert header
    for part in (
        message,
        page.locator('label[for="current-password"]'),
        page.locator("#current-password"),
    ):
        expect(part).to_be_in_viewport(ratio=1)
        box = part.bounding_box()
        assert box
        assert box["y"] >= header["y"] + header["height"]


@pytest.mark.integration
@pytest.mark.browser_context_args(has_touch=True)
def test_refused_password_message_stops_below_the_header_on_a_touch_screen(
    logged_in_page: Page, houndarr_url: str, console_guard
) -> None:
    """Nothing scrolls to the field there, so the message needs its own margin (#1069)."""
    page = logged_in_page
    page.set_viewport_size({"width": 375, "height": 667})
    page.goto(f"{houndarr_url}/settings")
    message = _refuse_a_password_change_from_the_end_of_the_page(page, console_guard)

    header, box = page.locator("header").bounding_box(), message.bounding_box()
    assert header and box
    assert box["y"] >= header["y"] + header["height"]


@pytest.mark.integration
def test_refused_password_message_does_not_come_back_with_the_page(
    logged_in_page: Page, console_guard
) -> None:
    """Back would announce it again, inside a closed panel."""
    page = logged_in_page
    _nav_to(page, "Settings", "settings")
    expect(_refuse_a_password_change(page, console_guard)).to_be_visible()

    _nav_to(page, "Logs", "logs")
    page.go_back()

    expect(page.locator('#app-content [data-page-key="settings"]')).to_have_count(1)
    expect(page.locator("#admin-security .alert")).to_have_count(0)


@pytest.mark.integration
@pytest.mark.browser_context_args(has_touch=True)
def test_refused_password_message_takes_the_focus_on_a_touch_screen(
    logged_in_page: Page, houndarr_url: str, console_guard
) -> None:
    """Focus in a field makes iOS scroll back to it and keep the keyboard up (#1069)."""
    page = logged_in_page
    page.set_viewport_size({"width": 375, "height": 667})
    page.goto(f"{houndarr_url}/settings")

    message = _refuse_a_password_change(page, console_guard)

    expect(message).to_be_focused()
    expect(message).to_be_in_viewport(ratio=1)


@pytest.mark.integration
@pytest.mark.browser_context_args(has_touch=True)
def test_refused_password_change_scrolls_only_to_the_message_on_a_touch_screen(
    logged_in_page: Page, houndarr_url: str, console_guard
) -> None:
    """A scroll to the field as well left the message under Safari's toolbar on iOS 18 (#1069)."""
    page = logged_in_page
    page.set_viewport_size({"width": 375, "height": 667})
    page.goto(f"{houndarr_url}/settings")
    form = _fill_a_password_change(page, console_guard)

    button = form.get_by_role("button", name="Update Password")
    button.evaluate("e => scrollBy(0, e.getBoundingClientRect().top - innerHeight / 3)")
    before = page.evaluate("scrollY")
    with page.expect_response("**/settings/account/password"):
        button.click()
    _wait_for_htmx_idle(page)
    page.wait_for_timeout(200)

    expect(page.locator("#admin-security").get_by_role("alert")).to_be_in_viewport(ratio=1)
    # The browser may move down by the message's height to keep what is below it in place.
    assert page.evaluate("scrollY") >= before


@pytest.mark.integration
def test_refused_password_message_in_view_moves_nothing(
    logged_in_page: Page, houndarr_url: str, console_guard
) -> None:
    page = logged_in_page
    page.goto(f"{houndarr_url}/settings")
    _open_admin_dropdown(page)
    page.locator("#admin-security").evaluate("e => e.scrollIntoView({block: 'center'})")
    before = page.evaluate("scrollY")

    message = _refuse_a_password_change(page, console_guard)

    expect(message).to_be_in_viewport(ratio=1)
    assert page.evaluate("scrollY") == before


def _fill_a_password_change(page: Page, console_guard) -> Locator:
    """Fill in new passwords that differ, which uses up no sign-in, and return the form."""
    from tests.e2e_browser.conftest import ADMIN_PASS

    for p in _EXPECTED_422_CONSOLE_NOISE:
        console_guard.allow(p)
    _open_admin_dropdown(page)
    form = page.locator("#admin-security form")
    form.locator('input[name="current_password"]').fill(ADMIN_PASS)
    form.locator('input[name="new_password"]').fill("NewValidPass1!")
    form.locator('input[name="new_password_confirm"]').fill("OtherValidPass1!")
    return form


def _refuse_a_password_change(page: Page, console_guard) -> Locator:
    """Send a password change that is refused and return the message."""
    form = _fill_a_password_change(page, console_guard)
    with page.expect_response("**/settings/account/password"):
        form.get_by_role("button", name="Update Password").click()
    _wait_for_htmx_idle(page)
    return page.locator("#admin-security").get_by_role("alert")


def _refuse_a_password_change_from_the_end_of_the_page(page: Page, console_guard) -> Locator:
    """Send the refused change with Enter while the form is above the window."""
    _fill_a_password_change(page, console_guard)
    page.evaluate("scrollTo(0, document.documentElement.scrollHeight)")
    with page.expect_response("**/settings/account/password"):
        page.keyboard.press("Enter")
    _wait_for_htmx_idle(page)
    page.wait_for_timeout(200)
    return page.locator("#admin-security").get_by_role("alert")


@pytest.mark.integration
def test_factory_reset_without_htmx_keeps_the_password_out_of_the_address(
    logged_in_page: Page, houndarr_url: str, console_guard
) -> None:
    """The dialog has no address of its own, so the page refuses the post (#1055)."""
    from tests.e2e_browser.conftest import ADMIN_PASS

    page = logged_in_page
    _open_admin_without_htmx(page, houndarr_url, console_guard)

    page.locator('[data-confirm-reset="factory"]').click()
    form = page.locator("#confirm-form")
    form.locator('input[name="confirm_phrase"]').fill("RESET")
    form.locator('input[name="current_password"]').fill(ADMIN_PASS)
    with page.expect_navigation() as navigation:
        form.evaluate("f => f.requestSubmit()")

    assert page.url == f"{houndarr_url}/settings"
    assert navigation.value.status == 405


# ---------------------------------------------------------------------------
# Admin dropdown coverage (Security / Updates / Maintenance / Danger zone)
# ---------------------------------------------------------------------------


@pytest.mark.integration
def test_admin_dropdown_toggle_resets_on_reload(logged_in_page: Page, houndarr_url: str) -> None:
    """The Admin collapsible always starts collapsed. Opening it holds
    within the session, but a reload (or fresh navigation) returns it to
    closed state and clears any stale ``houndarr.adminOpen`` value from a
    prior install that did persist the choice.

    Locks in the behaviour introduced in commit fdeeb74: persistence was
    removed because restoring "open" on every navigation hid the
    Instances table the Settings page is supposed to lead with.
    """
    page = logged_in_page
    page.goto(f"{houndarr_url}/settings")
    panel = page.locator("#admin-grouped")
    toggle = page.locator("#admin-toggle")
    # Fresh load is always closed.
    expect(panel).to_have_attribute("data-open", "false")
    toggle.click()
    page.wait_for_timeout(400)
    expect(panel).to_have_attribute("data-open", "true")
    # Reload: panel should return to closed regardless of prior state.
    page.reload()
    expect(page.locator("#admin-grouped")).to_have_attribute("data-open", "false")
    # And the legacy persistence key must have been cleared by init.
    stored = page.evaluate("() => localStorage.getItem('houndarr.adminOpen')")
    assert stored is None


@pytest.mark.integration
def test_admin_security_confirm_password_match_indicator(
    logged_in_page: Page, houndarr_url: str
) -> None:
    """Typing a matching confirm-password paints the is-match indicator."""
    page = logged_in_page
    page.goto(f"{houndarr_url}/settings")
    page.locator("#new-password").fill("AnotherGood2!")
    page.locator("#confirm-password").fill("AnotherGood2!")
    expect(page.locator(".pw-match")).to_have_class(re.compile(r"is-match"))
    # A mismatch flips it to is-mismatch.
    page.locator("#confirm-password").fill("Different2!")
    expect(page.locator(".pw-match")).to_have_class(re.compile(r"is-mismatch"))


@pytest.mark.integration
def test_password_eye_toggle_works_after_422_swap(
    logged_in_page: Page, houndarr_url: str, console_guard
) -> None:
    """The eye toggle on every password input still flips type after a 422 swap.

    Regression for the case where ``hx-swap="outerHTML"`` replaced
    ``#admin-security`` and ``auth.js`` re-bound listeners against the
    detached pre-swap subtree, leaving the new visible buttons unwired.
    Submitting the form with the current admin password in every field
    triggers the same-password 422 branch; after that swap the toggle on
    each field must still flip ``input.type`` from ``password`` to ``text``.
    """
    from tests.e2e_browser.conftest import ADMIN_PASS

    for p in _EXPECTED_422_CONSOLE_NOISE:
        console_guard.allow(p)

    page = logged_in_page
    page.goto(f"{houndarr_url}/settings")
    # ``#admin-security`` lives inside the collapsible ``#admin-grouped``
    # panel that ships closed on every fresh page load.  ``fill`` /
    # ``requestSubmit`` / text-assertions go through JS and work on a
    # collapsed subtree, but the toggle ``click()`` below issues a real
    # pointer event the closed panel intercepts.  Open the panel up
    # front so the click can land on the post-swap button.
    _open_admin_dropdown(page)
    section = page.locator("#admin-security")
    expect(section).to_be_visible()

    pw_form = section.locator('form[hx-post="/settings/account/password"]')
    pw_form.locator('input[name="current_password"]').fill(ADMIN_PASS)
    pw_form.locator('input[name="new_password"]').fill(ADMIN_PASS)
    pw_form.locator('input[name="new_password_confirm"]').fill(ADMIN_PASS)

    with page.expect_response(
        lambda r: "/settings/account/password" in r.url and r.request.method == "POST"
    ) as resp_info:
        pw_form.evaluate("f => f.requestSubmit()")
    assert resp_info.value.status == 422, resp_info.value.status
    _wait_for_htmx_idle(page)

    expect(page.locator("#admin-security")).to_contain_text(
        "New password must be different from current password.",
        timeout=5_000,
    )

    # After the swap, every password input in the form must respond to
    # its eye-toggle button by flipping its ``type`` attribute.  All three
    # fields share the same wiring path, so a regression in one would
    # imply a regression in the others.
    for input_id in ("current-password", "new-password", "confirm-password"):
        field = page.locator("#admin-security").locator(f"#{input_id}")
        expect(field).to_have_attribute("type", "password")
        toggle = field.locator(
            "xpath=ancestor::div[contains(@class, 'input-wrap')]//button[@data-pw-toggle]"
        )
        toggle.click()
        expect(field).to_have_attribute("type", "text", timeout=2_000)
        toggle.click()
        expect(field).to_have_attribute("type", "password", timeout=2_000)


@pytest.mark.integration
def test_caps_lock_badge_surfaces_on_focus_when_already_on(
    logged_in_page: Page, houndarr_url: str
) -> None:
    """Caps-lock badge appears on focus when CapsLock was already engaged.

    FocusEvent has no ``getModifierState``, so the badge handler cannot
    read live OS state at focus time.  ``auth.js`` keeps a module-scope
    cache fed by document-level keydown/keyup/mousedown listeners and
    re-applies that cache on focus.  This test seeds the cache with a
    synthetic keydown that reports CapsLock=true, focuses a password
    input, and asserts the badge picks it up without any in-field key
    press.
    """
    page = logged_in_page
    page.goto(f"{houndarr_url}/settings")
    section = page.locator("#admin-security")
    expect(section).to_be_visible()

    field = section.locator("#new-password")
    badge_locator = (
        "xpath=ancestor::div[contains(@class, 'field')]//span[contains(@class, 'caps-badge')]"
    )
    badge = field.locator(badge_locator)

    # Sanity: badge is NOT on before any caps event.
    expect(badge).not_to_have_class(re.compile(r"is-on"))

    # Seed the global tracker by dispatching a synthetic keydown whose
    # getModifierState reports CapsLock active.  KeyboardEvent's own
    # getModifierState is read-only, so override it on the dispatched
    # instance via Object.defineProperty.  The capture-phase document
    # listener inside auth.js consumes the event before any per-input
    # listener can interfere.
    page.evaluate(
        """() => {
            const ev = new KeyboardEvent('keydown', { bubbles: true });
            Object.defineProperty(ev, 'getModifierState', {
                value: (key) => key === 'CapsLock',
            });
            document.dispatchEvent(ev);
        }"""
    )

    field.focus()

    expect(badge).to_have_class(re.compile(r"is-on"), timeout=2_000)


@pytest.mark.integration
def test_admin_whats_new_button_opens_modal(logged_in_page: Page, houndarr_url: str) -> None:
    """The 'What's new' button force-opens the What's new modal."""
    page = logged_in_page
    page.goto(f"{houndarr_url}/settings")
    _open_admin_dropdown(page)
    page.get_by_role("button", name=re.compile(r"what'?s\s*new", re.I)).click()
    expect(page.locator("dialog#changelog-modal[open]")).to_be_visible(timeout=4_000)


@pytest.mark.integration
def test_admin_clear_logs_flash(logged_in_page: Page, houndarr_url: str) -> None:
    """Clear logs surfaces a success flash; the dialog closes automatically."""
    page = logged_in_page
    page.goto(f"{houndarr_url}/settings")
    _open_admin_dropdown(page)
    page.locator('button[data-confirm-reset="logs"]').click()
    expect(page.locator("#confirm-dialog")).to_be_visible()
    page.locator("#confirm-go").click()
    # Dialog closes and a toast lands in the flash slot.
    expect(page.locator("#confirm-dialog")).to_be_hidden(timeout=4_000)
    flash = page.locator("#admin-flash")
    expect(flash).to_contain_text(re.compile(r"Cleared|already empty", re.I), timeout=4_000)


@pytest.mark.integration
def test_admin_reset_instances_empty_state_flash(logged_in_page: Page, houndarr_url: str) -> None:
    """With no instances configured the reset button renders the 'nothing to reset' flash."""
    page = logged_in_page
    page.goto(f"{houndarr_url}/settings")
    _open_admin_dropdown(page)
    page.locator('button[data-confirm-reset="instances"]').click()
    expect(page.locator("#confirm-title")).to_contain_text("Reset all instance settings")
    page.locator("#confirm-go").click()
    expect(page.locator("#admin-flash")).to_contain_text(
        re.compile(r"No instances configured|Policy settings reset", re.I),
        timeout=4_000,
    )


@pytest.mark.integration
def test_admin_factory_reset_phrase_gates_submit(logged_in_page: Page, houndarr_url: str) -> None:
    """Confirm button stays disabled until the typed phrase matches RESET."""
    page = logged_in_page
    page.goto(f"{houndarr_url}/settings")
    _open_admin_dropdown(page)
    # Regression guard for the helper's contract. `setOpen` leaves the
    # inline height at `auto` only once the panel has finished opening,
    # so anything else here means the Factory reset button below is still
    # travelling and the click that follows can miss it.
    assert page.locator("#admin-body").evaluate("el => el.style.height") == "auto"
    page.locator('button[data-confirm-reset="factory"]').click()
    confirm_go = page.locator("#confirm-go")
    expect(confirm_go).to_be_disabled()
    page.locator("#confirm-phrase-input").fill("nope")
    expect(confirm_go).to_be_disabled()
    page.locator("#confirm-phrase-input").fill("RESET")
    expect(confirm_go).to_be_enabled()
    # Dismiss without submitting. Target the Cancel button explicitly;
    # the backdrop also carries data-dismiss-confirm but its bounding-box
    # centre is occluded by the panel in grid-centred layouts, so
    # .first.click() lands on the panel and gets intercepted.
    page.locator("button[data-dismiss-confirm]").click()
    expect(page.locator("#confirm-dialog")).to_be_hidden()


@pytest.mark.integration
def test_admin_factory_reset_wrong_password_flash(
    logged_in_page: Page, houndarr_url: str, console_guard
) -> None:
    """Factory reset with wrong password renders a 422 error flash."""
    for p in _EXPECTED_422_CONSOLE_NOISE:
        console_guard.allow(p)
    page = logged_in_page
    page.goto(f"{houndarr_url}/settings")
    _open_admin_dropdown(page)
    page.locator('button[data-confirm-reset="factory"]').click()
    page.locator("#confirm-phrase-input").fill("RESET")
    page.locator("#confirm-password-input").fill("WrongPassword123!")
    with page.expect_response(
        lambda r: "/settings/admin/factory-reset" in r.url and r.request.method == "POST"
    ) as resp_info:
        page.locator("#confirm-go").click()
    assert resp_info.value.status == 422, resp_info.value.status
    expect(page.locator("#admin-flash")).to_contain_text(
        re.compile(r"password is incorrect", re.I),
        timeout=4_000,
    )


@pytest.mark.integration
def test_admin_factory_reset_keeps_focus_in_the_password_field(
    logged_in_page: Page, houndarr_url: str
) -> None:
    """The dialog's delayed first focus never takes focus back from the password field."""
    page = logged_in_page
    page.goto(f"{houndarr_url}/settings")
    _open_admin_dropdown(page)
    page.locator('button[data-confirm-reset="factory"]').click()
    expect(page.locator("#confirm-phrase-input")).to_be_focused()
    page.locator("button[data-dismiss-confirm]").click()
    # One page task opens the dialog and moves focus, so the dialog's 40 ms
    # focus timer always fires with the password field already focused.
    focused = page.evaluate(
        """() => new Promise((resolve) => {
          document.querySelector('button[data-confirm-reset="factory"]').click();
          document.getElementById('confirm-password-input').focus();
          setTimeout(() => resolve(document.activeElement.id), 100);
        })"""
    )
    assert focused == "confirm-password-input"


@pytest.mark.integration
def test_admin_factory_reset_opens_with_whole_buttons_on_a_small_phone(
    logged_in_page: Page, houndarr_url: str
) -> None:
    """An iPhone SE leaves 549 px beside Safari's address bar, and the prompt was 35 px longer."""
    page = logged_in_page
    page.set_viewport_size({"width": 375, "height": 549})
    page.goto(f"{houndarr_url}/settings")
    _open_admin_dropdown(page)
    page.locator('button[data-confirm-reset="factory"]').click()

    dialog = page.locator("#confirm-dialog")
    expect(dialog.locator("#confirm-phrase-input")).to_be_focused()
    for button in (dialog.get_by_role("button", name="Cancel"), dialog.locator("#confirm-go")):
        expect(button).to_be_in_viewport(ratio=1)


@pytest.mark.integration
@pytest.mark.parametrize(("width", "height"), [(844, 390), (667, 375), (320, 568)])
def test_admin_factory_reset_scrolls_in_a_low_window(
    logged_in_page: Page, houndarr_url: str, width: int, height: int
) -> None:
    """Every part can be reached, and a dialog opened again starts at its top (#1066)."""
    page = logged_in_page
    page.set_viewport_size({"width": width, "height": height})
    page.goto(f"{houndarr_url}/settings")
    _open_admin_dropdown(page)
    open_button = page.locator('button[data-confirm-reset="factory"]')
    open_button.click()
    dialog = page.locator("#confirm-dialog")
    title = dialog.locator("#confirm-title")
    phrase = dialog.locator("#confirm-phrase-input")
    expect(title).to_be_in_viewport(ratio=1)
    expect(phrase).to_be_focused()
    bar = dialog.locator("> .hx-scrollbar--modal")
    expect(bar).to_be_visible()

    phrase.fill("RESET")
    cancel = dialog.get_by_role("button", name="Cancel")
    for part in (dialog.locator("#confirm-password-input"), cancel, dialog.locator("#confirm-go")):
        part.scroll_into_view_if_needed()
        # WebKit scrolls in whole pixels, so a fraction of one can stay cut off.
        expect(part).to_be_in_viewport(ratio=0.95)
        expect(part).to_be_enabled()

    cancel.click()
    expect(bar).to_have_count(0)
    open_button.click()
    expect(phrase).to_be_focused()
    expect(title).to_be_in_viewport(ratio=1)


@pytest.mark.integration
def test_confirm_dialog_wraps_a_long_name(logged_in_page: Page, houndarr_url: str) -> None:
    """The Delete prompt quotes the instance name, which can be one long word."""
    page = logged_in_page
    page.goto(f"{houndarr_url}/settings")
    _open_admin_dropdown(page)
    page.locator('button[data-confirm-reset="logs"]').click()
    expect(page.locator("#confirm-go")).to_be_focused()

    page.locator("#confirm-body").evaluate("e => { e.textContent = 'n'.repeat(120); }")

    cut_off = page.locator(".confirm-dialog__panel").evaluate("e => e.scrollWidth - e.clientWidth")
    assert cut_off == 0


@pytest.mark.integration
def test_confirm_dialog_left_open_leaves_no_listener_behind(
    logged_in_page: Page, houndarr_url: str
) -> None:
    """Back removes the page with the dialog open, so nothing closes it first."""
    page = logged_in_page
    page.add_init_script(
        """(() => {
            const { addEventListener: add, removeEventListener: remove } = window;
            window.__resizeListeners = new Map();
            window.addEventListener = function (type, listener, options) {
                if (type === 'resize') window.__resizeListeners.set(listener, options?.signal);
                return add.call(this, type, listener, options);
            };
            window.removeEventListener = function (type, listener, options) {
                if (type === 'resize') window.__resizeListeners.delete(listener);
                return remove.call(this, type, listener, options);
            };
        })()"""
    )
    page.goto(f"{houndarr_url}/")
    live = "() => [...__resizeListeners.values()].filter((signal) => !signal?.aborted).length"
    before = page.evaluate(live)

    for _ in range(2):
        _nav_to(page, "Settings", "settings")
        _open_admin_dropdown(page)
        page.locator('button[data-confirm-reset="logs"]').click()
        expect(page.locator("#confirm-go")).to_be_focused()
        assert page.evaluate(live) == before + 1
        page.go_back()
        expect(page.locator('#app-content [data-page-key="dashboard"]')).to_have_count(1)
        # The restore loads the scripts again, a moment after the page shows.
        page.wait_for_function(f"before => ({live})() === before", arg=before)

    # Two restores in a row can run the script twice on the same page.
    _nav_to(page, "Settings", "settings")
    page.add_script_tag(url=f"{houndarr_url}/static/js/hx-scrollbar.js")
    _open_admin_dropdown(page)
    page.locator('button[data-confirm-reset="logs"]').click()
    assert page.evaluate(live) == before + 1


# ---------------------------------------------------------------------------
# Additional browser coverage added in the post-audit hardening pass.
# These guard behaviours that TestClient cannot observe: the browser-only
# HX-Refresh reload, the Caps-Lock modifier wiring, live instance CRUD
# without layout shift, and the preferences-switch rollback on 5xx.
# ---------------------------------------------------------------------------


_EXPECTED_500_CONSOLE_NOISE = [
    r"Failed to load resource: the server responded with a status of 500",
    r"Response Status Error Code 500",
]


@pytest.mark.integration
def test_password_change_hx_refresh_recovers_csrf(logged_in_page: Page, houndarr_url: str) -> None:
    """After a successful password change the server sets HX-Refresh so the
    tab reloads and re-stamps hx-headers with the rotated CSRF cookie.
    Without that reload, the next mutating HTMX request would 403 because
    app.js captured the old token at initial page load. This test proves
    recovery by issuing another HTMX mutation (clear-logs) after the
    change and asserting its success flash lands.

    The password is changed to a temp value and restored inside a try /
    finally so a failure mid-test doesn't lock subsequent tests out of
    the shared container.
    """
    page = logged_in_page
    original_password = "CITestPass1!"
    temp_password = "TempCI999!"

    def _submit_password_change(current: str, new: str) -> tuple[int, dict[str, str]]:
        page.goto(f"{houndarr_url}/settings")
        _open_admin_dropdown(page)
        section = page.locator("#admin-security")
        expect(section).to_be_visible()
        section.locator('input[name="current_password"]').fill(current)
        section.locator('input[name="new_password"]').fill(new)
        section.locator('input[name="new_password_confirm"]').fill(new)
        form = section.locator('form[hx-post="/settings/account/password"]')
        with page.expect_response(
            lambda r: "/settings/account/password" in r.url and r.request.method == "POST"
        ) as resp_info:
            form.evaluate("f => f.requestSubmit()")
        resp = resp_info.value
        return resp.status, dict(resp.headers)

    try:
        status, headers = _submit_password_change(original_password, temp_password)
        assert status == 200, f"password change returned {status}"
        assert headers.get("hx-refresh") == "true", (
            "server must set HX-Refresh: true so the tab reloads and the "
            "hx-headers attribute picks up the rotated CSRF cookie"
        )
        # The browser's HTMX runtime reads HX-Refresh and calls location.reload();
        # wait for the network to settle before asserting the recovery.
        page.wait_for_load_state("networkidle", timeout=10_000)

        # Prove the recovery: issue another HTMX mutation from the same tab.
        # Clear-logs is a low-risk POST that surfaces a flash on success.
        # If HX-Refresh didn't trigger (or app.js didn't re-stamp), this
        # request would hit the old CSRF token against the new session and
        # return 403 with no flash.
        page.goto(f"{houndarr_url}/settings")
        _open_admin_dropdown(page)
        page.locator('button[data-confirm-reset="logs"]').click()
        expect(page.locator("#confirm-dialog")).to_be_visible()
        with page.expect_response(
            lambda r: "/settings/admin/clear-logs" in r.url and r.request.method == "POST"
        ) as clear_resp:
            page.locator("#confirm-go").click()
        assert clear_resp.value.status == 200, (
            f"post-rotation clear-logs returned {clear_resp.value.status}; "
            "HX-Refresh recovery failed; hx-headers is still carrying the "
            "pre-rotation CSRF token"
        )
        expect(page.locator("#admin-flash")).to_contain_text(
            re.compile(r"Cleared|already empty", re.I),
            timeout=4_000,
        )
    finally:
        # Restore the original password so downstream tests using the
        # shared logged_in_page fixture keep working. Best-effort: if the
        # current password is already the original (test failed before
        # the first change), the 422 path is harmless.
        with suppress(Exception):
            _submit_password_change(temp_password, original_password)


@pytest.mark.integration
def test_caps_lock_badge_toggles_with_modifier_state(
    logged_in_page: Page, houndarr_url: str
) -> None:
    """The Caps-Lock badge on password inputs toggles via
    ``event.getModifierState('CapsLock')`` in auth.js. Physical CapsLock
    state is a moving target across chromium / firefox / webkit headless
    runs, so this dispatches a synthetic keydown event with the modifier
    forced true (and again false) and asserts the class flip on the
    scoped .caps-badge. That exercises the exact wiring in auth.js
    without depending on OS-level modifier state behaviour.
    """
    page = logged_in_page
    page.goto(f"{houndarr_url}/settings")
    _open_admin_dropdown(page)
    section = page.locator("#admin-security")
    expect(section).to_be_visible()

    # The badge should start hidden (no modifier active).
    current_field = section.locator("#current-password")
    current_field.click()
    caps_badge = section.locator("#current-password").locator(
        "xpath=ancestor::*[contains(@class,'field')][1]//*[contains(@class,'caps-badge')]"
    )

    # Simulate CapsLock-on keydown.
    page.evaluate(
        """() => {
          const input = document.getElementById('current-password');
          input.focus();
          const evt = new KeyboardEvent('keydown', { key: 'A', bubbles: true });
          Object.defineProperty(evt, 'getModifierState', {
            value: (k) => k === 'CapsLock',
          });
          input.dispatchEvent(evt);
        }"""
    )
    expect(caps_badge).to_have_class(re.compile(r"\bis-on\b"), timeout=2_000)

    # Simulate CapsLock-off keyup.
    page.evaluate(
        """() => {
          const input = document.getElementById('current-password');
          const evt = new KeyboardEvent('keyup', { key: 'A', bubbles: true });
          Object.defineProperty(evt, 'getModifierState', {
            value: () => false,
          });
          input.dispatchEvent(evt);
        }"""
    )
    expect(caps_badge).not_to_have_class(re.compile(r"\bis-on\b"), timeout=2_000)


@pytest.mark.integration
def test_instance_toggle_and_delete_keeps_layout_stable(
    logged_in_page: Page, houndarr_url: str, mock_sonarr_url: str
) -> None:
    """Add an instance, toggle enabled twice, verify the status cell and
    toggle-button widths do not shift under the Active <-> Disabled
    label swap, then delete the row. Locks in the row-stability fix at
    partials/instance_row.html:25-45 (min-w-[4.5rem] on the status pill
    and min-w-[4.25rem] on the toggle button) so a future padding edit
    cannot silently regress the flicker the user previously flagged.
    """
    page = logged_in_page
    instance_name = f"E2E Toggle {uuid.uuid4().hex[:8]}"
    page.goto(f"{houndarr_url}/settings")

    page.get_by_role("button", name=re.compile(r"add\s*instance", re.I)).first.click()
    add_form = page.locator('form[data-form-mode="add"]')
    _expect_dialog_ready(page, add_form)
    add_form.locator('input[name="name"]').fill(instance_name)
    add_form.locator('select[name="type"]').select_option("sonarr")
    add_form.locator('input[name="url"]').fill(mock_sonarr_url)
    add_form.locator('input[name="api_key"]').fill("e2e-toggle-key")
    _test_connection_and_wait_for_success(
        page, add_form, add_form.locator("button[data-test-connection-btn]")
    )
    _submit_form(add_form)
    expect(page.locator("#instance-tbody")).to_contain_text(instance_name, timeout=10_000)

    row = page.locator("#instance-tbody tr").filter(has_text=instance_name)
    status_cell = row.locator('[data-col="status"]')
    toggle_btn = row.locator('button[hx-post*="/toggle-enabled"]')

    # Capture initial geometry.
    initial_status_box = status_cell.bounding_box()
    initial_toggle_box = toggle_btn.bounding_box()
    assert initial_status_box is not None
    assert initial_toggle_box is not None

    # Toggle Active -> Disabled. Wait for the row to swap and the text to change.
    toggle_btn.click()
    expect(toggle_btn).to_have_text(re.compile(r"Enable", re.I), timeout=5_000)
    _wait_for_htmx_idle(page)

    after_status_box = status_cell.bounding_box()
    after_toggle_box = toggle_btn.bounding_box()
    assert after_status_box is not None
    assert after_toggle_box is not None
    # Allow 2 px of subpixel variance; anything more signals a reflow.
    assert abs(after_status_box["width"] - initial_status_box["width"]) <= 2, (
        f"status cell width shifted on toggle: "
        f"{initial_status_box['width']} -> {after_status_box['width']}"
    )
    assert abs(after_toggle_box["width"] - initial_toggle_box["width"]) <= 2, (
        f"toggle button width shifted on toggle: "
        f"{initial_toggle_box['width']} -> {after_toggle_box['width']}"
    )

    # Toggle back so the row is Active again, then delete.
    toggle_btn.click()
    expect(toggle_btn).to_have_text(re.compile(r"Disable", re.I), timeout=5_000)
    # The label flips mid-swap, so match the first toggle above and wait for
    # the swap to settle. Otherwise the delete click below can land on the
    # row HTMX is still replacing.
    _wait_for_htmx_idle(page)

    delete_btn = row.locator("button[hx-delete]")
    # settings.js intercepts htmx:confirm and routes delete through the
    # shared danger-tone dialog instead of window.confirm(); confirm via
    # the dialog's primary button.
    delete_btn.click()
    expect(page.locator("#confirm-dialog")).to_be_visible()
    page.locator("#confirm-go").click()
    expect(row).to_have_count(0, timeout=5_000)


@pytest.mark.integration
def test_changelog_preferences_switch_rolls_back_on_error(
    logged_in_page: Page, houndarr_url: str, console_guard
) -> None:
    """W4 regression guard: the changelog-popup switch flips visually the
    instant the user clicks the checkbox, well before the form POST
    reaches the server. When /settings/changelog/preferences returns a
    5xx, settings_content.html's htmx:responseError handler must flip
    the checkbox back so the rendered state matches what actually
    persisted server-side. Intercept the endpoint with page.route to
    force a 500 and assert the rollback.
    """
    for p in _EXPECTED_500_CONSOLE_NOISE:
        console_guard.allow(p)
    page = logged_in_page
    page.goto(f"{houndarr_url}/settings")

    # Make sure the Admin dropdown is open so #admin-updates is in layout.
    # `to_be_visible` alone is too weak a settle here: a child clipped by
    # the still-collapsing overflow-hidden panel still reports a box.
    _open_admin_dropdown(page)
    expect(page.locator("#admin-updates")).to_be_visible()

    # Commit 45e0fdd added a second input[name="enabled"] inside
    # #admin-updates for the release-auto-check toggle, so the old
    # #admin-updates input[type="checkbox"][name="enabled"] selector now
    # resolves to 2 elements and fails Playwright's strict mode. Scope
    # to the changelog form specifically.
    checkbox = page.locator('form[hx-post="/settings/changelog/preferences"] input[name="enabled"]')
    initial_checked = checkbox.is_checked()

    # The iOS-style switch layers a .switch__thumb span on top of the
    # native <input>, so Playwright's element-centre click lands on the
    # span and gets intercepted. Click the wrapping <label> so the
    # browser forwards the click to the input natively.
    toggle_label = page.locator('form[hx-post="/settings/changelog/preferences"] label').first

    # Force every /preferences call during this test to fail with 500.
    pattern = re.compile(r"/settings/changelog/preferences$")
    page.route(pattern, lambda route: route.fulfill(status=500, body=""))

    try:
        with page.expect_response(
            lambda r: "/settings/changelog/preferences" in r.url and r.request.method == "POST"
        ) as resp_info:
            toggle_label.click()
        assert resp_info.value.status == 500

        # The click flips the switch optimistically and the
        # htmx:responseError handler flips it back.  expect() retries the
        # read until the handler lands, so the rollback does not have to
        # finish inside a fixed wait.
        expect(checkbox).to_be_checked(checked=initial_checked)
    finally:
        page.unroute(pattern)


@pytest.mark.integration
def test_api_key_reveal_copy_fallback_targets_open_dialog(
    logged_in_page: Page, houndarr_url: str
) -> None:
    """The Copy key button writes the plaintext key in non-secure contexts.

    The reveal modal opens via ``<dialog>.showModal()``; content outside
    an open modal dialog is inert per the HTML spec, so a fallback
    textarea appended to ``document.body`` never receives focus or
    selection and ``execCommand('copy')`` silently succeeds over nothing
    while the toast misleadingly reports success.  The fallback host
    must therefore be the open dialog itself.  Instrument
    ``execCommand`` and assert the textarea sits inside the dialog and
    the selection covers the full key at call time.
    """
    page = logged_in_page
    page.goto(f"{houndarr_url}/settings")
    _open_api_key_reveal(page)

    # Force the non-secure-context fallback path by removing the
    # clipboard API, and instrument execCommand to capture the textarea
    # state at the moment the copy call fires.
    page.evaluate(
        """() => {
            Object.defineProperty(navigator, 'clipboard', {
                value: undefined,
                configurable: true,
            });
            window.__execCopyState = null;
            const orig = document.execCommand.bind(document);
            document.execCommand = function(cmd) {
                const ta =
                    document.querySelector('dialog[open] textarea')
                    || document.querySelector('body > textarea');
                window.__execCopyState = {
                    cmd,
                    selectionEnd: ta ? ta.selectionEnd : null,
                    valueLength: ta ? ta.value.length : null,
                    parentTag: ta ? ta.parentElement.tagName : null,
                };
                return orig(cmd);
            };
        }"""
    )

    page.get_by_role("button", name="Copy key").click()
    page.wait_for_function("() => window.__execCopyState !== null")
    state = page.evaluate("() => window.__execCopyState")

    assert state["cmd"] == "copy"
    assert state["valueLength"] is not None and state["valueLength"] > 0, (
        f"fallback textarea never received the key text: {state!r}"
    )
    assert state["selectionEnd"] == state["valueLength"], (
        f"selection covered {state['selectionEnd']} of "
        f"{state['valueLength']} chars; the fallback textarea was likely "
        "inert because it landed outside the open modal dialog"
    )
    assert state["parentTag"] == "DIALOG", (
        f"fallback textarea parent was {state['parentTag']!r}, expected DIALOG"
    )


def _open_api_key_reveal(page: Page) -> str:
    """Generate (or regenerate) the API key on Settings and return the key shown."""
    _open_admin_dropdown(page)
    submit = page.locator('form[action$="/settings/api-key/generate"] button[type="submit"]')
    regenerate = submit.inner_text().strip() == "Regenerate key"
    submit.click()
    if regenerate:
        page.locator("#confirm-go").click()
    expect(page.locator("dialog#api-key-reveal-modal[open]")).to_be_visible(timeout=4_000)
    return page.locator("#houndarr-api-key-token").inner_text().strip()


def _history_cache(page: Page) -> str:
    return page.evaluate("() => localStorage.getItem('htmx-history-cache') || ''")


def _add_instance_and_open_edit(page: Page, url: str, name: str) -> Locator:
    """Add a Sonarr instance at ``url`` from Settings and open its Edit dialog."""
    add_form = _open_filled_add_form(page, url, name)
    _test_connection_and_wait_for_success(
        page, add_form, add_form.locator("button[data-test-connection-btn]")
    )
    _submit_form(add_form)
    row = page.locator("#instance-tbody tr").filter(has_text=name)
    expect(row).to_have_count(1, timeout=10_000)
    row.locator('button[hx-get*="/settings/instances/"]').click()
    edit_form = page.locator('form[data-form-mode="edit"]')
    _expect_dialog_ready(page, edit_form)
    return edit_form


@pytest.mark.integration
def test_back_with_the_api_key_shown_keeps_it_out_of_history(logged_in_page: Page) -> None:
    """Back with the one-time key on screen must not save it to htmx's
    localStorage history cache, and Forward must not bring it back."""
    page = logged_in_page
    _nav_to(page, "Settings", "settings")
    key = _open_api_key_reveal(page)

    page.go_back()
    expect(page.locator('#app-content [data-page-key="dashboard"]')).to_have_count(1)
    assert key not in _history_cache(page)

    page.go_forward()
    expect(page.locator('#app-content [data-page-key="settings"]')).to_have_count(1)
    expect(page.locator(".pill-nav")).to_be_visible()
    expect(page.locator("#api-key-reveal-modal")).to_have_count(0)
    assert key not in page.content()
    assert key not in _history_cache(page)


@pytest.mark.integration
def test_forward_after_back_with_the_api_key_shown_shows_the_new_key(logged_in_page: Page) -> None:
    """With an older Settings snapshot cached, Back with the key on screen
    then Forward shows the section for the key just made, not the old one."""
    page = logged_in_page
    _nav_to(page, "Settings", "settings")
    _nav_to(page, "Dashboard", "dashboard")
    _nav_to(page, "Settings", "settings")
    _open_api_key_reveal(page)
    created = page.locator("#admin-api-key time").first.get_attribute("datetime")

    page.go_back()
    expect(page.locator('#app-content [data-page-key="dashboard"]')).to_have_count(1)
    page.go_forward()
    expect(page.locator('#app-content [data-page-key="settings"]')).to_have_count(1)
    expect(page.locator("#admin-api-key time").first).to_have_attribute("datetime", created)


@pytest.mark.integration
def test_secrets_in_an_old_snapshot_are_not_saved_again(logged_in_page: Page) -> None:
    """A Settings snapshot an older Houndarr saved can hold the key dialog or
    an Edit form; leaving Settings must not save them again."""
    page = logged_in_page
    key = f"hndarr_{uuid.uuid4().hex}"
    password = f"pw{uuid.uuid4().hex}"
    _nav_to(page, "Settings", "settings")
    _nav_to(page, "Dashboard", "dashboard")
    page.evaluate(
        """([key, password]) => {
          const cache = JSON.parse(localStorage.getItem('htmx-history-cache'));
          const entry = cache.find((e) => e.url.endsWith('/settings'));
          entry.content += '<dialog id="api-key-reveal-modal" open>'
            + '<code id="houndarr-api-key-token">' + key + '</code></dialog>'
            + '<div id="edit-instance-form-shell-9"><input name="url" value="http://u:'
            + password + '@sonarr:8989"></div>';
          localStorage.setItem('htmx-history-cache', JSON.stringify(cache));
        }""",
        [key, password],
    )

    page.go_back()
    expect(page.locator('#app-content [data-page-key="settings"]')).to_have_count(1)
    _nav_to(page, "Dashboard", "dashboard")
    raw = _history_cache(page)
    assert key not in raw
    assert password not in raw


@pytest.mark.integration
def test_failed_restore_after_back_with_the_api_key_shown_unlocks_the_page(
    logged_in_page: Page, console_guard
) -> None:
    """Back with the key dialog open drops the dialog before the snapshot; when
    the restore then fails, the page it leaves behind must still scroll."""
    for p in _EXPECTED_500_CONSOLE_NOISE:
        console_guard.allow(p)
    page = logged_in_page
    logs = re.compile(r"/logs(\?.*)?$")
    _nav_to(page, "Logs", "logs")
    _nav_to(page, "Settings", "settings")
    _open_api_key_reveal(page)
    page.route(logs, lambda route: route.fulfill(status=500, body="Internal Server Error"))
    try:
        with page.expect_response(lambda r: r.status == 500):
            page.go_back()
        expect(page.locator("#api-key-reveal-modal")).to_have_count(0)
        assert page.evaluate("() => document.body.style.overflow") == ""
    finally:
        page.unroute(logs)


@pytest.mark.integration
def test_back_with_the_edit_dialog_open_keeps_the_url_password_out_of_history(
    logged_in_page: Page, mock_sonarr_url: str
) -> None:
    """The Edit dialog shows the *arr URL as entered, password included;
    Back with it open must not save that to the history cache."""
    page = logged_in_page
    password = f"pw{uuid.uuid4().hex}"
    _nav_to(page, "Settings", "settings")
    edit_form = _add_instance_and_open_edit(
        page,
        mock_sonarr_url.replace("://", f"://e2e:{password}@", 1),
        f"E2E URL Password {uuid.uuid4().hex[:8]}",
    )
    assert password in edit_form.locator('input[name="url"]').input_value()

    page.go_back()
    expect(page.locator('#app-content [data-page-key="dashboard"]')).to_have_count(1)
    assert password not in _history_cache(page)
    page.go_forward()
    expect(page.locator('#app-content [data-page-key="settings"]')).to_have_count(1)
    assert password not in page.content()


@pytest.mark.integration
def test_failed_restore_after_back_with_the_edit_dialog_open_closes_it(
    logged_in_page: Page, mock_sonarr_url: str, console_guard
) -> None:
    """Back with the Edit dialog open drops its form before the snapshot; when
    the restore then fails, the dialog must close rather than stay open empty."""
    for p in _EXPECTED_500_CONSOLE_NOISE:
        console_guard.allow(p)
    page = logged_in_page
    logs = re.compile(r"/logs(\?.*)?$")
    instance_name = f"E2E Edit Restore {uuid.uuid4().hex[:8]}"
    _nav_to(page, "Logs", "logs")
    _nav_to(page, "Settings", "settings")
    _add_instance_and_open_edit(page, mock_sonarr_url, instance_name)
    page.route(logs, lambda route: route.fulfill(status=500, body="Internal Server Error"))
    try:
        with page.expect_response(lambda r: r.status == 500):
            page.go_back()
        assert page.evaluate("() => document.getElementById('add-instance-modal').open") is False
        assert page.evaluate("() => document.body.style.overflow") == ""
    finally:
        page.unroute(logs)

    row = page.locator("#instance-tbody tr").filter(has_text=instance_name)
    row.locator('button[hx-get*="/settings/instances/"]').click()
    _expect_dialog_ready(page, page.locator('form[data-form-mode="edit"]'))


@pytest.mark.integration
def test_admin_reset_instances_refreshes_table_without_reload(
    logged_in_page: Page, houndarr_url: str, mock_sonarr_url: str
) -> None:
    """After Reset all instance settings the table row shows the default batch / interval."""
    page = logged_in_page
    instance_name = f"E2E Reset {uuid.uuid4().hex[:8]}"
    page.goto(f"{houndarr_url}/settings")

    page.get_by_role("button", name=re.compile(r"add\s*instance", re.I)).first.click()
    add_form = page.locator('form[data-form-mode="add"]')
    _expect_dialog_ready(page, add_form)
    add_form.locator('input[name="name"]').fill(instance_name)
    add_form.locator('select[name="type"]').select_option("sonarr")
    add_form.locator('input[name="url"]').fill(mock_sonarr_url)
    add_form.locator('input[name="api_key"]').fill("e2e-sonarr-key")
    add_form.locator('input[name="batch_size"]').fill("7")
    add_form.locator('input[name="sleep_interval_mins"]').fill("45")
    _test_connection_and_wait_for_success(
        page, add_form, add_form.locator("button[data-test-connection-btn]")
    )
    _submit_form(add_form)
    batch_cell = (
        page.locator("#instance-tbody tr")
        .filter(has_text=instance_name)
        .locator('[data-col="batch"]')
    )
    expect(batch_cell).to_have_text(re.compile(r"^\s*7 / 45m\s*$"), timeout=10_000)

    page.evaluate("() => { window.__resetNoReload = true; }")
    _open_admin_dropdown(page)
    page.locator('button[data-confirm-reset="instances"]').click()
    page.locator("#confirm-go").click()

    expect(page.locator("#admin-flash")).to_contain_text("Policy settings reset", timeout=4_000)
    expect(batch_cell).to_have_text(
        re.compile(rf"^\s*{DEFAULT_BATCH_SIZE} / {DEFAULT_SLEEP_INTERVAL_MINUTES}m\s*$"),
        timeout=4_000,
    )
    assert page.evaluate("() => window.__resetNoReload === true")


@pytest.mark.integration
def test_admin_action_server_error_shows_toast(
    logged_in_page: Page, houndarr_url: str, console_guard
) -> None:
    """An unswapped 5xx on an admin action surfaces the global toast instead of nothing."""
    for p in _EXPECTED_500_CONSOLE_NOISE:
        console_guard.allow(p)
    page = logged_in_page
    page.goto(f"{houndarr_url}/settings")
    _open_admin_dropdown(page)

    pattern = re.compile(r"/settings/admin/clear-logs$")
    page.route(pattern, lambda route: route.fulfill(status=500, body="Internal Server Error"))
    try:
        page.locator('button[data-confirm-reset="logs"]').click()
        with page.expect_response(
            lambda r: "/settings/admin/clear-logs" in r.url and r.request.method == "POST"
        ):
            page.locator("#confirm-go").click()
        expect(page.locator("#toast")).to_be_visible(timeout=4_000)
        expect(page.locator("#toast")).to_contain_text("Request failed (HTTP 500)")
        expect(page.locator("#admin-flash")).not_to_contain_text("Internal Server Error")
    finally:
        page.unroute(pattern)


_EXPECTED_429_CONSOLE_NOISE = [
    r"Failed to load resource: the server responded with a status of 429",
    r"Response Status Error Code 429",
]


@pytest.mark.integration
def test_admin_factory_reset_rate_limit_flash_renders(
    logged_in_page: Page, houndarr_url: str, console_guard
) -> None:
    """The factory-reset 429 flash lands in #admin-flash.

    The response is stubbed: tripping the real limit would lock /login for
    the rest of the suite, since both share one IP-scoped bucket.
    """
    for p in _EXPECTED_429_CONSOLE_NOISE:
        console_guard.allow(p)
    page = logged_in_page
    page.goto(f"{houndarr_url}/settings")
    _open_admin_dropdown(page)

    flash = (
        '<div data-admin-flash data-admin-flash-tone="danger" role="status">'
        "Too many attempts. Try again in a minute.</div>"
    )
    pattern = re.compile(r"/settings/admin/factory-reset$")
    page.route(
        pattern,
        lambda route: route.fulfill(
            status=429,
            body=flash,
            content_type="text/html",
            headers={"X-Houndarr-Swap-Error": "true"},
        ),
    )
    try:
        page.locator('button[data-confirm-reset="factory"]').click()
        page.locator("#confirm-phrase-input").fill("RESET")
        page.locator("#confirm-password-input").fill("WrongPassword123!")
        page.locator("#confirm-go").click()
        expect(page.locator("#admin-flash")).to_contain_text("Too many attempts", timeout=4_000)
        expect(page.locator("#toast")).to_be_hidden()
    finally:
        page.unroute(pattern)


_TEST_CONNECTION_500 = "Request failed (HTTP 500)"


def _fail_test_connection_in_add_modal(page: Page, mock_sonarr_url: str) -> Locator:
    """Open the add modal, run Test Connection against a routed 500, return its toast."""
    page.get_by_role("button", name=re.compile(r"add\s*instance", re.I)).first.click()
    add_form = page.locator('form[data-form-mode="add"]')
    _expect_dialog_ready(page, add_form)
    add_form.locator('input[name="name"]').fill(f"E2E Toast {uuid.uuid4().hex[:8]}")
    add_form.locator('select[name="type"]').select_option("sonarr")
    add_form.locator('input[name="url"]').fill(mock_sonarr_url)
    add_form.locator('input[name="api_key"]').fill("e2e-sonarr-key")
    with page.expect_response(lambda r: "/settings/instances/test-connection" in r.url):
        add_form.locator("button[data-test-connection-btn]").dispatch_event("click")
    toast = page.locator("#add-instance-modal > .toast")
    expect(toast).to_be_visible(timeout=4_000)
    expect(toast).to_contain_text(_TEST_CONNECTION_500)
    return toast


def _assert_toast_uncovered(toast: Locator) -> None:
    """``to_be_visible`` passes under a modal backdrop too; hit-test the toast's centre."""
    uncovered = toast.evaluate(
        """el => {
            const r = el.getBoundingClientRect();
            const hit = document.elementFromPoint(r.left + r.width / 2, r.top + r.height / 2);
            return el.contains(hit);
        }"""
    )
    assert uncovered, "the toast is drawn under the instance modal"


def _close_add_modal_and_expect_page_toast(page: Page) -> None:
    page.locator('#add-instance-modal [data-close-add-instance-modal="true"]').first.click()
    expect(page.locator("dialog#add-instance-modal[open]")).to_have_count(0, timeout=4_000)
    expect(page.locator("#toast")).to_be_visible()
    expect(page.locator("#toast")).to_contain_text(_TEST_CONNECTION_500)


@pytest.mark.integration
def test_error_toast_draws_above_open_instance_modal(
    logged_in_page: Page, houndarr_url: str, mock_sonarr_url: str, console_guard
) -> None:
    """A failed request from the instance modal shows a toast the modal does not cover.

    The modal is a top-layer <dialog>, so a toast left on <body> would sit
    under its backdrop.  Closing the modal hands the message to the page
    toast, and a reopened modal must draw its next toast on top again.
    """
    for p in _EXPECTED_500_CONSOLE_NOISE:
        console_guard.allow(p)
    page = logged_in_page
    page.goto(f"{houndarr_url}/settings")
    pattern = re.compile(r"/settings/instances/test-connection$")
    page.route(pattern, lambda route: route.fulfill(status=500, body="Internal Server Error"))
    try:
        toast = _fail_test_connection_in_add_modal(page, mock_sonarr_url)
        _assert_toast_uncovered(toast)
        # Measure after the 10px slide-in animation settles.
        gap = toast.evaluate(
            """el => Promise.all(el.getAnimations().map(a => a.finished))
                .then(() => window.innerHeight - el.getBoundingClientRect().bottom)"""
        )
        assert 20 <= gap <= 40, f"toast sits {gap}px above the viewport bottom, expected 28"

        _close_add_modal_and_expect_page_toast(page)
        _assert_toast_uncovered(_fail_test_connection_in_add_modal(page, mock_sonarr_url))
    finally:
        page.unroute(pattern)


@pytest.mark.integration
def test_error_toast_handed_over_after_history_restore(
    logged_in_page: Page, houndarr_url: str, mock_sonarr_url: str, console_guard
) -> None:
    """Back navigation restores the instance modal with its toast copy from htmx's snapshot;
    closing that modal must still hand a showing message to the page toast."""
    for p in _EXPECTED_500_CONSOLE_NOISE:
        console_guard.allow(p)
    page = logged_in_page
    page.goto(f"{houndarr_url}/settings")
    pattern = re.compile(r"/settings/instances/test-connection$")
    page.route(pattern, lambda route: route.fulfill(status=500, body="Internal Server Error"))
    try:
        _fail_test_connection_in_add_modal(page, mock_sonarr_url)
        _close_add_modal_and_expect_page_toast(page)
        expect(page.locator("#toast")).to_be_hidden(timeout=5_000)

        page.get_by_role("link", name="Dashboard", exact=True).first.click()
        page.wait_for_url(re.compile(rf"^{re.escape(houndarr_url)}/?$"))
        page.go_back()
        page.wait_for_url(re.compile(r"/settings$"))
        expect(page.locator("#add-instance-modal > .toast")).to_have_count(1)
        _wait_until_restored_settings_react(page)

        _fail_test_connection_in_add_modal(page, mock_sonarr_url)
        _close_add_modal_and_expect_page_toast(page)
    finally:
        page.unroute(pattern)


@pytest.mark.integration
def test_back_and_forward_do_not_bring_back_a_dialog_toast(
    logged_in_page: Page, houndarr_url: str, mock_sonarr_url: str, console_guard
) -> None:
    """A failure toast showing in the instance dialog when you leave with Back does not show
    again in the dialog after Forward."""
    for p in _EXPECTED_500_CONSOLE_NOISE:
        console_guard.allow(p)
    page = logged_in_page
    page.goto(f"{houndarr_url}/")
    _nav_to(page, "Settings", "settings")
    pattern = re.compile(r"/settings/instances/test-connection$")
    page.route(pattern, lambda route: route.fulfill(status=500, body="Internal Server Error"))
    try:
        _fail_test_connection_in_add_modal(page, mock_sonarr_url)
    finally:
        page.unroute(pattern)
    page.go_back()
    page.wait_for_url(re.compile(rf"^{re.escape(houndarr_url)}/?$"))
    page.go_forward()
    page.wait_for_url(re.compile(r"/settings$"))
    page.get_by_role("button", name=re.compile(r"add\s*instance", re.I)).first.click()
    _expect_dialog_ready(page, page.locator('form[data-form-mode="add"]'))
    expect(page.locator("#add-instance-modal > .toast")).to_be_hidden()


def _nav_to(page: Page, label: str, page_key: str) -> None:
    """Click a header nav pill and wait for its page to settle in ``#app-content``.

    Also waits for the load-triggered fetches (the update check, the
    What's new slot) to land: a history snapshot taken while one of their
    swaps settles keeps its htmx-* classes, and no restore clears them.
    """
    page.locator(".pill-nav").get_by_role("link", name=label, exact=True).click()
    expect(page.locator(f'#app-content [data-page-key="{page_key}"]')).to_have_count(1)
    page.wait_for_function("() => !document.querySelector('[hx-trigger*=\"load\"]')")
    _wait_for_htmx_idle(page)


def _is_logs_head_poll(request: Request) -> bool:
    return "/api/logs/head" in request.url


@pytest.mark.integration
def test_back_and_forward_onto_logs_keep_the_shell(logged_in_page: Page) -> None:
    """Back and Forward onto Logs land the whole page, not just its content.

    Logs is never in htmx's history cache, so each landing is a restore
    fetched from the server and swapped into ``<body>``.  The header,
    nav, Log out and title must survive it, and the Logs page must set
    itself up, which its first head poll shows.
    """
    page = logged_in_page
    _nav_to(page, "Dashboard", "dashboard")
    _nav_to(page, "Logs", "logs")
    _nav_to(page, "Settings", "settings")

    for step, page_key in (
        (page.go_back, "logs"),
        (page.go_back, "dashboard"),
        (page.go_forward, "logs"),
        (page.go_forward, "settings"),
        (page.go_back, "logs"),
    ):
        if page_key == "logs":
            # Setup polls at once; the 30 s interval of a leaked poll would miss this window.
            with page.expect_request(_is_logs_head_poll, timeout=5_000):
                step()
            expect(page).to_have_title("Logs | Houndarr")
            expect(page.locator("header nav")).to_be_visible()
            expect(page.get_by_role("button", name="Log out")).to_be_visible()
            expect(page.locator('[data-page-key="logs"]')).to_have_count(1)
        else:
            step()
        expect(page.locator(f'#app-content [data-page-key="{page_key}"]')).to_have_count(1)
        _wait_for_htmx_idle(page)

    _nav_to(page, "Settings", "settings")
    expect(page).to_have_title("Settings | Houndarr")


@pytest.mark.integration
@pytest.mark.parametrize("leave", ["nav", "back"])
def test_logs_head_poll_stops_after_leaving_logs(
    logged_in_page: Page, houndarr_url: str, leave: str
) -> None:
    """Leaving Logs, by the nav or by Back, stops its 30 s head poll."""
    page = logged_in_page
    page.clock.install()
    page.goto(f"{houndarr_url}/")
    _wait_for_htmx_idle(page)
    with page.expect_request(_is_logs_head_poll):
        _nav_to(page, "Logs", "logs")
    # Proves the fake clock drives the poll, so silence below means stopped.
    with page.expect_request(_is_logs_head_poll):
        page.clock.run_for(31_000)

    if leave == "nav":
        _nav_to(page, "Settings", "settings")
    else:
        page.go_back()
        expect(page.locator('#app-content [data-page-key="dashboard"]')).to_have_count(1)
        _wait_for_htmx_idle(page)
    # Leaving aborts at once; the 30 s backstop in pollHead must not pass this.
    page.wait_for_function(
        "() => window.__houndarrLogsPageController?.signal.aborted === true", timeout=2_000
    )

    polls: list[str] = []

    def record(request: Request) -> None:
        if _is_logs_head_poll(request):
            polls.append(request.url)

    page.on("request", record)
    page.clock.run_for(95_000)
    # Requests are reported in order, so once this one is seen any poll
    # the fast-forward fired has been recorded too.
    with page.expect_request(lambda r: r.url.endswith("/api/health")):
        page.evaluate("p => fetch(p).then(() => null)", f"{houndarr_url}/api/health")
    page.remove_listener("request", record)
    assert polls == []


@pytest.mark.integration
def test_dashboard_ticker_stops_after_leaving_dashboard(logged_in_page: Page) -> None:
    """Leaving the Dashboard aborts its page controller, which clears the
    1 s next-patrol ticker; coming back by Back sets up a live one."""
    page = logged_in_page
    aborted = "() => window.__houndarrDashboardPageController?.signal.aborted"
    expect(page.locator('#app-content [data-page-key="dashboard"]')).to_have_count(1)
    assert page.evaluate(aborted) is False

    _nav_to(page, "Logs", "logs")
    page.wait_for_function(f"() => ({aborted})() === true")

    page.go_back()
    expect(page.locator('#app-content [data-page-key="dashboard"]')).to_have_count(1)
    page.wait_for_function(f"() => ({aborted})() === false")


def _back_forward_back_onto_settings(page: Page) -> None:
    """Leave Settings for the Dashboard, then restore Settings three times."""
    _nav_to(page, "Settings", "settings")
    _nav_to(page, "Dashboard", "dashboard")
    for step in (page.go_back, page.go_forward, page.go_back):
        step()
        _wait_for_htmx_idle(page)
    expect(page.locator('#app-content [data-page-key="settings"]')).to_have_count(1)


@pytest.mark.integration
def test_password_toggle_works_after_history_restore(logged_in_page: Page, console_guard) -> None:
    """Back onto Settings rebinds the Admin > Security password controls.

    Every restore re-runs the page scripts; the controls must be bound
    exactly once, both on the restored form and on the form a later
    swap brings in.  A toggle bound twice flips twice per click and
    looks dead.
    """
    from tests.e2e_browser.conftest import ADMIN_PASS

    for p in _EXPECTED_422_CONSOLE_NOISE:
        console_guard.allow(p)

    page = logged_in_page
    _back_forward_back_onto_settings(page)
    _open_admin_dropdown(page)

    def expect_toggle_flips() -> None:
        field = page.locator("#admin-security #current-password")
        toggle = field.locator(
            "xpath=ancestor::div[contains(@class, 'input-wrap')]//button[@data-pw-toggle]"
        )
        expect(field).to_have_attribute("type", "password")
        toggle.click()
        expect(field).to_have_attribute("type", "text", timeout=2_000)
        toggle.click()
        expect(field).to_have_attribute("type", "password", timeout=2_000)

    expect_toggle_flips()

    pw_form = page.locator("#admin-security form")
    for name in ("current_password", "new_password", "new_password_confirm"):
        pw_form.locator(f'input[name="{name}"]').fill(ADMIN_PASS)
    with page.expect_response(
        lambda r: r.url.endswith("/settings/account/password") and r.request.method == "POST"
    ) as resp_info:
        pw_form.evaluate("f => f.requestSubmit()")
    assert resp_info.value.status == 422, resp_info.value.status
    _wait_for_htmx_idle(page)
    expect(page.locator("#admin-security")).to_contain_text(
        "New password must be different from current password."
    )
    expect_toggle_flips()


@pytest.mark.integration
def test_toast_keeps_its_time_after_history_restores(
    logged_in_page: Page, houndarr_url: str
) -> None:
    """A toast shown after Back and Forward stays up for its full time.

    Each restore re-runs the shell script; a stale copy's hide timer for
    an earlier toast must not take down a later one.
    """
    page = logged_in_page
    page.clock.install()
    page.goto(f"{houndarr_url}/")
    _wait_for_htmx_idle(page)
    _back_forward_back_onto_settings(page)

    page.evaluate(
        "() => document.body.dispatchEvent("
        "new CustomEvent('houndarr-toast', { detail: 'First message' }))"
    )
    page.clock.run_for(1_200)
    page.evaluate("() => window.houndarrShowToast('Second message')")
    # Past the first toast's 2.4 s, inside the second one's.
    page.clock.run_for(1_500)
    toast = page.locator("#toast")
    expect(toast).to_be_visible()
    expect(toast).not_to_have_class(re.compile(r"\bis-leaving\b"))
    expect(toast.locator(".toast__label")).to_have_text("Second message")


@pytest.mark.integration
def test_tooltips_show_after_history_restores(logged_in_page: Page) -> None:
    """A tooltip opens after Back and Forward even when one was shown before.

    Each restore re-runs the tooltip script and throws away the panel an
    earlier run made; triggers must bind to the run whose panel is live.
    """
    page = logged_in_page
    add_button = page.get_by_role("button", name=re.compile(r"add\s*instance", re.I)).first
    trigger = page.locator("#add-instance-modal[open] [data-tip-ref]").first
    shown = page.locator(".app-tooltip.is-visible")

    def hover_first_tooltip() -> None:
        add_button.click()
        _expect_dialog_ready(page, page.locator('form[data-form-mode="add"]'))
        trigger.hover()
        expect(shown).to_have_count(1)
        expect(shown).to_be_visible()
        page.mouse.move(0, 0)
        expect(shown).to_have_count(0)
        page.locator('#add-instance-modal [data-close-add-instance-modal="true"]').first.click()
        expect(page.locator("dialog#add-instance-modal[open]")).to_have_count(0)

    _nav_to(page, "Settings", "settings")
    hover_first_tooltip()
    _back_forward_back_onto_settings(page)
    _wait_until_restored_settings_react(page)
    hover_first_tooltip()
    expect(page.locator("#app-tooltip")).to_have_count(1)


def _open_add_instance_dialog(page: Page) -> None:
    page.get_by_role("button", name=re.compile(r"add\s*instance", re.I)).first.click()
    _expect_dialog_ready(page, page.locator('form[data-form-mode="add"]'))
    expect(page.locator("dialog#add-instance-modal:modal")).to_have_count(1)


def _expect_page_unlocked(page: Page) -> None:
    """No dialog is left open and ``<body>`` carries no scroll lock."""
    expect(page.locator("dialog[open]")).to_have_count(0)
    page.wait_for_function("() => document.body.style.overflow === ''", timeout=2_000)


@pytest.mark.integration
def test_help_link_in_instance_dialog_leaves_page_scrollable(logged_in_page: Page) -> None:
    """The dialog's help link swaps Settings Help in under the open dialog;
    the scroll lock the dialog set must not outlive it."""
    page = logged_in_page
    _nav_to(page, "Settings", "settings")
    _open_add_instance_dialog(page)
    page.locator("#add-instance-modal").get_by_role(
        "link", name="What do these settings mean?"
    ).click()
    expect(page.locator('#app-content [data-page-key="settings-help"]')).to_have_count(1)
    _expect_page_unlocked(page)


@pytest.mark.integration
def test_back_and_forward_with_dialog_open_leave_page_scrollable(logged_in_page: Page) -> None:
    """Back with the instance dialog open lands on a scrollable page, and
    Forward does not bring the dialog back as a stray non-modal copy."""
    page = logged_in_page
    _nav_to(page, "Dashboard", "dashboard")
    _nav_to(page, "Settings", "settings")
    _open_add_instance_dialog(page)

    page.go_back()
    expect(page.locator('#app-content [data-page-key="dashboard"]')).to_have_count(1)
    _expect_page_unlocked(page)

    page.go_forward()
    expect(page.locator('#app-content [data-page-key="settings"]')).to_have_count(1)
    _expect_page_unlocked(page)


@pytest.mark.integration
def test_back_does_not_restore_the_loading_dim(logged_in_page: Page) -> None:
    """htmx snapshots the page it leaves while the nav request is in
    flight; the loading dim captured then must not come back on Back."""
    page = logged_in_page
    _nav_to(page, "Dashboard", "dashboard")
    _nav_to(page, "Logs", "logs")
    page.go_back()
    expect(page.locator('#app-content [data-page-key="dashboard"]')).to_have_count(1)
    expect(page.locator("#app-content")).not_to_have_class(_SHELL_LOADING)


_SHELL_LOADING = re.compile(r"\bis-shell-loading\b")


@pytest.mark.integration
def test_quick_second_back_wins_over_a_slow_logs_restore(logged_in_page: Page) -> None:
    """Back onto Logs fetches the page; a second Back before that reply
    lands must leave the Dashboard showing when it finally arrives."""
    page = logged_in_page
    pattern = re.compile(r"/logs(\?.*)?$")
    failed = _failed_requests(page)
    try:
        restore = _back_onto_logs_with_restore_held(page, pattern)
        page.go_back()
        expect(page.locator('#app-content [data-page-key="dashboard"]')).to_have_count(1)
        _wait_for_failed(page, failed, restore.request)
        _release(restore)
        page.wait_for_timeout(500)
        expect(page.locator('#app-content [data-page-key="dashboard"]')).to_have_count(1)
        expect(page.locator('[data-page-key="logs"]')).to_have_count(0)
        expect(page).to_have_title("Dashboard | Houndarr")
    finally:
        page.unroute(pattern)


def _hold_requests(
    page: Page, pattern: re.Pattern[str], *, restore: bool, method: str | None = None
) -> list[Route]:
    """Hold htmx requests to *pattern* that are (or are not) history restores,
    sent with *method* when one is given."""
    held: list[Route] = []

    def handle(route: Route) -> None:
        is_restore = route.request.headers.get("hx-history-restore-request") == "true"
        is_htmx = route.request.headers.get("hx-request") == "true"
        method_matches = method is None or route.request.method == method
        if is_htmx and is_restore == restore and method_matches:
            held.append(route)
        else:
            route.continue_()

    page.route(pattern, handle)
    return held


def _failed_requests(page: Page) -> list[Request]:
    failed: list[Request] = []

    # Playwright cannot register a bound builtin such as failed.append.
    def record(request: Request) -> None:
        failed.append(request)

    page.on("requestfailed", record)
    return failed


def _poll(page: Page, done: Callable[[], bool], message: str) -> None:
    # Route and request handlers only run while the test waits on the page.
    for _ in range(50):
        if done():
            return
        page.wait_for_timeout(100)
    raise AssertionError(message)


def _wait_for_held(page: Page, held: list[Route]) -> Route:
    _poll(page, lambda: bool(held), "the request never reached the route")
    return held[-1]


def _wait_for_failed(page: Page, failed: list[Request], request: Request) -> None:
    _poll(page, lambda: request in failed, f"{request.url} was not abandoned")


def _release(route: Route) -> None:
    """Deliver a held reply; a request the page abandoned refuses it."""
    with suppress(Exception):
        route.fulfill(response=route.fetch())


@pytest.mark.integration
def test_back_wins_over_a_navigation_still_in_flight(logged_in_page: Page) -> None:
    """A nav click whose reply is still on its way is dropped, with its
    loading dim, as soon as Back starts loading Logs."""
    page = logged_in_page
    logs = re.compile(r"/logs(\?.*)?$")
    root = re.compile(r"/(\?.*)?$")
    failed = _failed_requests(page)
    try:
        _nav_to(page, "Dashboard", "dashboard")
        _nav_to(page, "Logs", "logs")
        _nav_to(page, "Settings", "settings")
        held_navigations = _hold_requests(page, root, restore=False)
        held_restores = _hold_requests(page, logs, restore=True)
        page.locator(".pill-nav").get_by_role("link", name="Dashboard", exact=True).click()
        navigation = _wait_for_held(page, held_navigations)
        page.go_back()
        restore = _wait_for_held(page, held_restores)
        _wait_for_failed(page, failed, navigation.request)
        expect(page.locator("#app-content")).not_to_have_class(_SHELL_LOADING)
        _release(navigation)
        _release(restore)
        expect(page.locator('#app-content [data-page-key="logs"]')).to_have_count(1)
        page.wait_for_timeout(500)
        expect(page).to_have_url(re.compile(r"/logs$"))
        expect(page.locator('#app-content [data-page-key="logs"]')).to_have_count(1)
        expect(page).to_have_title("Logs | Houndarr")
    finally:
        page.unroute(logs)
        page.unroute(root)


@pytest.mark.integration
def test_back_drops_every_navigation_in_flight(logged_in_page: Page) -> None:
    """Logs then Settings clicked, both still loading, then Back onto the
    cached Settings: both clicks are dropped, not only the latest."""
    page = logged_in_page
    _nav_to(page, "Settings", "settings")
    _nav_to(page, "Dashboard", "dashboard")
    logs = re.compile(r"/logs(\?.*)?$")
    settings = re.compile(r"/settings(\?.*)?$")
    held_logs = _hold_requests(page, logs, restore=False)
    held_settings = _hold_requests(page, settings, restore=False)
    failed = _failed_requests(page)
    try:
        page.locator(".pill-nav").get_by_role("link", name="Logs", exact=True).click()
        first = _wait_for_held(page, held_logs)
        page.locator(".pill-nav").get_by_role("link", name="Settings", exact=True).click()
        second = _wait_for_held(page, held_settings)
        page.go_back()
        _wait_for_failed(page, failed, first.request)
        _wait_for_failed(page, failed, second.request)
        _release(first)
        _release(second)
        page.wait_for_timeout(500)
        expect(page).to_have_url(re.compile(r"/settings$"))
        expect(page.locator('#app-content [data-page-key="settings"]')).to_have_count(1)
        expect(page).to_have_title("Settings | Houndarr")
    finally:
        page.unroute(logs)
        page.unroute(settings)


@pytest.mark.integration
def test_back_drops_a_repeat_click_htmx_queued(logged_in_page: Page) -> None:
    """Dashboard clicked twice (htmx queues the second behind the first),
    then Back onto Logs: dropping the first releases the second, which is
    dropped too, so Logs lands under its own address."""
    page = logged_in_page
    logs = re.compile(r"/logs(\?.*)?$")
    root = re.compile(r"/(\?.*)?$")
    failed = _failed_requests(page)
    try:
        _nav_to(page, "Logs", "logs")
        _nav_to(page, "Settings", "settings")
        held_navigations = _hold_requests(page, root, restore=False)
        held_restores = _hold_requests(page, logs, restore=True)
        dashboard = page.locator(".pill-nav").get_by_role("link", name="Dashboard", exact=True)
        dashboard.click()
        _wait_for_held(page, held_navigations)
        dashboard.click()
        page.go_back()
        restore = _wait_for_held(page, held_restores)
        # Firefox can drop the released click before it reaches the network.
        page.wait_for_timeout(500)
        for navigation in list(held_navigations):
            _wait_for_failed(page, failed, navigation.request)
            _release(navigation)
        _release(restore)
        expect(page.locator('#app-content [data-page-key="logs"]')).to_have_count(1)
        page.wait_for_timeout(500)
        expect(page).to_have_url(re.compile(r"/logs$"))
        expect(page.locator('#app-content [data-page-key="logs"]')).to_have_count(1)
        expect(page).to_have_title("Logs | Houndarr")
    finally:
        page.unroute(logs)
        page.unroute(root)


@pytest.mark.integration
def test_failed_navigation_does_not_drop_a_pending_restore(
    logged_in_page: Page, console_guard
) -> None:
    """A nav click that fails while Back onto Logs is loading leaves that
    restore to land, so the page matches the address."""
    for p in _EXPECTED_500_CONSOLE_NOISE:
        console_guard.allow(p)
    page = logged_in_page
    logs = re.compile(r"/logs(\?.*)?$")
    root = re.compile(r"/(\?.*)?$")
    try:
        restore = _back_onto_logs_with_restore_held(page, logs)
        page.route(root, lambda route: route.fulfill(status=500, body="Internal Server Error"))
        with page.expect_response(lambda r: r.status == 500):
            page.locator(".pill-nav").get_by_role("link", name="Dashboard", exact=True).click()
        _release(restore)
        expect(page.locator('#app-content [data-page-key="logs"]')).to_have_count(1)
        expect(page).to_have_url(re.compile(r"/logs$"))
        expect(page).to_have_title("Logs | Houndarr")
    finally:
        page.unroute(logs)
        page.unroute(root)


def _back_onto_logs_with_restore_held(page: Page, logs: re.Pattern[str]) -> Route:
    """From Settings (Dashboard, Logs, Settings), press Back with the Logs fetch held."""
    _nav_to(page, "Dashboard", "dashboard")
    _nav_to(page, "Logs", "logs")
    _nav_to(page, "Settings", "settings")
    held = _hold_requests(page, logs, restore=True)
    page.go_back()
    page.wait_for_url(re.compile(r"/logs$"))
    return _wait_for_held(page, held)


@pytest.mark.integration
@pytest.mark.parametrize(
    ("scope", "link", "target"),
    [
        (".pill-nav", "Dashboard", r"/(\?.*)?$"),
        ("#app-content", "Settings Guide", r"/settings/help(\?.*)?$"),
    ],
    ids=["shell-nav", "page-link"],
)
def test_restore_landing_first_drops_a_later_navigation(
    logged_in_page: Page, scope: str, link: str, target: str
) -> None:
    """Back onto Logs, a click while Logs loads, Logs lands first: the
    click is dropped, so Logs stays under its own address. A link in the
    page targets the same content area as the nav, so it counts too."""
    page = logged_in_page
    logs = re.compile(r"/logs(\?.*)?$")
    clicked = re.compile(target)
    failed = _failed_requests(page)
    try:
        restore = _back_onto_logs_with_restore_held(page, logs)
        held_navigations = _hold_requests(page, clicked, restore=False)
        page.locator(scope).get_by_role("link", name=link, exact=True).click()
        navigation = _wait_for_held(page, held_navigations)
        _release(restore)
        expect(page.locator('#app-content [data-page-key="logs"]')).to_have_count(1)
        _wait_for_failed(page, failed, navigation.request)
        _release(navigation)
        page.wait_for_timeout(500)
        expect(page).to_have_url(re.compile(r"/logs$"))
        expect(page).to_have_title("Logs | Houndarr")
    finally:
        page.unroute(logs)
        page.unroute(clicked)


@pytest.mark.integration
def test_second_back_drops_a_slower_first_restore(logged_in_page: Page) -> None:
    """Two Backs onto pages that both have to be fetched: the first fetch
    is dropped when the second starts, so it can't land over Logs later."""
    page = logged_in_page
    logs = re.compile(r"/logs(\?.*)?$")
    settings = re.compile(r"/settings(\?.*)?$")
    failed = _failed_requests(page)
    try:
        _nav_to(page, "Logs", "logs")
        _nav_to(page, "Settings", "settings")
        _nav_to(page, "Dashboard", "dashboard")
        held_settings = _hold_requests(page, settings, restore=True)
        held_logs = _hold_requests(page, logs, restore=True)
        page.evaluate("() => localStorage.removeItem('htmx-history-cache')")
        page.go_back()
        first = _wait_for_held(page, held_settings)
        page.go_back()
        second = _wait_for_held(page, held_logs)
        _wait_for_failed(page, failed, first.request)
        _release(second)
        expect(page.locator('#app-content [data-page-key="logs"]')).to_have_count(1)
        _release(first)
        page.wait_for_timeout(500)
        expect(page).to_have_url(re.compile(r"/logs$"))
        expect(page.locator('#app-content [data-page-key="logs"]')).to_have_count(1)
        expect(page).to_have_title("Logs | Houndarr")
    finally:
        page.unroute(logs)
        page.unroute(settings)


@pytest.mark.integration
def test_navigation_started_before_app_js_reruns_stays_tracked(logged_in_page: Page) -> None:
    """A Logs click made after Back but before app.js has re-run is still
    dropped by the next restore that lands."""
    page = logged_in_page
    app_js = re.compile(r"/static/js/app\.js(\?.*)?$")
    logs = re.compile(r"/logs(\?.*)?$")
    held_scripts: list[Route] = []

    def hold_script(route: Route) -> None:
        held_scripts.append(route)

    failed = _failed_requests(page)
    try:
        _nav_to(page, "Settings", "settings")
        held_navigations = _hold_requests(page, logs, restore=False)
        page.route(app_js, hold_script)
        page.go_back()
        script = _wait_for_held(page, held_scripts)
        page.locator(".pill-nav").get_by_role("link", name="Logs", exact=True).click()
        navigation = _wait_for_held(page, held_navigations)
        page.evaluate("() => { window.__testPreviousAppRun = window.__houndarrAppController; }")
        script.fallback()
        page.unroute(app_js)
        page.wait_for_function("() => window.__testPreviousAppRun.signal.aborted")
        page.evaluate("() => localStorage.removeItem('htmx-history-cache')")
        page.go_forward()
        expect(page.locator('#app-content [data-page-key="settings"]')).to_have_count(1)
        _wait_for_failed(page, failed, navigation.request)
        _release(navigation)
        page.wait_for_timeout(500)
        expect(page).to_have_url(re.compile(r"/settings$"))
        expect(page.locator('#app-content [data-page-key="settings"]')).to_have_count(1)
        expect(page).to_have_title("Settings | Houndarr")
    finally:
        page.unroute(app_js)
        page.unroute(logs)


@pytest.mark.integration
def test_navigation_landing_first_drops_a_pending_restore(logged_in_page: Page) -> None:
    """Back onto Logs, then a Dashboard click that lands before Logs does:
    the restore is dropped, so the Dashboard stays under its own address."""
    page = logged_in_page
    logs = re.compile(r"/logs(\?.*)?$")
    failed = _failed_requests(page)
    try:
        restore = _back_onto_logs_with_restore_held(page, logs)
        _nav_to(page, "Dashboard", "dashboard")
        _wait_for_failed(page, failed, restore.request)
        _release(restore)
        page.wait_for_timeout(500)
        expect(page).to_have_url(re.compile(r"/$"))
        expect(page.locator('#app-content [data-page-key="dashboard"]')).to_have_count(1)
        expect(page).to_have_title("Dashboard | Houndarr")
    finally:
        page.unroute(logs)


@pytest.mark.integration
def test_cached_restore_drops_a_navigation_in_flight(logged_in_page: Page) -> None:
    """A Logs click still loading, then Back onto the cached Dashboard: the
    click is dropped, so the Dashboard stays under its own address."""
    page = logged_in_page
    _nav_to(page, "Dashboard", "dashboard")
    _nav_to(page, "Settings", "settings")
    logs = re.compile(r"/logs(\?.*)?$")
    held = _hold_requests(page, logs, restore=False)
    failed = _failed_requests(page)
    try:
        page.locator(".pill-nav").get_by_role("link", name="Logs", exact=True).click()
        navigation = _wait_for_held(page, held)
        page.go_back()
        expect(page.locator('#app-content [data-page-key="dashboard"]')).to_have_count(1)
        _wait_for_failed(page, failed, navigation.request)
        _release(navigation)
        page.wait_for_timeout(500)
        expect(page).to_have_url(re.compile(r"/$"))
        expect(page.locator('#app-content [data-page-key="dashboard"]')).to_have_count(1)
        expect(page).to_have_title("Dashboard | Houndarr")
    finally:
        page.unroute(logs)


def _open_whats_new_from_settings(page: Page) -> None:
    _open_admin_dropdown(page)
    page.locator("#admin-updates").get_by_role("button", name="What's new").click()
    expect(page.locator("dialog#changelog-modal:modal")).to_have_count(1)


@pytest.mark.integration
def test_whats_new_reopens_after_back_and_forward(logged_in_page: Page) -> None:
    """Forward onto a page left with What's new open drops the restored copy
    and keeps a target for the next open."""
    page = logged_in_page
    _nav_to(page, "Settings", "settings")
    _open_whats_new_from_settings(page)
    page.go_back()
    expect(page.locator('#app-content [data-page-key="dashboard"]')).to_have_count(1)
    page.go_forward()
    expect(page.locator('#app-content [data-page-key="settings"]')).to_have_count(1)
    _expect_page_unlocked(page)
    expect(page.locator("#changelog-slot")).to_have_count(1)
    _open_whats_new_from_settings(page)


@pytest.mark.integration
def test_modal_outside_the_page_survives_a_page_swap(logged_in_page: Page) -> None:
    """What's new sits outside #app-content; a page swap under it must not
    close it or release its scroll lock."""
    page = logged_in_page
    _nav_to(page, "Settings", "settings")
    _open_whats_new_from_settings(page)
    page.evaluate(
        "() => htmx.ajax('GET', document.querySelector('.pill-nav a[data-shell-route=\"/logs\"]')"
        ".getAttribute('hx-get'), { target: '#app-content', swap: 'innerHTML' })"
    )
    expect(page.locator('#app-content [data-page-key="logs"]')).to_have_count(1)
    expect(page.locator("dialog#changelog-modal:modal")).to_have_count(1)
    assert page.evaluate("() => document.body.style.overflow") == "hidden"


@pytest.mark.integration
def test_restore_drops_a_stale_toast_and_confirm_prompt(logged_in_page: Page) -> None:
    """Forward onto a page left with a toast and a confirm prompt showing
    brings back neither: no timer would hide the toast, and the prompt has
    no action behind it."""
    page = logged_in_page
    _nav_to(page, "Settings", "settings")
    _open_admin_dropdown(page)
    page.locator('button[data-confirm-reset="logs"]').click()
    expect(page.locator("#confirm-dialog")).to_be_visible()
    page.evaluate(
        "() => document.body.dispatchEvent(new CustomEvent('houndarr-toast', { detail: 'Saved' }))"
    )
    toast = page.locator("#confirm-dialog > .toast")
    expect(toast).to_be_visible()
    page.go_back()
    expect(page.locator('#app-content [data-page-key="dashboard"]')).to_have_count(1)
    page.go_forward()
    expect(page.locator('#app-content [data-page-key="settings"]')).to_have_count(1)
    expect(page.locator("#confirm-dialog")).to_be_hidden()
    expect(toast).to_be_hidden()
    # A copy left showing would come up again with the next prompt.
    _open_admin_dropdown(page)
    page.locator('button[data-confirm-reset="logs"]').click()
    expect(page.locator("#confirm-dialog")).to_be_visible()
    expect(toast).to_be_hidden()


@pytest.mark.integration
def test_restore_drops_a_stale_toast_on_the_page(logged_in_page: Page) -> None:
    page = logged_in_page
    _nav_to(page, "Settings", "settings")
    page.evaluate(
        "() => document.body.dispatchEvent(new CustomEvent('houndarr-toast', { detail: 'Saved' }))"
    )
    expect(page.locator("#toast")).to_be_visible()
    page.go_back()
    expect(page.locator('#app-content [data-page-key="dashboard"]')).to_have_count(1)
    page.go_forward()
    expect(page.locator('#app-content [data-page-key="settings"]')).to_have_count(1)
    expect(page.locator("#toast")).to_be_hidden(timeout=500)


@pytest.mark.integration
def test_restore_closes_a_mobile_menu_left_open(logged_in_page: Page) -> None:
    page = logged_in_page
    page.set_viewport_size({"width": 400, "height": 800})
    page.locator("#mobile-nav-toggle").click()
    expect(page.locator("#mobile-nav-menu")).to_have_class(re.compile(r"\bis-open\b"))
    page.locator("#mobile-nav-menu").get_by_role("link", name="Settings", exact=True).click()
    expect(page.locator('#app-content [data-page-key="settings"]')).to_have_count(1)
    page.locator("#mobile-nav-toggle").click()
    expect(page.locator("#mobile-nav-menu")).to_have_class(re.compile(r"\bis-open\b"))
    page.go_back()
    expect(page.locator('#app-content [data-page-key="dashboard"]')).to_have_count(1)
    page.go_forward()
    expect(page.locator('#app-content [data-page-key="settings"]')).to_have_count(1)
    expect(page.locator("#mobile-nav-menu")).not_to_have_class(re.compile(r"\bis-open\b"))


@pytest.mark.integration
def test_instance_dialog_has_one_scrollbar_after_restore(logged_in_page: Page) -> None:
    """The dialog's scrollbar, saved in the page snapshot, must not come
    back frozen next to the live one."""
    page = logged_in_page
    bars = page.locator("#add-instance-modal > .hx-scrollbar--modal")
    _nav_to(page, "Settings", "settings")
    _open_add_instance_dialog(page)
    expect(bars).to_have_count(1)
    page.locator("#add-instance-modal").get_by_role(
        "link", name="What do these settings mean?"
    ).click()
    expect(page.locator('#app-content [data-page-key="settings-help"]')).to_have_count(1)
    page.go_back()
    expect(page.locator('#app-content [data-page-key="settings"]')).to_have_count(1)
    _open_add_instance_dialog(page)
    expect(bars).to_have_count(1)


@pytest.mark.integration
@pytest.mark.parametrize(
    ("failure", "motion", "message"),
    [
        ("http-500", "no-preference", "Request failed (HTTP 500)"),
        ("network", "reduce", "Could not reach Houndarr"),
    ],
)
def test_changelog_dismiss_error_toast_outlives_the_modal(
    logged_in_page: Page,
    houndarr_url: str,
    console_guard,
    failure: str,
    motion: str,
    message: str,
) -> None:
    """The changelog modal closes even when dismiss fails; its error toast must stay on screen."""
    for p in [*_EXPECTED_500_CONSOLE_NOISE, r"net::ERR_FAILED"]:
        console_guard.allow(p)
    page = logged_in_page
    page.emulate_media(reduced_motion=motion)
    page.goto(f"{houndarr_url}/settings")
    _open_admin_dropdown(page)
    page.get_by_role("button", name=re.compile(r"what'?s\s*new", re.I)).click()
    expect(page.locator("dialog#changelog-modal[open]")).to_be_visible(timeout=4_000)

    pattern = re.compile(r"/settings/changelog/dismiss$")
    page.route(
        pattern,
        lambda route: (
            route.fulfill(status=500, body="") if failure == "http-500" else route.abort("failed")
        ),
    )
    try:
        page.locator('[data-changelog-dismiss="true"]').click()
        expect(page.locator("dialog#changelog-modal")).to_have_count(0, timeout=4_000)
        expect(page.locator("#toast")).to_be_visible()
        expect(page.locator("#toast")).to_contain_text(message)
    finally:
        page.unroute(pattern)


@pytest.mark.integration
def test_error_toast_skips_gets_and_reports_unreachable_server(
    logged_in_page: Page, houndarr_url: str, console_guard
) -> None:
    """A failed GET stays silent (the dashboard polls); a mutation that never lands toasts.

    A 429 without Houndarr's ``X-Houndarr-Swap-Error`` marker stands in for
    a reverse proxy's rate-limit page: it must never replace the target, on
    a GET it stays silent, and on a mutation it gets the toast.
    """
    noise = [*_EXPECTED_500_CONSOLE_NOISE, *_EXPECTED_429_CONSOLE_NOISE, r"net::ERR_FAILED"]
    for p in noise:
        console_guard.allow(p)
    page = logged_in_page
    page.goto(f"{houndarr_url}/settings")

    def respond(route: Route) -> None:
        outcome = route.request.url.rsplit("=", 1)[-1]
        if outcome == "abort":
            route.abort("failed")
        else:
            route.fulfill(status=int(outcome), body="proxy rate-limit page")

    probe = re.compile(r"/settings/toast-probe\?outcome=")
    page.route(probe, respond)
    request = """([verb, outcome]) => htmx
        .ajax(verb, '/settings/toast-probe?outcome=' + outcome,
              {target: '#admin-flash', swap: 'innerHTML'})
        .then(() => 'done', () => 'done')"""
    try:
        page.evaluate(request, ["GET", "500"])
        expect(page.locator("#toast")).to_be_hidden()
        page.evaluate(request, ["GET", "429"])
        expect(page.locator("#admin-flash")).not_to_contain_text("proxy rate-limit page")
        expect(page.locator("#toast")).to_be_hidden()
        page.evaluate(request, ["POST", "429"])
        expect(page.locator("#admin-flash")).not_to_contain_text("proxy rate-limit page")
        expect(page.locator("#toast")).to_contain_text("Request failed (HTTP 429)")
        page.evaluate(request, ["POST", "abort"])
        expect(page.locator("#toast")).to_contain_text("Could not reach Houndarr", timeout=4_000)
    finally:
        page.unroute(probe)


_STATUS_PATTERN = re.compile(r"/api/status(\?|$)")


def _status_instance(
    iid: int, name: str, *, enabled: bool = True, error: dict[str, Any] | None = None
) -> dict[str, Any]:
    """One ``/api/status`` instance with every field the dashboard reads."""
    return {
        "id": iid,
        "name": name,
        "type": "sonarr",
        "enabled": enabled,
        "missing_enabled": True,
        "last_search_at": None,
        "last_cycle_end": None,
        "searched_24h": 0,
        "skipped_24h": 0,
        "errors_24h": 0,
        "searches_last_hour": 0,
        "last_activity_action": None,
        "last_activity_at": None,
        "batch_size": 2,
        "sleep_interval_mins": 30,
        "hourly_cap": 4,
        "cooldown_days": 14,
        "cutoff_enabled": False,
        "cutoff_batch_size": 1,
        "cutoff_hourly_cap": 1,
        "post_release_grace_hrs": 6,
        "queue_limit": 0,
        "lifetime_searched": 0,
        "last_dispatch_at": None,
        "active_error": error,
        "cooldown_breakdown": {"missing": 0, "cutoff": 0, "upgrade": 0},
        "unlocking_next": [],
        "cooldown_total": 0,
        "monitored_total": 10,
        "unreleased_count": 0,
        "snapshot_refreshed_at": None,
        "upgrade_enabled": False,
        "upgrade_cooldown_days": 90,
        "upgrade_hourly_cap": 1,
    }


def _active_error(message: str, unreachable: bool | None) -> dict[str, Any]:
    """An ``active_error`` whose newest row is 2m old and whose streak began 3h ago.

    ``unreachable=None`` leaves the field out.
    """
    now = datetime.now(UTC)
    error: dict[str, Any] = {
        "timestamp": (now - timedelta(minutes=2)).strftime("%Y-%m-%dT%H:%M:%S.000Z"),
        "since": (now - timedelta(hours=3)).strftime("%Y-%m-%dT%H:%M:%S.000Z"),
        "message": message,
        "reason": None,
        "failures_count": 2,
    }
    if unreachable is not None:
        error["unreachable"] = unreachable
    return error


def _render_dashboard_from_stub(
    page: Page,
    houndarr_url: str,
    instances: list[dict[str, Any]],
    recent_searches: list[dict[str, Any]] | None = None,
) -> None:
    """Load the dashboard, then refresh the grid from a stubbed ``/api/status``.

    ``htmx.ajax`` on ``#instance-grid`` goes through the same beforeSwap path
    as the 30-second poll.  The caller unroutes ``_STATUS_PATTERN``.
    """
    envelope = json.dumps({"instances": instances, "recent_searches": recent_searches or []})
    page.route(
        _STATUS_PATTERN,
        lambda route: route.fulfill(status=200, content_type="application/json", body=envelope),
    )
    page.goto(f"{houndarr_url}/")
    page.wait_for_function("() => window.htmx && document.getElementById('instance-grid')")
    page.evaluate(
        "() => { const grid = document.getElementById('instance-grid');"
        " return htmx.ajax('GET', grid.getAttribute('hx-get'),"
        " {source: grid, target: grid, swap: 'innerHTML'}); }"
    )
    expect(page.locator(".dash-card__name")).to_have_text([i["name"] for i in instances])


def _card(page: Page, name: str) -> Locator:
    return page.locator("article.dash-card").filter(
        has=page.locator(".dash-card__name", has_text=re.compile(rf"^{re.escape(name)}$"))
    )


_UNAUTHORIZED = (
    "unhandled error in search cycle for 'Rejected': Client error '401 Unauthorized' "
    "for url 'http://sonarr:8989/api/v3/wanted/missing'"
)


@pytest.mark.integration
def test_dashboard_calls_only_an_unreachable_instance_offline(
    logged_in_page: Page, houndarr_url: str
) -> None:
    """A 401 reads as needing attention; only a Could not reach outage is offline (#959)."""
    page = logged_in_page
    instances = [
        _status_instance(
            9001, "Unreachable", error=_active_error("Could not reach http://sonarr:8989", True)
        ),
        _status_instance(9002, "Rejected", error=_active_error(_UNAUTHORIZED, False)),
    ]
    try:
        _render_dashboard_from_stub(page, houndarr_url, instances)

        expect(page.locator(".dash-alert__head")).to_have_text(
            "2 instances need attention, 1 offline"
        )
        expect(page.locator(".dash-sub__sentence")).to_have_text(
            "0 of 2 hounds on patrol. 2 instances need attention."
        )
        unreachable, rejected = _card(page, "Unreachable"), _card(page, "Rejected")
        # The outage dates from its own row, any other error from its streak's start.
        expect(unreachable.locator(".dash-card__foot-text")).to_have_text("offline since 2m ago")
        expect(rejected.locator(".dash-card__foot-text")).to_have_text(
            "needs attention since 3h ago"
        )
        expect(unreachable.locator(".dash-unlocks--empty")).to_have_text(
            "Instance offline. Cooldowns are hidden until it works again."
        )
        expect(rejected.locator(".dash-unlocks--empty")).to_have_text(
            "Instance needs attention. Cooldowns are hidden until it works again."
        )
        for card in (unreachable, rejected):
            expect(card.locator('[data-run-now-btn="true"]')).to_be_disabled()
    finally:
        page.unroute(_STATUS_PATTERN)


@pytest.mark.integration
@pytest.mark.parametrize(
    ("failing", "head"),
    [(1, "1 instance needs attention"), (2, "2 instances need attention")],
)
def test_dashboard_says_needs_attention_when_nothing_is_unreachable(
    logged_in_page: Page, houndarr_url: str, failing: int, head: str
) -> None:
    """An error without the reachability field also reads as needing attention."""
    page = logged_in_page
    instances = [
        _status_instance(9003 + i, f"Rejected {i}", error=_active_error(_UNAUTHORIZED, None))
        for i in range(failing)
    ] + [_status_instance(9010, "Healthy")]
    try:
        _render_dashboard_from_stub(page, houndarr_url, instances)

        expect(page.locator(".dash-alert__head")).to_have_text(head)
        expect(_card(page, "Rejected 0").locator(".dash-card__foot-text")).to_have_text(
            "needs attention since 3h ago"
        )
    finally:
        page.unroute(_STATUS_PATTERN)


@pytest.mark.integration
@pytest.mark.parametrize(
    ("failing", "head"),
    [(1, "1 instance offline"), (2, "2 instances offline")],
)
def test_dashboard_keeps_offline_wording_for_an_outage(
    logged_in_page: Page, houndarr_url: str, failing: int, head: str
) -> None:
    page = logged_in_page
    outage = "Could not reach http://sonarr:8989"
    instances = [
        _status_instance(9011 + i, f"Unreachable {i}", error=_active_error(outage, True))
        for i in range(failing)
    ] + [_status_instance(9020, "Healthy")]
    try:
        _render_dashboard_from_stub(page, houndarr_url, instances)

        expect(page.locator(".dash-alert__head")).to_have_text(head)
        expect(_card(page, "Unreachable 0").locator(".dash-card__foot-text")).to_have_text(
            "offline since 2m ago"
        )
    finally:
        page.unroute(_STATUS_PATTERN)


@pytest.mark.integration
def test_dashboard_hourly_budget_adds_only_limits_that_apply(
    logged_in_page: Page, houndarr_url: str
) -> None:
    """The bar's total and its spoken label name the limits the engine uses."""
    page = logged_in_page
    # name: instance fields, the shown value, the spoken limits (None for the unlimited tile)
    cases: dict[str, tuple[dict[str, Any], str, str | None]] = {
        "All on": (
            {"cutoff_enabled": True, "upgrade_enabled": True, "upgrade_hourly_cap": 10},
            "3 / 10",
            "Missing limit 4, cutoff limit 1, upgrade limit 5.",
        ),
        "Cutoff without limit": (
            {"cutoff_enabled": True, "cutoff_hourly_cap": 0},
            "3 / 4",
            "Missing limit 4, cutoff limit none, upgrade limit off.",
        ),
        "Missing without limit": ({"hourly_cap": 0}, "Unlimited", None),
        "Missing off": (
            {"missing_enabled": False, "hourly_cap": 0, "cutoff_enabled": True},
            "3 / 1",
            "Missing limit off, cutoff limit 1, upgrade limit off.",
        ),
        "Only searches without limit": (
            {"missing_enabled": False, "cutoff_enabled": True, "cutoff_hourly_cap": 0},
            "Unlimited",
            None,
        ),
        "Nothing on": ({"missing_enabled": False}, "Off", None),
    }
    instances = [
        _status_instance(9031 + i, name) | {"searches_last_hour": 3} | fields
        for i, (name, (fields, _, _)) in enumerate(cases.items())
    ]
    try:
        _render_dashboard_from_stub(page, houndarr_url, instances)

        for name, (_, value, spoken) in cases.items():
            card = _card(page, name)
            expect(card.locator(".dash-card__budget-value")).to_have_text(value)
            if spoken is not None:
                expect(card.locator(".dash-card__budget-bar")).to_have_attribute(
                    "aria-label", re.compile(re.escape(spoken) + "$")
                )
    finally:
        page.unroute(_STATUS_PATTERN)


def _patrol(failing: int, healthy: int, disabled: int, clean: int = 0) -> list[dict[str, Any]]:
    """Failing, healthy and disabled instances.

    ``disabled`` instances carry a stale error; ``clean`` disabled ones carry none.
    """
    return (
        [
            _status_instance(9101 + i, f"Failing {i}", error=_active_error(_UNAUTHORIZED, False))
            for i in range(failing)
        ]
        + [_status_instance(9201 + i, f"Healthy {i}") for i in range(healthy)]
        + [
            _status_instance(
                9301 + i,
                f"Disabled {i}",
                enabled=False,
                error=_active_error(_UNAUTHORIZED, False),
            )
            for i in range(disabled)
        ]
        + [_status_instance(9401 + i, f"Paused {i}", enabled=False) for i in range(clean)]
    )


@pytest.mark.integration
@pytest.mark.parametrize(
    ("failing", "healthy", "disabled", "clean", "sentence"),
    [
        pytest.param(
            7, 0, 1, 0, "0 of 8 hounds on patrol. 7 instances need attention.", id="7-0-1"
        ),
        pytest.param(
            6, 1, 1, 0, "1 of 8 hounds on patrol. 6 instances need attention.", id="6-1-1"
        ),
        pytest.param(1, 6, 1, 0, "6 of 8 hounds on patrol. Failing 0 needs attention.", id="1-6-1"),
        pytest.param(1, 1, 0, 1, "1 of 3 hounds on patrol. Failing 0 needs attention.", id="clean"),
        pytest.param(1, 1, 0, 0, "1 of 2 hounds on patrol. Failing 0 needs attention.", id="1-1-0"),
    ],
)
def test_dashboard_heading_counts_no_disabled_instance_on_patrol(
    logged_in_page: Page,
    houndarr_url: str,
    failing: int,
    healthy: int,
    disabled: int,
    clean: int,
    sentence: str,
) -> None:
    """A disabled instance is never on patrol, with or without a stale error (#958)."""
    page = logged_in_page
    try:
        _render_dashboard_from_stub(page, houndarr_url, _patrol(failing, healthy, disabled, clean))

        expect(page.locator(".dash-sub__sentence")).to_have_text(sentence)
    finally:
        page.unroute(_STATUS_PATTERN)


@pytest.mark.integration
def test_dashboard_heading_without_failures_counts_enabled_instances(
    logged_in_page: Page, houndarr_url: str
) -> None:
    page = logged_in_page
    try:
        _render_dashboard_from_stub(page, houndarr_url, _patrol(0, 7, 1))

        expect(page.locator(".dash-sub__sentence")).to_have_text(
            re.compile(r"^All 7 hounds on patrol\. ")
        )
    finally:
        page.unroute(_STATUS_PATTERN)


_FORCED_POPUP = re.compile(r"/settings/changelog/popup\?force=1$")
_PAGE_CHECK = re.compile(r"/settings/changelog/popup$")
_ADD_SAVE = re.compile(r"/settings/instances$")
_EDIT_SAVE = re.compile(r"/settings/instances/\d+$")
_TOGGLE = re.compile(r"/settings/instances/\d+/toggle-enabled$")
_TOGGLE_BUTTON = 'button[hx-post*="/toggle-enabled"]'
_EDIT_LOAD = re.compile(r"/settings/instances/\d+/edit$")
_EDIT_BUTTON = 'button[hx-get$="/edit"]'
_STATUS_ROW_LOAD = re.compile(r"/settings/admin/update-check$")
_AUTO_CHECK_SWITCH = re.compile(r"/settings/admin/update-check/preferences$")
_CHECK_NOW = re.compile(r"/settings/admin/update-check/refresh$")
_CHANGELOG_SWITCH = '#admin-updates form[hx-post$="/settings/changelog/preferences"] input'

# Keeps the delayed What's new check from firing until the test calls window.__runPageCheck().
_DEFER_PAGE_CHECK = """
document.addEventListener('htmx:confirm', (evt) => {
  if (evt.detail.elt.id !== 'changelog-slot') return;
  evt.preventDefault();
  window.__runPageCheck = () => evt.detail.issueRequest(true);
}, true);
"""

_SETTINGS_SNAPSHOT_CACHED = (
    "() => JSON.parse(localStorage.getItem('htmx-history-cache') || '[]')"
    ".some((item) => item.content.includes('data-page-key=\"settings\"'))"
)


def _wait_for_load_triggers(page: Page) -> None:
    page.wait_for_function("() => !document.querySelector('[hx-trigger*=\"load\"]')")
    _wait_for_htmx_idle(page)


def _click_whats_new(page: Page) -> None:
    page.locator("#admin-updates").get_by_role("button", name="What's new").click()


def _flip_switch(page: Page, label: str) -> None:
    page.locator("#admin-updates label", has_text=label).click()


def _status_row(marker: str) -> str:
    return f'<div id="update-check-status" data-e2e="{marker}"></div>'


def _close_instance_dialog(page: Page) -> None:
    page.locator('#add-instance-modal [data-close-add-instance-modal="true"]').first.click()
    expect(page.locator("dialog#add-instance-modal[open]")).to_have_count(0)


def _open_tested_add_form(page: Page, mock_sonarr_url: str, name: str) -> Locator:
    form = _open_filled_add_form(page, mock_sonarr_url, name)
    _test_connection_and_wait_for_success(
        page, form, form.locator("button[data-test-connection-btn]")
    )
    return form


def _open_edit(page: Page, row: Locator) -> Locator:
    row.locator('button[hx-get*="/settings/instances/"]').click()
    form = page.locator('form[data-form-mode="edit"]')
    _expect_dialog_ready(page, form)
    return form


def _row_by_id(page: Page, name: str) -> Locator:
    """The row of instance *name*, found by id so it still matches after a rename."""
    row_id = page.locator("#instance-tbody tr").filter(has_text=name).get_attribute("id")
    return page.locator(f"#{row_id}")


def _expect_settings_snapshot(page: Page, *, cached: bool) -> None:
    check = _SETTINGS_SNAPSHOT_CACHED if cached else f"() => !({_SETTINGS_SNAPSHOT_CACHED})()"
    page.wait_for_function(check, timeout=5_000)


def _set_changelog_popups(page: Page, enabled: bool) -> None:
    page.evaluate(
        """(enabled) => htmx.ajax(
          'POST',
          `${window.houndarrClientHelpers?.basePath || ''}/settings/changelog/preferences`,
          { values: enabled ? { enabled: 'on' } : {}, swap: 'none' },
        )""",
        enabled,
    )


@pytest.mark.integration
def test_whats_new_clicked_before_the_page_check_still_opens(
    logged_in_page: Page, houndarr_url: str
) -> None:
    """A What's new click whose answer lands after the delayed popup check
    has run opens the dialog (#979)."""
    page = logged_in_page
    _wait_for_load_triggers(page)
    page.add_init_script(_DEFER_PAGE_CHECK)
    opens = _hold_requests(page, _FORCED_POPUP, restore=False)
    try:
        page.goto(f"{houndarr_url}/settings")
        _open_admin_dropdown(page)
        _click_whats_new(page)
        opened = _wait_for_held(page, opens)
        page.wait_for_function("() => typeof window.__runPageCheck === 'function'")
        page.evaluate("() => window.__runPageCheck()")
        page.wait_for_function("() => !document.querySelector('#changelog-slot.htmx-request')")
        _release(opened)
        expect(page.locator("dialog#changelog-modal:modal")).to_have_count(1)
    finally:
        page.unroute(_FORCED_POPUP)


@pytest.mark.integration
def test_whats_new_clicked_during_the_page_check_still_opens(
    logged_in_page: Page, houndarr_url: str
) -> None:
    """A What's new click made while the delayed popup check is on its way
    opens the dialog whichever answer comes back first."""
    page = logged_in_page
    _wait_for_load_triggers(page)
    checks = _hold_requests(page, _PAGE_CHECK, restore=False)
    opens = _hold_requests(page, _FORCED_POPUP, restore=False)
    try:
        page.goto(f"{houndarr_url}/settings")
        check = _wait_for_held(page, checks)
        _open_admin_dropdown(page)
        _click_whats_new(page)
        opened = _wait_for_held(page, opens)
        _release(check)
        page.wait_for_function("() => !document.querySelector('#changelog-slot.htmx-request')")
        _release(opened)
        expect(page.locator("dialog#changelog-modal:modal")).to_have_count(1)
    finally:
        page.unroute(_PAGE_CHECK)
        page.unroute(_FORCED_POPUP)


@pytest.mark.integration
def test_whats_new_opens_after_its_dialog_was_held_back(logged_in_page: Page) -> None:
    """What's new still works after its dialog arrived while another dialog
    was open and so never opened."""
    page = logged_in_page
    _nav_to(page, "Settings", "settings")
    opens = _hold_requests(page, _FORCED_POPUP, restore=False)
    try:
        _open_admin_dropdown(page)
        _click_whats_new(page)
        opened = _wait_for_held(page, opens)
        # Not _open_add_instance_dialog: the held click keeps htmx from going idle.
        page.get_by_role("button", name=re.compile(r"add\s*instance", re.I)).first.click()
        expect(page.locator('form[data-form-mode="add"]')).to_be_visible()
        expect(page.locator("dialog#add-instance-modal:modal")).to_have_count(1)
        with page.expect_response(_FORCED_POPUP):
            _release(opened)
        _wait_for_htmx_idle(page)
        expect(page.locator("dialog#changelog-modal:modal")).to_have_count(0)
        _close_instance_dialog(page)
    finally:
        page.unroute(_FORCED_POPUP)

    _click_whats_new(page)
    expect(page.locator("dialog#changelog-modal:modal")).to_have_count(1)


@pytest.mark.integration
def test_auto_check_switch_answer_lands_after_the_status_row_load(
    logged_in_page: Page, houndarr_url: str
) -> None:
    """The release check row follows the auto-check switch when the switch's
    answer lands after the row's delayed first load."""
    page = logged_in_page
    _wait_for_load_triggers(page)
    loads = _hold_requests(page, _STATUS_ROW_LOAD, restore=False)
    flips = _hold_requests(page, _AUTO_CHECK_SWITCH, restore=False)
    try:
        page.goto(f"{houndarr_url}/settings")
        load = _wait_for_held(page, loads)
        _open_admin_dropdown(page)
        _flip_switch(page, "Automatically check for new releases")
        flip = _wait_for_held(page, flips)
        _release(load)
        expect(page.locator("#update-check-status button")).to_have_count(1)
        # A stand-in answer: the real one would turn the release check on for the whole suite.
        flip.fulfill(status=200, content_type="text/html", body=_status_row("switch"))
        expect(page.locator('#update-check-status[data-e2e="switch"]')).to_have_count(1)
        expect(page.locator("#update-check-status")).to_have_count(1)
    finally:
        page.unroute(_STATUS_ROW_LOAD)
        page.unroute(_AUTO_CHECK_SWITCH)


@pytest.mark.integration
def test_check_now_result_lands_after_a_switch_flip(logged_in_page: Page) -> None:
    """A Check now result that lands after the auto-check switch re-rendered
    the row still shows."""
    page = logged_in_page
    _nav_to(page, "Settings", "settings")
    # Stand-in answers: the real ones would call GitHub and change the suite's settings.
    page.route(
        _AUTO_CHECK_SWITCH,
        lambda route: route.fulfill(
            status=200, content_type="text/html", body=_status_row("switch")
        ),
    )
    checks = _hold_requests(page, _CHECK_NOW, restore=False)
    try:
        _open_admin_dropdown(page)
        page.locator('#update-check-status button[hx-post$="/update-check/refresh"]').click()
        check = _wait_for_held(page, checks)
        _flip_switch(page, "Automatically check for new releases")
        expect(page.locator('#update-check-status[data-e2e="switch"]')).to_have_count(1)
        check.fulfill(status=200, content_type="text/html", body=_status_row("check"))
        expect(page.locator('#update-check-status[data-e2e="check"]')).to_have_count(1)
        expect(page.locator("#update-check-status")).to_have_count(1)
    finally:
        page.unroute(_AUTO_CHECK_SWITCH)
        page.unroute(_CHECK_NOW)


def _hold_closed_edit_save(page: Page, mock_sonarr_url: str, name: str) -> tuple[Locator, Route]:
    """Rename instance *name* in its Edit dialog, hold the save and close the dialog."""
    edit_form = _add_instance_and_open_edit(page, mock_sonarr_url, name)
    row = _row_by_id(page, name)
    _test_connection_and_wait_for_success(
        page, edit_form, edit_form.locator("button[data-test-connection-btn]")
    )
    edit_form.locator('input[name="name"]').fill(f"{name} renamed")
    saves = _hold_requests(page, _EDIT_SAVE, restore=False, method="POST")
    _submit_form(edit_form)
    save = _wait_for_held(page, saves)
    _close_instance_dialog(page)
    return row, save


@pytest.mark.integration
def test_closed_edit_save_lands_after_a_row_toggle(
    logged_in_page: Page, houndarr_url: str, mock_sonarr_url: str
) -> None:
    """An Edit save that lands after its row was toggled still shows the new name."""
    page = logged_in_page
    name = f"E2E Late edit {uuid.uuid4().hex[:8]}"
    page.goto(f"{houndarr_url}/settings")
    try:
        row, save = _hold_closed_edit_save(page, mock_sonarr_url, name)
        toggle = row.locator(_TOGGLE_BUTTON)
        toggle.click()
        expect(toggle).to_have_text(re.compile(r"Enable"))
        _wait_for_htmx_idle(page)
        _release(save)
        expect(row.locator('[data-col="name"]')).to_have_text(f"{name} renamed")
        expect(toggle).to_have_text(re.compile(r"Enable"))
    finally:
        page.unroute(_EDIT_SAVE)


@pytest.mark.integration
def test_delete_confirmed_after_its_row_refreshed_still_deletes(
    logged_in_page: Page, houndarr_url: str, mock_sonarr_url: str
) -> None:
    """Confirming Delete after a late save re-rendered the row under the
    confirm dialog still deletes the instance."""
    page = logged_in_page
    name = f"E2E Late delete {uuid.uuid4().hex[:8]}"
    page.goto(f"{houndarr_url}/settings")
    try:
        row, save = _hold_closed_edit_save(page, mock_sonarr_url, name)
        row.locator("button[hx-delete]").click()
        expect(page.locator("#confirm-dialog")).to_be_visible()
        _release(save)
        expect(row.locator('[data-col="name"]')).to_have_text(f"{name} renamed")
    finally:
        page.unroute(_EDIT_SAVE)

    page.locator("#confirm-go").click()
    expect(row).to_have_count(0)
    page.reload()
    expect(page.locator('#app-content [data-page-key="settings"]')).to_have_count(1)
    expect(page.locator("#instance-tbody tr").filter(has_text=name)).to_have_count(0)


@pytest.mark.integration
def test_edit_save_after_a_closed_add_refreshed_the_table_closes_its_dialog(
    logged_in_page: Page, houndarr_url: str, mock_sonarr_url: str
) -> None:
    """An Edit save that lands after a closed Add re-rendered the whole table
    closes its dialog and renames its row."""
    page = logged_in_page
    suffix = uuid.uuid4().hex[:8]
    first = f"E2E Stuck {suffix}"
    second = f"E2E Stuck add {suffix}"
    page.goto(f"{houndarr_url}/settings")
    _submit_form(_open_tested_add_form(page, mock_sonarr_url, first))
    expect(page.locator("#instance-tbody tr").filter(has_text=first)).to_have_count(1)
    _wait_for_htmx_idle(page)
    row = _row_by_id(page, first)

    add_form = _open_tested_add_form(page, mock_sonarr_url, second)
    adds = _hold_requests(page, _ADD_SAVE, restore=False, method="POST")
    edits = _hold_requests(page, _EDIT_SAVE, restore=False, method="POST")
    try:
        _submit_form(add_form)
        add = _wait_for_held(page, adds)
        _close_instance_dialog(page)

        edit_form = _open_edit(page, row)
        _test_connection_and_wait_for_success(
            page, edit_form, edit_form.locator("button[data-test-connection-btn]")
        )
        edit_form.locator('input[name="name"]').fill(f"{first} renamed")
        _submit_form(edit_form)
        edit = _wait_for_held(page, edits)

        _release(add)
        expect(page.locator("#instance-tbody")).to_contain_text(second)
        _release(edit)
        expect(row.locator('[data-col="name"]')).to_have_text(f"{first} renamed")
        expect(page.locator("dialog#add-instance-modal[open]")).to_have_count(0)
    finally:
        page.unroute(_ADD_SAVE)
        page.unroute(_EDIT_SAVE)


@pytest.mark.integration
def test_add_save_that_lands_after_settings_reopened_shows(
    logged_in_page: Page, mock_sonarr_url: str
) -> None:
    """A closed Add that lands after leaving Settings and coming back shows its row."""
    page = logged_in_page
    name = f"E2E Late add {uuid.uuid4().hex[:8]}"
    _nav_to(page, "Settings", "settings")
    add_form = _open_tested_add_form(page, mock_sonarr_url, name)
    adds = _hold_requests(page, _ADD_SAVE, restore=False, method="POST")
    try:
        _submit_form(add_form)
        add = _wait_for_held(page, adds)
        _close_instance_dialog(page)
        _nav_to(page, "Dashboard", "dashboard")
        _nav_to(page, "Settings", "settings")
        expect(page.locator("#instance-tbody")).not_to_contain_text(name)
        _release(add)
        expect(page.locator("#instance-tbody")).to_contain_text(name)
    finally:
        page.unroute(_ADD_SAVE)


def _hold_row_action_past_a_reset(
    page: Page,
    houndarr_url: str,
    mock_sonarr_url: str,
    name: str,
    *,
    button: str = _TOGGLE_BUTTON,
    pattern: re.Pattern[str] = _TOGGLE,
    disable_first: bool = False,
) -> tuple[Locator, Route]:
    """Click *button* on a new instance *name*'s row, hold its request to *pattern*, and let
    an Admin reset redraw the row. With *disable_first*, the instance is disabled first."""
    page.goto(f"{houndarr_url}/settings")
    _submit_form(_open_tested_add_form(page, mock_sonarr_url, name))
    expect(page.locator("#instance-tbody tr").filter(has_text=name)).to_have_count(1)
    _wait_for_htmx_idle(page)
    row = _row_by_id(page, name)
    if disable_first:
        row.locator(_TOGGLE_BUTTON).click()
        expect(row.locator(_TOGGLE_BUTTON)).to_have_text("Enable")
        _wait_for_htmx_idle(page)
    held = _hold_requests(page, pattern, restore=False)
    row.locator(button).click()
    request = _wait_for_held(page, held)
    _open_admin_dropdown(page)
    page.locator('button[data-confirm-reset="instances"]').click()
    page.locator("#confirm-go").click()
    expect(page.locator("#admin-flash")).to_contain_text("Policy settings reset")
    return row, request


# Counts writes to any toast's label from here on, so a toast that a second one replaced shows.
_COUNT_TOAST_WRITES = """() => {
  window.__toastWrites = 0;
  new MutationObserver((records) => {
    window.__toastWrites += records.filter(
      (r) => r.target.classList?.contains('toast__label')).length;
  }).observe(document.body, { childList: true, subtree: true });
}"""


def _toast_writes(page: Page) -> int:
    return page.evaluate("() => window.__toastWrites")


@pytest.mark.integration
@pytest.mark.parametrize("failure", ["server-error", "unreachable"])
def test_toggle_failure_after_its_row_was_replaced_says_so(
    logged_in_page: Page, houndarr_url: str, mock_sonarr_url: str, console_guard, failure: str
) -> None:
    """A failed Enable/Disable whose row an Admin reset re-rendered meanwhile still toasts."""
    for p in [*_EXPECTED_500_CONSOLE_NOISE, r"net::ERR_FAILED"]:
        console_guard.allow(p)
    page = logged_in_page
    name = f"E2E Toggle fail {uuid.uuid4().hex[:8]}"
    try:
        _, toggle = _hold_row_action_past_a_reset(page, houndarr_url, mock_sonarr_url, name)
        if failure == "server-error":
            toggle.fulfill(status=500, body="")
            message = "Request failed (HTTP 500). Reload the page and try again."
        else:
            toggle.abort("failed")
            message = "Could not reach Houndarr. Check that it is running, then try again."
        expect(page.locator("#toast .toast__label")).to_have_text(message)
    finally:
        page.unroute(_TOGGLE)


@pytest.mark.integration
@pytest.mark.parametrize("action", ["Disable", "Enable"])
def test_toggle_after_its_row_was_replaced_lands_without_a_toast(
    logged_in_page: Page, houndarr_url: str, mock_sonarr_url: str, action: str
) -> None:
    """A Disable or Enable that succeeds after an Admin reset redrew its row updates the new
    row quietly."""
    page = logged_in_page
    name = f"E2E Toggle late {uuid.uuid4().hex[:8]}"
    try:
        row, toggle = _hold_row_action_past_a_reset(
            page, houndarr_url, mock_sonarr_url, name, disable_first=action == "Enable"
        )
        page.evaluate(_COUNT_TOAST_WRITES)
        _release(toggle)
        expect(row.locator(_TOGGLE_BUTTON)).to_have_text(
            "Disable" if action == "Enable" else "Enable"
        )
        _wait_for_htmx_idle(page)
        assert _toast_writes(page) == 0
    finally:
        page.unroute(_TOGGLE)


@pytest.mark.integration
@pytest.mark.parametrize("failure", ["server-error", "unreachable"])
def test_edit_that_fails_to_load_after_its_row_was_replaced_says_so(
    logged_in_page: Page, houndarr_url: str, mock_sonarr_url: str, console_guard, failure: str
) -> None:
    """An Edit form that fails to load after an Admin reset redrew its row still toasts, and
    no dialog opens."""
    for p in [*_EXPECTED_500_CONSOLE_NOISE, r"net::ERR_FAILED"]:
        console_guard.allow(p)
    page = logged_in_page
    name = f"E2E Edit fail {uuid.uuid4().hex[:8]}"
    try:
        _, load = _hold_row_action_past_a_reset(
            page,
            houndarr_url,
            mock_sonarr_url,
            name,
            button=_EDIT_BUTTON,
            pattern=_EDIT_LOAD,
        )
        if failure == "server-error":
            load.fulfill(status=500, body="")
            message = "Request failed (HTTP 500). Reload the page and try again."
        else:
            load.abort("failed")
            message = "Could not reach Houndarr. Check that it is running, then try again."
        expect(page.locator("#toast .toast__label")).to_have_text(message)
        expect(page.locator("dialog#add-instance-modal[open]")).to_have_count(0)
    finally:
        page.unroute(_EDIT_LOAD)


@pytest.mark.integration
def test_check_now_that_cannot_reach_houndarr_after_a_switch_flip_says_so(
    logged_in_page: Page, console_guard
) -> None:
    """A Check now that fails to send after the auto-check switch redrew its row still toasts."""
    console_guard.allow(r"net::ERR_FAILED")
    page = logged_in_page
    _nav_to(page, "Settings", "settings")
    # Stand-in answer: the real one would change the suite's settings.
    page.route(
        _AUTO_CHECK_SWITCH,
        lambda route: route.fulfill(
            status=200, content_type="text/html", body=_status_row("switch")
        ),
    )
    checks = _hold_requests(page, _CHECK_NOW, restore=False)
    try:
        _open_admin_dropdown(page)
        page.locator('#update-check-status button[hx-post$="/update-check/refresh"]').click()
        check = _wait_for_held(page, checks)
        _flip_switch(page, "Automatically check for new releases")
        expect(page.locator('#update-check-status[data-e2e="switch"]')).to_have_count(1)
        check.abort("failed")
        expect(page.locator("#toast .toast__label")).to_have_text(
            "Could not reach Houndarr. Check that it is running, then try again."
        )
    finally:
        page.unroute(_AUTO_CHECK_SWITCH)
        page.unroute(_CHECK_NOW)


@pytest.mark.integration
@pytest.mark.parametrize("left", [True, False], ids=["left-settings", "on-settings"])
def test_closed_save_answered_with_a_server_error_toasts_once(
    logged_in_page: Page, mock_sonarr_url: str, console_guard, left: bool
) -> None:
    """While Settings shows, app.js toasts the failed save; once it is gone, settings.js does."""
    for p in _EXPECTED_500_CONSOLE_NOISE:
        console_guard.allow(p)
    page = logged_in_page
    name = f"E2E Save 500 {uuid.uuid4().hex[:8]}"
    _nav_to(page, "Settings", "settings")
    form = _open_tested_add_form(page, mock_sonarr_url, name)
    saves = _hold_requests(page, _ADD_SAVE, restore=False, method="POST")
    try:
        _submit_form(form)
        save = _wait_for_held(page, saves)
        _close_instance_dialog(page)
        if left:
            _nav_to(page, "Dashboard", "dashboard")
        page.evaluate(_COUNT_TOAST_WRITES)
        save.fulfill(status=500, body="")
        # A 500 can follow a save that went through, so the toast cannot say it was not added.
        message = (
            f"Could not confirm {name} was added (HTTP 500). Reload the page to check."
            if left
            else "Request failed (HTTP 500). Reload the page and try again."
        )
        expect(page.locator("#toast .toast__label")).to_have_text(message)
        assert _toast_writes(page) == 1
    finally:
        page.unroute(_ADD_SAVE)


@pytest.mark.integration
@pytest.mark.parametrize("mode", ["add", "edit"])
def test_refused_save_from_a_closed_dialog_says_why(
    logged_in_page: Page, houndarr_url: str, mock_sonarr_url: str, console_guard, mode: str
) -> None:
    """A save refused after its dialog was closed shows the reason in a toast."""
    for p in _EXPECTED_422_CONSOLE_NOISE:
        console_guard.allow(p)
    page = logged_in_page
    name = f"E2E Refused {mode} {uuid.uuid4().hex[:8]}"
    page.goto(f"{houndarr_url}/settings")
    if mode == "add":
        form = _open_tested_add_form(page, mock_sonarr_url, name)
        form.locator('input[name="cooldown_days"]').fill("99999")
        pattern = _ADD_SAVE
        message = f"Could not add {name}: Cooldown (days) must be 3650 or less."
    else:
        form = _add_instance_and_open_edit(page, mock_sonarr_url, name)
        pattern = _EDIT_SAVE
        message = f"Could not save {name}: Test connection successfully before saving changes."
    saves = _hold_requests(page, pattern, restore=False, method="POST")
    try:
        _submit_form(form)
        save = _wait_for_held(page, saves)
        _close_instance_dialog(page)
        _release(save)
        expect(page.locator("#toast")).to_be_visible()
        expect(page.locator("#toast")).to_contain_text(message)
    finally:
        page.unroute(pattern)


@pytest.mark.integration
def test_refused_save_from_a_closed_dialog_leaves_the_newer_dialog_alone(
    logged_in_page: Page, houndarr_url: str, mock_sonarr_url: str, console_guard
) -> None:
    """The refusal for a closed Edit dialog shows as a toast over the dialog
    opened since, which keeps its own state."""
    for p in _EXPECTED_422_CONSOLE_NOISE:
        console_guard.allow(p)
    page = logged_in_page
    name = f"E2E Newer {uuid.uuid4().hex[:8]}"
    page.goto(f"{houndarr_url}/settings")
    form = _add_instance_and_open_edit(page, mock_sonarr_url, name)
    saves = _hold_requests(page, _EDIT_SAVE, restore=False, method="POST")
    try:
        _submit_form(form)
        save = _wait_for_held(page, saves)
        _close_instance_dialog(page)

        newer = _open_edit(page, page.locator("#instance-tbody tr").filter(has_text=name))
        _test_connection_and_wait_for_success(
            page, newer, newer.locator("button[data-test-connection-btn]")
        )
        newer.locator('input[name="name"]').fill("Typed later")
        _release(save)

        expect(page.locator("#add-instance-modal > .toast")).to_contain_text(
            f"Could not save {name}: Test connection successfully before saving changes."
        )
        expect(page.locator("#instance-connection-status")).to_contain_text("Connected to")
        expect(newer.locator("#instance-submit-btn")).to_be_enabled()
        expect(newer.locator('input[name="name"]')).to_have_value("Typed later")
        expect(page.locator("dialog#add-instance-modal[open]")).to_have_count(1)
    finally:
        page.unroute(_EDIT_SAVE)


@pytest.mark.integration
def test_save_for_an_instance_deleted_after_its_dialog_closed_says_so(
    logged_in_page: Page, houndarr_url: str, mock_sonarr_url: str, console_guard
) -> None:
    for p in _EXPECTED_422_CONSOLE_NOISE:
        console_guard.allow(p)
    page = logged_in_page
    name = f"E2E Gone {uuid.uuid4().hex[:8]}"
    page.goto(f"{houndarr_url}/settings")
    try:
        row, save = _hold_closed_edit_save(page, mock_sonarr_url, name)
        row.locator("button[hx-delete]").click()
        page.locator("#confirm-go").click()
        expect(row).to_have_count(0)
        _release(save)
        expect(page.locator("#toast")).to_contain_text(
            f"Could not save {name}: Instance not found."
        )
    finally:
        page.unroute(_EDIT_SAVE)


@pytest.mark.integration
def test_refused_save_after_leaving_settings_says_why(
    logged_in_page: Page, houndarr_url: str, mock_sonarr_url: str, console_guard
) -> None:
    """A refusal that lands after the dialog's help link replaced Settings still shows."""
    for p in _EXPECTED_422_CONSOLE_NOISE:
        console_guard.allow(p)
    page = logged_in_page
    name = f"E2E Left {uuid.uuid4().hex[:8]}"
    page.goto(f"{houndarr_url}/settings")
    form = _add_instance_and_open_edit(page, mock_sonarr_url, name)
    saves = _hold_requests(page, _EDIT_SAVE, restore=False, method="POST")
    try:
        _submit_form(form)
        save = _wait_for_held(page, saves)
        page.locator("#add-instance-modal").get_by_role(
            "link", name="What do these settings mean?"
        ).click()
        expect(page.locator('#app-content [data-page-key="settings-help"]')).to_have_count(1)
        _release(save)
        expect(page.locator("#toast")).to_contain_text(
            f"Could not save {name}: Test connection successfully before saving changes."
        )
    finally:
        page.unroute(_EDIT_SAVE)


@pytest.mark.integration
def test_closed_save_that_cannot_reach_houndarr_says_so(
    logged_in_page: Page, houndarr_url: str, mock_sonarr_url: str, console_guard
) -> None:
    console_guard.allow(r"net::ERR_FAILED")
    page = logged_in_page
    name = f"E2E Offline {uuid.uuid4().hex[:8]}"
    page.goto(f"{houndarr_url}/settings")
    form = _open_tested_add_form(page, mock_sonarr_url, name)
    saves = _hold_requests(page, _ADD_SAVE, restore=False, method="POST")
    try:
        _submit_form(form)
        save = _wait_for_held(page, saves)
        _close_instance_dialog(page)
        save.abort("failed")
        expect(page.locator("#toast .toast__label")).to_have_text(
            f"Could not reach Houndarr to confirm {name} was added. "
            "Check that it is running, then reload the page."
        )
    finally:
        page.unroute(_ADD_SAVE)


@pytest.mark.integration
@pytest.mark.parametrize("closed", [False, True], ids=["open", "closed"])
def test_save_the_server_cannot_read_says_so(
    logged_in_page: Page, houndarr_url: str, mock_sonarr_url: str, console_guard, closed: bool
) -> None:
    """A save the server cannot parse is reported, and never closes its dialog
    as if it had worked."""
    for p in _EXPECTED_422_CONSOLE_NOISE:
        console_guard.allow(p)
    page = logged_in_page
    name = f"E2E Unreadable {uuid.uuid4().hex[:8]}"
    page.goto(f"{houndarr_url}/settings")
    form = _open_tested_add_form(page, mock_sonarr_url, name)
    saves = _hold_requests(page, _ADD_SAVE, restore=False, method="POST")
    message = f"Could not add {name}: Request failed (HTTP 422)"
    try:
        _submit_form(form)
        save = _wait_for_held(page, saves)
        if closed:
            _close_instance_dialog(page)
        body = re.sub(r"(^|&)batch_size=\d+", r"\1batch_size=abc", save.request.post_data or "")
        save.fulfill(response=save.fetch(post_data=body))
        if closed:
            expect(page.locator("#toast")).to_contain_text(message)
        else:
            expect(page.locator("#add-instance-modal > .toast")).to_contain_text(message)
            _wait_for_htmx_idle(page)
            page.wait_for_timeout(500)  # past the dialog's 160 ms close animation
            expect(page.locator("dialog#add-instance-modal[open]")).to_have_count(1)
            expect(form.locator("#instance-submit-btn")).to_be_enabled()
    finally:
        page.unroute(_ADD_SAVE)
    expect(page.locator("#instance-tbody tr").filter(has_text=name)).to_have_count(0)


def _fail_save(route: Route, failure: str) -> None:
    if failure == "unreadable":
        body = re.sub(r"(^|&)batch_size=\d+", r"\1batch_size=abc", route.request.post_data or "")
        route.fulfill(response=route.fetch(post_data=body))
    elif failure == "server-error":
        route.fulfill(status=500, body="")
    else:
        route.abort("failed")


def _fail_a_save_in_the_dialog(
    page: Page, houndarr_url: str, mock_sonarr_url: str, mode: str, failure: str
) -> Locator:
    """Open the instance dialog in *mode*, let its first save fail with *failure*, and wait
    for the failure toast inside the still-open dialog."""
    name = f"E2E Retry {mode} {uuid.uuid4().hex[:8]}"
    page.goto(f"{houndarr_url}/settings")
    if mode == "add":
        form = _open_tested_add_form(page, mock_sonarr_url, name)
        pattern = _ADD_SAVE
    else:
        form = _add_instance_and_open_edit(page, mock_sonarr_url, name)
        _test_connection_and_wait_for_success(
            page, form, form.locator("button[data-test-connection-btn]")
        )
        pattern = _EDIT_SAVE
    saves = _hold_requests(page, pattern, restore=False, method="POST")
    page.evaluate(_TRACK_TOAST_TIMING)
    try:
        _submit_form(form)
        _fail_save(_wait_for_held(page, saves), failure)
        expect(page.locator("#add-instance-modal > .toast")).to_be_visible()
    finally:
        page.unroute(pattern)
    expect(page.locator("dialog#add-instance-modal[open]")).to_have_count(1)
    return form


@pytest.mark.integration
@pytest.mark.parametrize("failure", ["unreadable", "server-error", "unreachable"])
@pytest.mark.parametrize("mode", ["add", "edit"])
def test_retry_that_saves_drops_the_failure_toast(
    logged_in_page: Page,
    houndarr_url: str,
    mock_sonarr_url: str,
    console_guard,
    mode: str,
    failure: str,
) -> None:
    """A save retried while its failure toast still shows closes the dialog without handing
    that toast to the page, which would say the save failed right after it went through."""
    for p in [*_EXPECTED_422_CONSOLE_NOISE, *_EXPECTED_500_CONSOLE_NOISE, r"net::ERR_FAILED"]:
        console_guard.allow(p)
    page = logged_in_page
    form = _fail_a_save_in_the_dialog(page, houndarr_url, mock_sonarr_url, mode, failure)
    expect(form.locator("#instance-submit-btn")).to_be_enabled()
    _retry_while_the_failure_toast_shows(page, form)


# Notes when a toast label was last written and when the instance dialog closed: without the
# fix a close hands over only a toast still showing, so a close after it ended proves nothing.
_TRACK_TOAST_TIMING = """() => {
  window.__toastShownAt = null;
  window.__dialogClosedAt = null;
  new MutationObserver((records) => {
    if (records.some((r) => r.target.classList?.contains('toast__label'))) {
      window.__toastShownAt = performance.now();
    }
  }).observe(document.body, { childList: true, subtree: true });
  document.addEventListener('close', (evt) => {
    if (evt.target.id === 'add-instance-modal') window.__dialogClosedAt = performance.now();
  }, true);
}"""


def _toast_visible_ms(message: str) -> int:
    # app.js: max(TOAST_VISIBLE_MS, length * TOAST_MS_PER_CHAR), capped at TOAST_MAX_VISIBLE_MS.
    return min(8000, max(2400, len(message) * 50))


def _close_while_the_failure_toast_shows(page: Page, close_dialog: Callable[[], None]) -> None:
    """Close the instance dialog through *close_dialog* and check its failure toast was still
    showing at the close, so a close that hands nothing over proves something. Counts toast
    writes from here. Needs _TRACK_TOAST_TIMING before the failure."""
    shown_at = page.evaluate("() => window.__toastShownAt")
    message = page.locator("#add-instance-modal > .toast .toast__label").text_content() or ""
    page.evaluate(_COUNT_TOAST_WRITES)
    close_dialog()
    expect(page.locator("dialog#add-instance-modal[open]")).to_have_count(0)
    # The close event, where a hand-over happens, is queued after the open attribute goes.
    closed_after = page.wait_for_function("() => window.__dialogClosedAt").json_value() - shown_at
    assert closed_after < _toast_visible_ms(message), (
        f"the dialog closed {closed_after:.0f} ms after its failure toast, once it had ended"
    )


def _retry_while_the_failure_toast_shows(page: Page, form: Locator) -> None:
    """Save again while the dialog's failure toast still shows, and check the dialog that the
    save closes hands no toast to the page."""
    _close_while_the_failure_toast_shows(page, lambda: _submit_form(form))
    _wait_for_htmx_idle(page)
    assert _toast_writes(page) == 0
    expect(page.locator("#toast")).to_be_hidden()


@pytest.mark.integration
def test_save_after_a_failed_test_connection_drops_its_toast(
    logged_in_page: Page, houndarr_url: str, mock_sonarr_url: str, console_guard
) -> None:
    """A failed Test Connection's toast is not handed to the page when a later test and save
    close the dialog."""
    for p in _EXPECTED_500_CONSOLE_NOISE:
        console_guard.allow(p)
    page = logged_in_page
    page.goto(f"{houndarr_url}/settings")
    page.evaluate(_TRACK_TOAST_TIMING)
    pattern = re.compile(r"/settings/instances/test-connection$")
    page.route(pattern, lambda route: route.fulfill(status=500, body="Internal Server Error"))
    try:
        _fail_test_connection_in_add_modal(page, mock_sonarr_url)
    finally:
        page.unroute(pattern)
    form = page.locator('form[data-form-mode="add"]')
    _test_connection_and_wait_for_success(
        page, form, form.locator("button[data-test-connection-btn]")
    )
    _retry_while_the_failure_toast_shows(page, form)


@pytest.mark.integration
@pytest.mark.parametrize("close", ["close-button", "cancel", "escape"])
def test_closing_the_dialog_hands_its_failure_toast_over_once(
    logged_in_page: Page, houndarr_url: str, mock_sonarr_url: str, console_guard, close: str
) -> None:
    """Closing the instance dialog yourself while a save's failure toast shows moves that
    toast to the page, once."""
    for p in _EXPECTED_500_CONSOLE_NOISE:
        console_guard.allow(p)
    page = logged_in_page
    form = _fail_a_save_in_the_dialog(page, houndarr_url, mock_sonarr_url, "add", "server-error")
    page.evaluate(_COUNT_TOAST_WRITES)
    if close == "close-button":
        _close_instance_dialog(page)
    elif close == "cancel":
        form.locator('[data-close-add-instance-modal="true"]').click()
    else:
        page.keyboard.press("Escape")
    expect(page.locator("dialog#add-instance-modal[open]")).to_have_count(0)
    expect(page.locator("#toast .toast__label")).to_have_text(
        "Request failed (HTTP 500). Reload the page and try again."
    )
    assert _toast_writes(page) == 1


def _hold_a_retry_after_a_failed_save(
    page: Page, houndarr_url: str, mock_sonarr_url: str
) -> tuple[Locator, Route]:
    """Fail an Add save with a 500, then retry it and hold the retry."""
    form = _fail_a_save_in_the_dialog(page, houndarr_url, mock_sonarr_url, "add", "server-error")
    expect(form.locator("#instance-submit-btn")).to_be_enabled()
    retries = _hold_requests(page, _ADD_SAVE, restore=False, method="POST")
    _submit_form(form)
    return form, _wait_for_held(page, retries)


@pytest.mark.integration
def test_closing_the_dialog_while_a_retry_runs_drops_the_old_failure(
    logged_in_page: Page, houndarr_url: str, mock_sonarr_url: str, console_guard
) -> None:
    """Escape while a retry is still saving drops the earlier failure toast: the retry reports
    its own outcome, and here it saves."""
    for p in _EXPECTED_500_CONSOLE_NOISE:
        console_guard.allow(p)
    page = logged_in_page
    try:
        form, retry = _hold_a_retry_after_a_failed_save(page, houndarr_url, mock_sonarr_url)
        name = form.locator('input[name="name"]').input_value()
        _close_while_the_failure_toast_shows(page, lambda: page.keyboard.press("Escape"))
        _release(retry)
        expect(page.locator("#instance-tbody tr").filter(has_text=name)).to_have_count(1)
        _wait_for_htmx_idle(page)
        assert _toast_writes(page) == 0
    finally:
        page.unroute(_ADD_SAVE)


@pytest.mark.integration
@pytest.mark.parametrize("close", ["cancel", "escape"])
def test_closing_after_a_refused_retry_hands_the_failure_over(
    logged_in_page: Page, houndarr_url: str, mock_sonarr_url: str, console_guard, close: str
) -> None:
    """A retry refused with a reason ends the save, so closing the dialog afterwards hands the
    earlier failure toast to the page, once."""
    for p in [*_EXPECTED_500_CONSOLE_NOISE, *_EXPECTED_422_CONSOLE_NOISE]:
        console_guard.allow(p)
    page = logged_in_page
    form = _fail_a_save_in_the_dialog(page, houndarr_url, mock_sonarr_url, "add", "server-error")
    expect(form.locator("#instance-submit-btn")).to_be_enabled()
    form.locator('input[name="cooldown_days"]').fill("99999")
    _submit_form(form)
    expect(page.locator("#instance-connection-status")).to_contain_text(
        "Cooldown (days) must be 3650 or less."
    )
    cancel = form.locator('[data-close-add-instance-modal="true"]')
    _close_while_the_failure_toast_shows(
        page, cancel.click if close == "cancel" else lambda: page.keyboard.press("Escape")
    )
    expect(page.locator("#toast .toast__label")).to_have_text(
        "Request failed (HTTP 500). Reload the page and try again."
    )
    assert _toast_writes(page) == 1


@pytest.mark.integration
@pytest.mark.parametrize("when", ["while-saving", "while-closing"])
def test_a_newer_toast_outlives_the_save_that_closes_the_dialog(
    logged_in_page: Page, houndarr_url: str, mock_sonarr_url: str, console_guard, when: str
) -> None:
    """A toast shown after the retry was sent, while it saves or while the dialog closes,
    is about something else, so the dialog hands it to the page."""
    for p in _EXPECTED_500_CONSOLE_NOISE:
        console_guard.allow(p)
    page = logged_in_page
    message = "Something else failed."
    try:
        _, retry = _hold_a_retry_after_a_failed_save(page, houndarr_url, mock_sonarr_url)
        if when == "while-saving":
            page.evaluate("(m) => window.houndarrShowToast(m)", message)
        else:
            page.evaluate(
                """(m) => document.body.addEventListener('htmx:afterSwap', () => {
                    setTimeout(() => window.houndarrShowToast(m), 20);
                }, { once: true })""",
                message,
            )
        _release(retry)
        expect(page.locator("dialog#add-instance-modal[open]")).to_have_count(0)
        expect(page.locator("#toast .toast__label")).to_have_text(message)
    finally:
        page.unroute(_ADD_SAVE)


@pytest.mark.integration
def test_back_shows_a_save_that_landed_after_leaving_settings(
    logged_in_page: Page, mock_sonarr_url: str
) -> None:
    page = logged_in_page
    name = f"E2E Back {uuid.uuid4().hex[:8]}"
    _nav_to(page, "Settings", "settings")
    form = _open_tested_add_form(page, mock_sonarr_url, name)
    saves = _hold_requests(page, _ADD_SAVE, restore=False, method="POST")
    try:
        _submit_form(form)
        save = _wait_for_held(page, saves)
        _close_instance_dialog(page)
        _nav_to(page, "Dashboard", "dashboard")
        _expect_settings_snapshot(page, cached=True)
        _release(save)
        _expect_settings_snapshot(page, cached=False)
    finally:
        page.unroute(_ADD_SAVE)

    page.go_back()
    expect(page.locator('#app-content [data-page-key="settings"]')).to_have_count(1)
    expect(page.locator("#instance-tbody")).to_contain_text(name)


@pytest.mark.integration
def test_forward_shows_a_save_that_landed_while_back_loaded_logs(
    logged_in_page: Page, mock_sonarr_url: str
) -> None:
    page = logged_in_page
    logs = re.compile(r"/logs(\?.*)?$")
    name = f"E2E Forward {uuid.uuid4().hex[:8]}"
    _nav_to(page, "Logs", "logs")
    _nav_to(page, "Settings", "settings")
    form = _open_tested_add_form(page, mock_sonarr_url, name)
    saves = _hold_requests(page, _ADD_SAVE, restore=False, method="POST")
    restores = _hold_requests(page, logs, restore=True)
    try:
        _submit_form(form)
        save = _wait_for_held(page, saves)
        _close_instance_dialog(page)
        page.go_back()
        restore = _wait_for_held(page, restores)
        _release(save)
        expect(page.locator("#instance-tbody")).to_contain_text(name)
        _release(restore)
        expect(page.locator('#app-content [data-page-key="logs"]')).to_have_count(1)
    finally:
        page.unroute(_ADD_SAVE)
        page.unroute(logs)

    page.go_forward()
    expect(page.locator('#app-content [data-page-key="settings"]')).to_have_count(1)
    expect(page.locator("#instance-tbody")).to_contain_text(name)


@pytest.mark.integration
def test_back_shows_a_settings_change_made_on_another_page(logged_in_page: Page) -> None:
    page = logged_in_page
    switch = page.locator(_CHANGELOG_SWITCH)
    _nav_to(page, "Settings", "settings")
    was = switch.is_checked()
    try:
        _nav_to(page, "Dashboard", "dashboard")
        _expect_settings_snapshot(page, cached=True)
        _set_changelog_popups(page, not was)
        _expect_settings_snapshot(page, cached=False)
        page.go_back()
        expect(page.locator('#app-content [data-page-key="settings"]')).to_have_count(1)
        expect(switch).to_be_checked(checked=not was)
    finally:
        _set_changelog_popups(page, was)


@pytest.mark.integration
def test_back_after_a_reload_does_not_restore_an_older_settings_copy(
    logged_in_page: Page,
) -> None:
    """A Settings copy saved before a reload can predate an upgrade or a save
    the reload cut off; Back after the reload fetches the page instead."""
    page = logged_in_page
    _nav_to(page, "Settings", "settings")
    _nav_to(page, "Dashboard", "dashboard")
    page.evaluate(
        """() => {
          const cache = JSON.parse(localStorage.getItem('htmx-history-cache'));
          cache.find((e) => e.url.endsWith('/settings')).content += '<p id="older-copy"></p>';
          localStorage.setItem('htmx-history-cache', JSON.stringify(cache));
        }"""
    )
    page.reload()
    expect(page.locator('#app-content [data-page-key="dashboard"]')).to_have_count(1)
    page.go_back()
    expect(page.locator('#app-content [data-page-key="settings"]')).to_have_count(1)
    expect(page.locator("#older-copy")).to_have_count(0)


@pytest.mark.integration
def test_back_shows_an_updates_switch_flipped_before_leaving(logged_in_page: Page) -> None:
    page = logged_in_page
    switch = page.locator(_CHANGELOG_SWITCH)
    _nav_to(page, "Settings", "settings")
    was = switch.is_checked()
    try:
        _open_admin_dropdown(page)
        with page.expect_response(re.compile(r"/settings/changelog/preferences$")):
            _flip_switch(page, "Show changelog after each update")
        _nav_to(page, "Dashboard", "dashboard")
        page.go_back()
        expect(page.locator('#app-content [data-page-key="settings"]')).to_have_count(1)
        expect(switch).to_be_checked(checked=not was)
    finally:
        _set_changelog_popups(page, was)


# ---------------------------------------------------------------------------
# Signed-out pages, confirm prompts and phone layout (#1078)
# ---------------------------------------------------------------------------


def _expect_only_the_sign_in_page(page: Page, houndarr_url: str) -> None:
    page.wait_for_url(f"{houndarr_url}/login")
    expect(page.get_by_role("button", name="Sign In")).to_be_visible()
    expect(page.locator("#app-content [data-page-key]")).to_have_count(0)
    expect(page.locator(".pill-nav")).to_have_count(0)


@pytest.mark.integration
@pytest.mark.parametrize("action", ["menu link", "password change", "admin prompt"])
def test_signed_out_elsewhere_leads_to_the_sign_in_page(
    logged_in_page: Page, houndarr_url: str, console_guard, action: str
) -> None:
    """htmx put the sign-in form inside the page, or emptied the section (#1078)."""
    page = logged_in_page
    page.goto(f"{houndarr_url}/settings")
    form = _fill_a_password_change(page, console_guard)
    # Signed out, the page's own checks lead to the sign-in page too, before the click.
    _wait_for_load_triggers(page)

    page.context.clear_cookies()
    if action == "menu link":
        page.locator('.pill-nav a[data-shell-route="/logs"]').click()
    elif action == "password change":
        form.get_by_role("button", name="Update Password").click()
    else:
        page.locator('button[data-confirm-reset="logs"]').click()
        page.locator("#confirm-go").click()

    _expect_only_the_sign_in_page(page, houndarr_url)


@pytest.mark.integration
def test_run_now_signed_out_elsewhere_leads_to_the_sign_in_page(
    logged_in_page: Page, houndarr_url: str, mock_sonarr_url: str
) -> None:
    page = logged_in_page
    name = f"E2E Signed Out {uuid.uuid4().hex[:8]}"
    button = _add_instance_and_open_its_card(page, houndarr_url, mock_sonarr_url, name)

    page.context.clear_cookies()
    # The dashboard's own poll would lead there too, within 30 seconds.
    with page.expect_response(re.compile(r"/run-now$")) as answer:
        button.click()

    assert answer.value.headers["hx-redirect"] == "/login"
    _expect_only_the_sign_in_page(page, houndarr_url)


def _leave_and_come_back(page: Page) -> None:
    """Tell the page it was left and brought back, as a browser's page cache would."""
    page.evaluate(
        """() => {
          dispatchEvent(new PageTransitionEvent('pagehide', {persisted: true}));
          dispatchEvent(new PageTransitionEvent('pageshow', {persisted: true}));
        }"""
    )


@pytest.mark.integration
def test_page_left_for_the_sign_in_page_is_loaded_again_on_return(
    logged_in_page: Page, houndarr_url: str
) -> None:
    """Back brought it back as htmx had left it, dimmed (#1078)."""
    page = logged_in_page
    page.goto(f"{houndarr_url}/settings")
    _wait_for_load_triggers(page)
    page.context.clear_cookies()
    # Playwright's browsers keep no page to come back to: a 204 leaves this one in place.
    page.route("**/login", lambda route: route.fulfill(status=204))
    with page.expect_request("**/login"):
        page.locator('.pill-nav a[data-shell-route="/logs"]').click()
    expect(page.locator("#app-content")).to_have_class(re.compile("is-shell-loading"))
    page.unroute("**/login")

    _leave_and_come_back(page)

    _expect_only_the_sign_in_page(page, houndarr_url)


@pytest.mark.integration
@pytest.mark.parametrize("key", ["Tab", "Shift+Tab"])
def test_tab_stays_in_the_confirm_prompt(logged_in_page: Page, houndarr_url: str, key: str) -> None:
    """Tab went on to the page behind the prompt (#1078)."""
    page = logged_in_page
    page.goto(f"{houndarr_url}/settings")
    _open_admin_dropdown(page)
    page.locator('button[data-confirm-reset="factory"]').click()
    expect(page.locator("#confirm-phrase-input")).to_be_focused()

    for _ in range(8):
        page.keyboard.press(key)
        # Between two rounds the focus can sit on the browser's own controls, seen as <body>.
        behind = page.evaluate(
            """() => {
              const el = document.activeElement;
              return el !== document.body && !el.closest('#confirm-dialog') && el.outerHTML;
            }"""
        )
        assert not behind


@pytest.mark.integration
def test_closing_the_confirm_prompt_returns_to_its_button(
    logged_in_page: Page, houndarr_url: str
) -> None:
    page = logged_in_page
    page.goto(f"{houndarr_url}/settings")
    _open_admin_dropdown(page)
    opener = page.locator('button[data-confirm-reset="logs"]')
    opener.focus()
    page.keyboard.press("Enter")
    expect(page.locator("#confirm-go")).to_be_focused()

    page.keyboard.press("Escape")

    expect(page.locator("#confirm-dialog")).to_be_hidden()
    expect(opener).to_be_focused()


@pytest.mark.integration
def test_late_password_answer_leaves_the_confirm_prompt_alone(
    logged_in_page: Page, houndarr_url: str, console_guard
) -> None:
    """The answer moved the cursor to the page behind, so RESET was typed there (#1078)."""
    page = logged_in_page
    page.goto(f"{houndarr_url}/settings")
    form = _fill_a_password_change(page, console_guard)
    held = _hold_requests(page, re.compile(r"/settings/account/password$"), restore=False)
    form.get_by_role("button", name="Update Password").click()
    route = _wait_for_held(page, held)
    page.locator('button[data-confirm-reset="factory"]').click()
    phrase = page.locator("#confirm-phrase-input")
    expect(phrase).to_be_focused()

    _release(route)
    expect(page.locator("#admin-security .alert")).to_have_count(1)
    _wait_for_htmx_idle(page)
    page.keyboard.type("RESET")

    expect(phrase).to_have_value("RESET")
    expect(page.locator("#current-password")).to_have_value("")


@pytest.mark.integration
def test_whats_new_does_not_open_over_the_confirm_prompt(
    logged_in_page: Page, houndarr_url: str
) -> None:
    page = logged_in_page
    page.goto(f"{houndarr_url}/settings")
    _wait_for_load_triggers(page)
    _open_admin_dropdown(page)
    page.locator('button[data-confirm-reset="logs"]').click()
    expect(page.locator("#confirm-go")).to_be_focused()

    with page.expect_response(_FORCED_POPUP):
        page.evaluate(
            """() => {
              const button = [...document.querySelectorAll('#admin-updates button')]
                .find((b) => (b.getAttribute('hx-get') || '').includes('changelog/popup'));
              htmx.ajax('GET', button.getAttribute('hx-get'), {
                target: '#changelog-slot', swap: 'outerHTML',
              });
            }"""
        )
    _wait_for_htmx_idle(page)

    expect(page.locator("#changelog-modal")).to_have_count(0)
    expect(page.locator("#confirm-dialog")).to_be_visible()
    # The slot is still there for a later click.
    page.keyboard.press("Escape")
    _open_whats_new_from_settings(page)


@pytest.mark.integration
def test_a_prompt_closed_with_escape_leaves_no_action_behind(
    logged_in_page: Page, houndarr_url: str, mock_sonarr_url: str
) -> None:
    """The next prompt's button must not run what the one before it asked for."""
    page = logged_in_page
    page.goto(f"{houndarr_url}/settings")
    name = f"E2E Kept {uuid.uuid4().hex[:8]}"
    _submit_form(_open_tested_add_form(page, mock_sonarr_url, name))
    row = page.locator("#instance-tbody tr", has_text=name)
    expect(row).to_have_count(1)
    expect(page.locator("#add-instance-modal")).to_be_hidden()
    sent: list[str] = []
    page.on("request", lambda r: sent.append(f"{r.method} {r.url}"))

    row.get_by_role("button", name="Delete").click()
    expect(page.locator("#confirm-title")).to_have_text("Delete this item?")
    page.keyboard.press("Escape")
    expect(page.locator("#confirm-dialog")).to_be_hidden()
    _open_admin_dropdown(page)
    page.locator('button[data-confirm-reset="logs"]').click()
    with page.expect_response("**/settings/admin/clear-logs"):
        page.locator("#confirm-go").click()

    assert not [entry for entry in sent if entry.startswith("DELETE")]
    expect(row).to_have_count(1)


@pytest.mark.integration
@pytest.mark.parametrize("button", ["#confirm-go", "[data-dismiss-confirm][type=button]"])
def test_enter_held_down_answers_the_prompt_once(
    logged_in_page: Page, houndarr_url: str, button: str
) -> None:
    """The focus goes back to the opener, so each repeat opened and confirmed it again (#1078)."""
    page = logged_in_page
    page.goto(f"{houndarr_url}/settings")
    _wait_for_load_triggers(page)
    _open_admin_dropdown(page)
    page.locator('button[data-confirm-reset="logs"]').click()
    expect(page.locator("#confirm-go")).to_be_focused()
    sent: list[str] = []
    page.on("request", lambda r: sent.append(r.url) if r.method == "POST" else None)
    page.locator("#confirm-dialog").locator(button).focus()

    page.keyboard.down("Enter")
    expect(page.locator("#confirm-dialog")).to_be_hidden()
    for _ in range(5):
        page.wait_for_timeout(80)
        page.keyboard.down("Enter")
    page.keyboard.up("Enter")
    _wait_for_htmx_idle(page)

    expect(page.locator("#confirm-dialog")).to_be_hidden()
    assert len(sent) == (1 if button == "#confirm-go" else 0)


@pytest.mark.integration
def test_page_brought_back_shows_no_message_from_before(
    logged_in_page: Page, houndarr_url: str, mock_sonarr_url: str, console_guard
) -> None:
    """Safari fails a request as the page is left, although Houndarr took it (#1078)."""
    console_guard.allow(r"^Failed to load resource: net::ERR_FAILED$")
    page = logged_in_page
    name = f"E2E Left {uuid.uuid4().hex[:8]}"
    button = _add_instance_and_open_its_card(page, houndarr_url, mock_sonarr_url, name)
    page.route(re.compile(r"/run-now$"), lambda route: route.abort())
    button.click()
    toast = page.locator("#toast")
    expect(toast).to_contain_text("Could not reach Houndarr")

    _leave_and_come_back(page)

    # A toast hides itself after about three seconds, so waiting longer proves nothing.
    expect(toast).to_be_hidden(timeout=500)
    # The button says Running… for 700 ms at least, and only then what came of it.
    labels = button.evaluate(
        """(button) => new Promise((resolve) => {
          const seen = new Set();
          const look = setInterval(() => seen.add(button.textContent.trim()), 20);
          setTimeout(() => { clearInterval(look); resolve([...seen]); }, 900);
        })"""
    )
    assert labels == ["Run now"]


_PAST_THE_EDGE = """(selectors) => {
  const past = [];
  document.querySelectorAll(selectors).forEach((box) => {
    const edge = box.getBoundingClientRect();
    box.querySelectorAll('*').forEach((el) => {
      const r = el.getBoundingClientRect();
      if (r.width && (r.right > edge.right + 0.5 || r.left < edge.left - 0.5)) {
        past.push(`${el.tagName} ${el.textContent.trim().slice(0, 30)}`);
      }
    });
    if (edge.right > document.documentElement.clientWidth + 0.5) past.push(box.className);
  });
  return past;
}"""


_SPLIT_WORDS = """(selectors) => {
  const split = [];
  document.querySelectorAll(selectors).forEach((box) => {
    const texts = document.createTreeWalker(box, NodeFilter.SHOW_TEXT);
    const range = document.createRange();
    while (texts.nextNode()) {
      for (const word of texts.currentNode.data.matchAll(/(?<![a-z])[a-z]{2,14}(?![a-z])/gi)) {
        range.setStart(texts.currentNode, word.index);
        range.setEnd(texts.currentNode, word.index + word[0].length);
        const lines = new Set([...range.getClientRects()].map((r) => Math.round(r.top)));
        if (lines.size > 1) split.push(word[0]);
      }
    }
  });
  return split;
}"""


@pytest.mark.integration
# 188 is a 375 px wide phone at 200 percent page zoom.
@pytest.mark.parametrize("width", [375, 320, 188])
def test_admin_cards_hold_their_text_and_buttons(
    logged_in_page: Page, houndarr_url: str, console_guard, width: int
) -> None:
    """Text and buttons stuck out of the cards on phones (#1078)."""
    page = logged_in_page
    page.goto(f"{houndarr_url}/settings")
    # With a key, its card also shows two timestamps, each one long word.
    _open_api_key_reveal(page)
    page.set_viewport_size({"width": width, "height": 700})
    reveal = "#api-key-reveal-modal"
    # Without the key itself, which breaks anywhere.
    assert page.evaluate(_SPLIT_WORDS, f"{reveal} :is(h2, p, .alert, button)") == []
    assert page.evaluate(_PAST_THE_EDGE, reveal) == []
    page.goto(f"{houndarr_url}/settings")
    message = _refuse_a_password_change(page, console_guard)
    message.evaluate("e => { e.textContent = 'incomprehensibilities'.repeat(4); }")

    past = page.evaluate(
        _PAST_THE_EDGE,
        "#admin-body .rounded-container, #admin-security form, .neutral-row, .danger-row",
    )

    assert past == []
    assert message.evaluate("e => e.scrollWidth <= e.clientWidth")
    toggle = page.locator("#admin-toggle")
    _expect_text_to_end_before(toggle.locator("p"), toggle.locator(".admin-chevron"))
    assert page.evaluate(_SPLIT_WORDS, "#admin-toggle, #admin-body") == []


@pytest.mark.integration
def test_confirm_prompt_holds_its_buttons_at_200_percent_zoom(
    logged_in_page: Page, houndarr_url: str
) -> None:
    page = logged_in_page
    page.set_viewport_size({"width": 188, "height": 700})
    page.goto(f"{houndarr_url}/settings")
    _open_admin_dropdown(page)
    page.locator('button[data-confirm-reset="factory"]').click()
    expect(page.locator("#confirm-phrase-input")).to_be_focused()

    assert page.evaluate(_PAST_THE_EDGE, "#confirm-form") == []


@pytest.mark.integration
def test_confirm_prompt_that_gets_lower_keeps_its_field_whole(
    logged_in_page: Page, houndarr_url: str
) -> None:
    """The keyboard of a phone held sideways left the field cut off (#1078)."""
    page = logged_in_page
    page.set_viewport_size({"width": 667, "height": 375})
    page.goto(f"{houndarr_url}/settings")
    _open_admin_dropdown(page)
    page.locator('button[data-confirm-reset="factory"]').click()
    expect(page.locator("#confirm-phrase-input")).to_be_focused()

    page.set_viewport_size({"width": 667, "height": 235})

    page.wait_for_function(
        """() => {
          const field = document.activeElement.getBoundingClientRect();
          const panel = document.querySelector('.confirm-dialog__panel').getBoundingClientRect();
          return panel.height < 235 && field.top >= panel.top && field.bottom <= panel.bottom;
        }""",
        timeout=3000,
    )


def _expect_text_to_end_before(text: Locator, neighbour: Locator) -> None:
    end = text.evaluate(
        "e => { const r = document.createRange(); r.selectNodeContents(e);"
        " return Math.max(...[...r.getClientRects()].map((c) => c.right)); }"
    )
    box = neighbour.bounding_box()
    assert box
    assert end <= box["x"]


@pytest.mark.integration
def test_long_instance_name_fits_settings_on_a_phone(
    logged_in_page: Page, houndarr_url: str, mock_sonarr_url: str
) -> None:
    page = logged_in_page
    page.set_viewport_size({"width": 375, "height": 700})
    page.goto(f"{houndarr_url}/settings")
    name = "Sonarr" + "x" * 42 + uuid.uuid4().hex[:8]
    _submit_form(_open_tested_add_form(page, mock_sonarr_url, name))
    row = page.locator("#instance-tbody tr", has_text=name)
    expect(row).to_have_count(1)

    _expect_text_to_end_before(
        row.locator('[data-col="name"]'), row.locator('[data-col="type"] > *')
    )
    _open_edit(page, row)
    expect(page.locator("#add-instance-modal-subtitle")).to_contain_text(name)
    assert page.locator("#add-instance-modal").evaluate("e => e.scrollWidth <= e.clientWidth")


@pytest.mark.integration
@pytest.mark.parametrize("width", [375, 320])
def test_long_instance_name_fits_the_dashboard_on_a_phone(
    logged_in_page: Page, houndarr_url: str, width: int
) -> None:
    """The card, the headline and the recent hunts each made the page wider (#1078)."""
    page = logged_in_page
    page.set_viewport_size({"width": width, "height": 700})
    name = "Sonarr" + "x" * 50
    error = _active_error(_UNAUTHORIZED, False)
    hunt = {
        "instance_name": name,
        "instance_type": "sonarr",
        "item_label": "A Show - S01E01",
        "search_kind": "missing",
        "timestamp": error["timestamp"],
    }
    try:
        _render_dashboard_from_stub(
            page, houndarr_url, [_status_instance(9001, name, error=error)], [hunt]
        )
        expect(page.locator(".dash-sub__sentence")).to_contain_text(f"{name} needs attention.")

        assert page.evaluate("() => document.documentElement.scrollWidth <= innerWidth")
        _expect_text_to_end_before(
            page.locator(".dash-trail__inst"), page.locator(".dash-trail__when")
        )
    finally:
        page.unroute(_STATUS_PATTERN)


@pytest.mark.integration
@pytest.mark.browser_context_args(has_touch=True)
def test_fields_are_large_enough_for_ios_on_a_touch_screen(
    page: Page, houndarr_url: str, console_guard
) -> None:
    """iOS zooms in on a field below 16 px and stays zoomed (#1078)."""
    from tests.e2e_browser.conftest import ADMIN_PASS, ADMIN_USER

    sizes = """() => [...document.querySelectorAll('.station-input')]
      .map((e) => parseFloat(getComputedStyle(e).fontSize)).filter((size) => size < 16)"""
    page.goto(f"{houndarr_url}/login")
    assert page.evaluate(sizes) == []
    page.get_by_role("textbox", name="Username").fill(ADMIN_USER)
    page.get_by_role("textbox", name="Password").fill(ADMIN_PASS)
    page.get_by_role("button", name="Sign In").click()
    page.wait_for_url(f"{houndarr_url}/")

    page.goto(f"{houndarr_url}/settings")
    _open_add_instance_dialog(page)

    fields = page.locator(".station-input")
    assert fields.count() > 10
    assert page.evaluate(sizes) == []
    # A larger text size set in the browser still counts.
    page.evaluate("() => { document.documentElement.style.fontSize = '24px'; }")
    assert fields.first.evaluate("e => getComputedStyle(e).fontSize") == "21px"


@pytest.mark.integration
def test_edit_opens_at_the_top_after_an_earlier_visit(
    logged_in_page: Page, houndarr_url: str, mock_sonarr_url: str
) -> None:
    """The dialog came back where the last visit had scrolled to, past the first fields."""
    page = logged_in_page
    page.goto(f"{houndarr_url}/settings")
    name = f"E2E Scroll {uuid.uuid4().hex[:8]}"
    form = _add_instance_and_open_edit(page, mock_sonarr_url, name)
    form.locator("#instance-submit-btn").scroll_into_view_if_needed()
    content = page.locator("#add-instance-modal-content")
    assert content.evaluate("el => el.scrollTop") > 0
    _close_instance_dialog(page)

    row = page.locator("#instance-tbody tr").filter(has_text=name)
    form = _open_edit(page, row)

    expect(form.locator('input[name="name"]')).to_be_in_viewport()
    assert content.evaluate("el => el.scrollTop") == 0


_SLOW_ERROR_SECONDS = 1.5


class _SignInProxy(ThreadingHTTPServer):
    """A proxy in front of Houndarr whose sign-in lives on another host name by default.

    Once ``session_over`` is set, everything but the provider's page is
    answered with a redirect to it, as Authelia and oauth2-proxy do. Once
    ``logs_down`` is set, the Logs page gets a 502, a full load of it slowly.
    """

    def __init__(self, houndarr_url: str) -> None:
        self.houndarr = urlsplit(houndarr_url).netloc
        self.session_over = Event()
        self.logs_down = Event()
        super().__init__(("127.0.0.1", 0), _SignInProxyHandler)
        self.url = f"http://127.0.0.1:{self.server_port}"
        self.sign_in_url = f"http://localhost:{self.server_port}/provider"


class _SignInProxyHandler(BaseHTTPRequestHandler):
    server: _SignInProxy

    def _answer(self) -> None:
        if self.path == "/provider":
            self._send(200, [("Content-Type", "text/html")], b"<h1>Sign in to continue</h1>")
        elif self.server.session_over.is_set():
            self._send(302, [("Location", self.server.sign_in_url)], b"")
        elif self.server.logs_down.is_set() and self.path == "/logs":
            if self.headers.get("HX-Request") != "true":
                sleep(_SLOW_ERROR_SECONDS)
            with suppress(ConnectionError):  # the browser may have dropped the load
                self._send(502, [("Content-Type", "text/html")], b"<h1>502 Bad Gateway</h1>")
        else:
            body = self.rfile.read(int(self.headers.get("Content-Length", 0)))
            upstream = HTTPConnection(self.server.houndarr, timeout=10)
            upstream.request(self.command, self.path, body, dict(self.headers))
            answer = upstream.getresponse()
            dropped = {"content-length", "transfer-encoding", "connection"}
            headers = [(k, v) for k, v in answer.getheaders() if k.lower() not in dropped]
            self._send(answer.status, headers, answer.read())
            upstream.close()

    do_GET = do_POST = do_OPTIONS = _answer  # noqa: N815

    def _send(self, status: int, headers: list[tuple[str, str]], body: bytes) -> None:
        self.send_response(status)
        for name, value in [*headers, ("Content-Length", str(len(body)))]:
            self.send_header(name, value)
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *_args: object) -> None:
        return


@pytest.fixture()
def sign_in_proxy(page: Page, houndarr_url: str) -> Generator[_SignInProxy]:
    """Open Settings through a sign-in proxy whose session is still good."""
    from tests.e2e_browser.conftest import ADMIN_PASS, ADMIN_USER

    proxy = _SignInProxy(houndarr_url)
    Thread(target=proxy.serve_forever, daemon=True).start()
    try:
        page.goto(f"{proxy.url}/login")
        page.get_by_role("textbox", name="Username").fill(ADMIN_USER)
        page.get_by_role("textbox", name="Password").fill(ADMIN_PASS)
        page.get_by_role("button", name="Sign In").click()
        page.wait_for_url(f"{proxy.url}/")
        page.goto(f"{proxy.url}/settings")
        yield proxy
    finally:
        # A page still open would keep asking a server that is gone.
        page.goto("about:blank")
        proxy.shutdown()
        proxy.server_close()


_BLOCKED_REQUEST_NOISE = [
    r"Failed to load resource",
    r"blocked by CORS policy",
    r"Cross-Origin Request Blocked",
    r"Cross-origin redirection to",
    r"Preflight response is not successful",
    r"is not allowed by Access-Control-Allow-Origin",
    r"access control checks",
    r"net::ERR_FAILED",
    r"htmx:(afterRequest|sendError)",
]


@pytest.mark.integration
@pytest.mark.parametrize("host", ["localhost", "127.0.0.1"], ids=["other-host", "same-host"])
def test_menu_click_after_the_provider_session_ended_leads_to_its_sign_in(
    page: Page, sign_in_proxy: _SignInProxy, console_guard, host: str
) -> None:
    """The click did nothing, or put a sign-in page on the same host under the menu."""
    for p in [*_BLOCKED_REQUEST_NOISE, r"Response Status Error Code 200"]:
        console_guard.allow(p)
    sign_in_proxy.sign_in_url = f"http://{host}:{sign_in_proxy.server_port}/provider"
    sign_in_proxy.session_over.set()

    page.locator(".pill-nav").get_by_role("link", name="Logs", exact=True).click()

    expect(page).to_have_url(sign_in_proxy.sign_in_url)
    expect(page.get_by_role("heading", name="Sign in to continue")).to_be_visible()
    expect(page.locator(".pill-nav")).to_have_count(0)


@pytest.mark.integration
def test_menu_click_after_a_failed_back_still_leads_to_the_sign_in(
    page: Page, sign_in_proxy: _SignInProxy, console_guard
) -> None:
    """The restore that got no answer counted as pending for good, and silenced every click."""
    for p in [*_BLOCKED_REQUEST_NOISE, r"htmx:historyCacheMissLoadError"]:
        console_guard.allow(p)
    _nav_to(page, "Logs", "logs")
    page.evaluate("() => localStorage.removeItem('htmx-history-cache')")
    failed = _failed_requests(page)
    sign_in_proxy.session_over.set()
    page.go_back()
    _poll(page, lambda: bool(failed), "the restore was not refused")

    page.locator(".pill-nav").get_by_role("link", name="Dashboard", exact=True).click()

    expect(page).to_have_url(sign_in_proxy.sign_in_url)


@pytest.mark.integration
@pytest.mark.parametrize("action", ["change", "open-dialog"])
def test_action_after_the_provider_session_ended_says_so(
    page: Page, sign_in_proxy: _SignInProxy, console_guard, action: str
) -> None:
    """The message used to blame Houndarr, which was running."""
    for p in _BLOCKED_REQUEST_NOISE:
        console_guard.allow(p)
    _open_admin_dropdown(page)
    sign_in_proxy.session_over.set()

    if action == "change":
        _flip_switch(page, "Automatically check for new releases")
    else:
        page.get_by_role("button", name=re.compile(r"add\s*instance", re.I)).first.click()

    expect(page.locator("#toast")).to_contain_text(
        "Your sign-in has ended. Reload the page to sign in again."
    )
    expect(page).to_have_url(f"{sign_in_proxy.url}/settings")


@pytest.mark.integration
def test_menu_click_without_an_answer_keeps_the_page_and_says_so(
    logged_in_page: Page, houndarr_url: str, console_guard
) -> None:
    for p in _BLOCKED_REQUEST_NOISE:
        console_guard.allow(p)
    page = logged_in_page
    page.goto(f"{houndarr_url}/settings")
    page.route(re.compile(r"/logs$"), lambda route: route.abort("failed"))

    page.locator(".pill-nav").get_by_role("link", name="Logs", exact=True).click()

    expect(page.locator("#toast")).to_contain_text("Could not reach Houndarr")
    expect(page).to_have_url(f"{houndarr_url}/settings")
    expect(page.locator('[data-page-key="settings"]')).to_have_count(1)


@pytest.mark.integration
def test_menu_click_that_gets_an_error_shows_that_page(
    logged_in_page: Page, houndarr_url: str, console_guard
) -> None:
    """A proxy's own error page, such as a 502 while Houndarr restarts, says what is wrong."""
    for p in [*_BLOCKED_REQUEST_NOISE, r"Response Status Error Code 502"]:
        console_guard.allow(p)
    page = logged_in_page
    page.goto(f"{houndarr_url}/settings")
    page.route(
        re.compile(r"/logs$"),
        lambda route: route.fulfill(
            status=502, content_type="text/html", body="<h1>502 Bad Gateway</h1>"
        ),
    )

    page.locator(".pill-nav").get_by_role("link", name="Logs", exact=True).click()

    expect(page.get_by_role("heading", name="502 Bad Gateway")).to_be_visible()


@pytest.mark.integration
@pytest.mark.parametrize("step", ["back", "menu click"])
def test_a_slow_error_page_does_not_replace_the_page_opened_since(
    page: Page, sign_in_proxy: _SignInProxy, console_guard, step: str
) -> None:
    """Firefox and Safari went on loading the 502 page after Back had shown another one."""
    for p in [*_BLOCKED_REQUEST_NOISE, r"Response Status Error Code 502"]:
        console_guard.allow(p)
    _nav_to(page, "Dashboard", "dashboard")
    sign_in_proxy.logs_down.set()
    # Playwright can wait for the load that is under way, so the page takes the step by itself.
    page.evaluate(
        """isBack => document.body.addEventListener('htmx:responseError', () => setTimeout(() => {
            if (isBack) history.back();
            else document.querySelector('.pill-nav a[href="/settings"]').click();
        }, 300), { once: true })""",
        step == "back",
    )

    page.locator(".pill-nav").get_by_role("link", name="Logs", exact=True).click()
    page.wait_for_timeout(1000 * (_SLOW_ERROR_SECONDS + 1))

    expect(page).to_have_url(f"{sign_in_proxy.url}/settings")
    expect(page.locator('#app-content [data-page-key="settings"]')).to_have_count(1)


@pytest.mark.integration
@pytest.mark.parametrize("action", ["menu click", "change"])
def test_a_page_left_during_the_check_for_an_answer_shows_no_message(
    logged_in_page: Page, houndarr_url: str, console_guard, action: str
) -> None:
    """Safari ends the requests of a page that is left, and Back brought the message with it."""
    for p in _BLOCKED_REQUEST_NOISE:
        console_guard.allow(p)
    page = logged_in_page
    page.goto(f"{houndarr_url}/settings")
    _open_admin_dropdown(page)
    checks: list[Route] = []

    def cut_off(route: Route) -> None:
        if route.request.headers.get("hx-request") == "true":
            route.abort("failed")
        else:
            checks.append(route)

    page.route(re.compile(r"/(logs|settings|settings/.*)$"), cut_off)
    if action == "menu click":
        page.locator(".pill-nav").get_by_role("link", name="Logs", exact=True).click()
    else:
        _flip_switch(page, "Automatically check for new releases")
    check = _wait_for_held(page, checks)
    _leave_and_come_back(page)
    check.abort("failed")
    page.wait_for_timeout(500)

    # A message would stay for over three seconds.
    expect(page.locator("#toast")).to_be_hidden(timeout=500)


@pytest.mark.integration
def test_a_save_retried_during_the_check_for_an_answer_shows_no_message(
    logged_in_page: Page, houndarr_url: str, mock_sonarr_url: str, console_guard
) -> None:
    """The message about the lost save would say it failed right after the retry saved."""
    for p in _BLOCKED_REQUEST_NOISE:
        console_guard.allow(p)
    page = logged_in_page
    page.goto(f"{houndarr_url}/settings")
    form = _open_tested_add_form(page, mock_sonarr_url, f"E2E Resaved {uuid.uuid4().hex[:8]}")
    checks: list[Route] = []
    page.route(re.compile(r"/settings$"), checks.append)
    page.route(_ADD_SAVE, lambda route: route.abort("failed"), times=1)
    _submit_form(form)
    check = _wait_for_held(page, checks)

    _submit_form(form)
    expect(page.locator("dialog#add-instance-modal[open]")).to_have_count(0)
    check.abort("failed")
    page.wait_for_timeout(500)

    # A message would stay for over three seconds.
    expect(page.locator("#toast")).to_be_hidden(timeout=500)


@pytest.mark.integration
def test_a_dialog_opened_during_the_check_for_an_answer_shows_no_message(
    logged_in_page: Page, houndarr_url: str, console_guard
) -> None:
    """The message about the lost first click would lie over the dialog the second one opened."""
    for p in _BLOCKED_REQUEST_NOISE:
        console_guard.allow(p)
    page = logged_in_page
    page.goto(f"{houndarr_url}/settings")
    checks: list[Route] = []
    page.route(re.compile(r"/settings$"), checks.append)
    page.route(
        re.compile(r"/settings/instances/add-form$"),
        lambda route: route.abort("failed"),
        times=1,
    )
    add_button = page.get_by_role("button", name=re.compile(r"add\s*instance", re.I)).first
    add_button.click()
    check = _wait_for_held(page, checks)

    add_button.click()
    expect(page.locator("dialog#add-instance-modal[open] form")).to_be_visible()
    check.abort("failed")
    page.wait_for_timeout(500)

    # A message would stay for over three seconds, and in the open dialog.
    toasts = page.locator("#toast:visible, #add-instance-modal > .toast:visible")
    assert toasts.count() == 0, toasts.all_inner_texts()


@pytest.mark.integration
def test_a_lost_reset_is_reported_after_another_action_in_the_same_dialog(
    logged_in_page: Page, houndarr_url: str, console_guard
) -> None:
    """Reset settings and Clear logs share one form, so the second is no retry of the first."""
    for p in _BLOCKED_REQUEST_NOISE:
        console_guard.allow(p)
    page = logged_in_page
    page.goto(f"{houndarr_url}/settings")
    _open_admin_dropdown(page)
    checks: list[Route] = []
    page.route(re.compile(r"/settings$"), checks.append)
    page.route(re.compile(r"/admin/reset-instances$"), lambda route: route.abort("failed"))
    page.locator("[data-confirm-reset='instances']").click()
    page.locator("#confirm-go").click()
    check = _wait_for_held(page, checks)

    expect(page.locator("#confirm-dialog")).to_be_hidden()
    page.locator("[data-confirm-reset='logs']").click()
    with page.expect_response(re.compile(r"/admin/clear-logs$")):
        page.locator("#confirm-go").click()
    check.abort("failed")

    expect(page.locator("#toast")).to_contain_text("Could not reach Houndarr")


@pytest.mark.integration
def test_late_error_of_an_earlier_menu_click_leaves_the_newer_page(
    logged_in_page: Page, houndarr_url: str, console_guard
) -> None:
    for p in [*_BLOCKED_REQUEST_NOISE, r"Response Status Error Code 504"]:
        console_guard.allow(p)
    page = logged_in_page
    page.goto(houndarr_url)
    held_logs = _hold_requests(page, re.compile(r"/logs$"), restore=False)

    page.locator(".pill-nav").get_by_role("link", name="Logs", exact=True).click()
    logs = _wait_for_held(page, held_logs)
    page.locator(".pill-nav").get_by_role("link", name="Settings", exact=True).click()
    settings = page.locator('#app-content [data-page-key="settings"]')
    expect(settings).to_have_count(1)
    with page.expect_response(re.compile(r"/logs$")):
        logs.fulfill(status=504, content_type="text/html", body="<h1>504 Gateway Timeout</h1>")
    page.wait_for_timeout(500)

    expect(page).to_have_url(f"{houndarr_url}/settings")
    expect(settings).to_have_count(1)
