"""Tests for the settings page routes (instance management)."""

from __future__ import annotations

import inspect
import re
from collections.abc import Awaitable, Callable

import httpx
import pytest
from fastapi.testclient import TestClient
from httpx2 import Response

from houndarr.clients._wire_models import SystemStatus
from houndarr.clients.base import ArrClient
from houndarr.engine import search_loop
from houndarr.engine.supervisor import Supervisor
from houndarr.services import instance_submit
from houndarr.services import instances as instance_service
from tests.conftest import csrf_headers

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

_VALID_FORM = {
    "name": "My Sonarr",
    "type": "sonarr",
    "url": "http://sonarr:8989",
    "api_key": "test-api-key",
    "sonarr_search_mode": "episode",
    "connection_verified": "true",
}


@pytest.fixture(autouse=True)
def _mock_connection_ping(monkeypatch: pytest.MonkeyPatch) -> None:
    async def _always_ok(self: ArrClient) -> SystemStatus | None:
        name = type(self).__name__.replace("Client", "")
        return SystemStatus(app_name=name, version="4.0.0")

    monkeypatch.setattr(ArrClient, "ping", _always_ok)


def _login(client: TestClient) -> None:
    """Complete setup + login so subsequent requests are authenticated."""
    client.post(
        "/setup",
        data={"username": "admin", "password": "ValidPass1!", "password_confirm": "ValidPass1!"},
    )
    client.post("/login", data={"username": "admin", "password": "ValidPass1!"})


# ---------------------------------------------------------------------------
# Authentication guard - all settings routes require a session
# ---------------------------------------------------------------------------


_AUTH_LOCATIONS = {"/setup", "/login", "http://testserver/setup", "http://testserver/login"}


def test_settings_redirects_unauthenticated(app: TestClient) -> None:
    resp = app.get("/settings", follow_redirects=False)
    assert resp.status_code == 302
    assert resp.headers["location"] in _AUTH_LOCATIONS


def test_settings_create_redirects_unauthenticated(app: TestClient) -> None:
    resp = app.post("/settings/instances", data=_VALID_FORM, follow_redirects=False)
    assert resp.status_code == 302
    assert resp.headers["location"] in _AUTH_LOCATIONS


def test_settings_edit_redirects_unauthenticated(app: TestClient) -> None:
    resp = app.get("/settings/instances/1/edit", follow_redirects=False)
    assert resp.status_code == 302
    assert resp.headers["location"] in _AUTH_LOCATIONS


def test_settings_update_redirects_unauthenticated(app: TestClient) -> None:
    resp = app.post("/settings/instances/1", data=_VALID_FORM, follow_redirects=False)
    assert resp.status_code == 302
    assert resp.headers["location"] in _AUTH_LOCATIONS


def test_settings_delete_redirects_unauthenticated(app: TestClient) -> None:
    resp = app.delete("/settings/instances/1", follow_redirects=False)
    assert resp.status_code == 302
    assert resp.headers["location"] in _AUTH_LOCATIONS


def test_settings_toggle_redirects_unauthenticated(app: TestClient) -> None:
    resp = app.post("/settings/instances/1/toggle-enabled", follow_redirects=False)
    assert resp.status_code == 302
    assert resp.headers["location"] in _AUTH_LOCATIONS


def test_password_change_redirects_unauthenticated(app: TestClient) -> None:
    resp = app.post(
        "/settings/account/password",
        data={
            "current_password": "ValidPass1!",
            "new_password": "NewValidPass2!",
            "new_password_confirm": "NewValidPass2!",
        },
        follow_redirects=False,
    )
    assert resp.status_code == 302
    assert resp.headers["location"] in _AUTH_LOCATIONS


# ---------------------------------------------------------------------------
# GET /settings
# ---------------------------------------------------------------------------


def test_settings_page_renders(app: TestClient) -> None:
    _login(app)
    resp = app.get("/settings")
    assert resp.status_code == 200
    assert b"Settings" in resp.content
    assert b"Instances" in resp.content
    assert b"https://github.com/av1155/houndarr" in resp.content
    assert b"Settings Guide" in resp.content
    assert b'href="/settings/help"' in resp.content
    # Admin dropdown replaces the old Account section; the four sub-sections
    # collectively cover password change, changelog prefs, maintenance, and
    # factory reset.
    assert b'id="admin-grouped"' in resp.content
    assert b'id="admin-security"' in resp.content
    assert b'id="admin-api-key"' in resp.content
    assert b'id="admin-updates"' in resp.content
    assert b'id="admin-maintenance"' in resp.content
    assert b'id="admin-danger"' in resp.content
    assert b"Update Password" in resp.content
    assert b"Signed in as" in resp.content


def test_settings_page_includes_changelog_section(app: TestClient) -> None:
    _login(app)
    resp = app.get("/settings")
    assert resp.status_code == 200
    assert b'id="admin-updates"' in resp.content
    assert b"Show changelog after each update" in resp.content
    assert b"Automatically check for new releases" in resp.content
    assert b"What&#39;s new" in resp.content
    # Second full-changelog surface (local /settings/changelog/full) was
    # removed: GitHub is now the single source for the upstream view.
    assert b"Latest on GitHub" in resp.content
    assert b"View full CHANGELOG.md" not in resp.content
    # Fresh install defaults to enabled for popups, disabled for update-check.
    assert b"checked" in resp.content


def test_whats_new_syncs_with_the_page_check_on_the_slot(app: TestClient) -> None:
    """A click aborts a pending page check and a check during a click is skipped (#979)."""
    _login(app)
    html = app.get("/settings").text
    slot = re.search(r'<div id="changelog-slot"[^>]*>', html)
    button = re.search(r'<button[^>]*hx-get="/settings/changelog/popup\?force=1"[^>]*>', html)
    assert slot is not None
    assert button is not None
    assert 'hx-sync="this:abort"' in slot.group(0)
    assert 'hx-sync="#changelog-slot:drop"' in button.group(0)


def test_release_check_answers_swap_into_a_host_nothing_replaces(app: TestClient) -> None:
    """The status row replaces itself on load, so the switch and Check now target its host."""
    _login(app)
    html = app.get("/settings").text
    host = re.search(r'<div id="update-check-host">\s*<div\s+id="update-check-status"', html)
    switch = re.search(r'<form[^>]*hx-post="/settings/admin/update-check/preferences"[^>]*>', html)
    assert host is not None
    assert switch is not None
    assert 'hx-target="#update-check-host"' in switch.group(0)
    assert 'hx-swap="innerHTML"' in switch.group(0)

    row = app.post(
        "/settings/admin/update-check/preferences",
        data={"enabled": "on"},
        headers=csrf_headers(app),
    ).text
    first_poll = re.search(r'<div\s+id="update-check-status"[^>]*>', row)
    check_now = re.search(r'<button[^>]*hx-post="/settings/admin/update-check/refresh"[^>]*>', row)
    assert first_poll is not None
    assert check_now is not None
    assert 'hx-trigger="load delay:50ms"' in first_poll.group(0)
    assert 'hx-swap="outerHTML"' in first_poll.group(0)
    assert "hx-target" not in first_poll.group(0)
    assert 'hx-target="#update-check-host"' in check_now.group(0)
    assert 'hx-swap="innerHTML"' in check_now.group(0)


async def test_settings_page_reflects_disabled_changelog(app: TestClient) -> None:
    from houndarr.repositories.settings import set_setting

    _login(app)
    await set_setting("changelog_popups_disabled", "1")
    resp = app.get("/settings")
    assert resp.status_code == 200
    # Locate the changelog toggle input specifically and verify it is NOT checked.
    import re

    input_match = re.search(rb'<input[^>]*name="enabled"[^>]*>', resp.content)
    assert input_match is not None
    assert b"checked" not in input_match.group(0)
    assert b'id="admin-grouped"' in resp.content
    assert b"What do these settings mean?" in resp.content


def test_settings_page_shows_no_instances_message(app: TestClient) -> None:
    _login(app)
    resp = app.get("/settings")
    assert resp.status_code == 200
    assert b"No instances configured" in resp.content


def test_settings_page_includes_add_instance_modal(app: TestClient) -> None:
    _login(app)
    resp = app.get("/settings")
    assert resp.status_code == 200
    assert b"add-instance-modal" in resp.content
    assert b"add-instance-modal-content" in resp.content


def test_settings_help_page_renders(app: TestClient) -> None:
    _login(app)
    resp = app.get("/settings/help")
    assert resp.status_code == 200
    assert b"Instance Settings Help" in resp.content
    assert b"Hot Retry Window" in resp.content
    assert b"Hot Retry Interval" in resp.content
    assert b"https://av1155.github.io/houndarr/docs/reference/instance-settings" in resp.content


def test_settings_page_hx_request_returns_content_fragment(app: TestClient) -> None:
    """HX-Request for /settings should return shell content fragment only."""
    _login(app)
    resp = app.get("/settings", headers={"HX-Request": "true"})
    assert resp.status_code == 200
    assert b'data-page-key="settings"' in resp.content
    assert b'id="instance-tbody"' in resp.content
    assert b"<html" not in resp.content


def test_settings_help_hx_request_returns_content_fragment(app: TestClient) -> None:
    """HX-Request for /settings/help should return shell content fragment only."""
    _login(app)
    resp = app.get("/settings/help", headers={"HX-Request": "true"})
    assert resp.status_code == 200
    assert b'data-page-key="settings-help"' in resp.content
    assert b"Instance Settings Help" in resp.content
    assert b"<html" not in resp.content


# ---------------------------------------------------------------------------
# POST /settings/instances (create)
# ---------------------------------------------------------------------------


def test_create_instance_returns_table_body(app: TestClient) -> None:
    _login(app)
    resp = app.post("/settings/instances", data=_VALID_FORM, headers=csrf_headers(app))
    assert resp.status_code == 200
    assert b"My Sonarr" in resp.content


def test_create_instance_sonarr_badge(app: TestClient) -> None:
    _login(app)
    resp = app.post("/settings/instances", data=_VALID_FORM, headers=csrf_headers(app))
    assert b"Sonarr" in resp.content


def test_create_instance_radarr(app: TestClient) -> None:
    _login(app)
    form = {**_VALID_FORM, "name": "My Radarr", "type": "radarr", "url": "http://radarr:7878"}
    resp = app.post("/settings/instances", data=form, headers=csrf_headers(app))
    assert resp.status_code == 200
    assert b"My Radarr" in resp.content
    assert b"Radarr" in resp.content


def test_create_instance_defaults_to_enabled(app: TestClient) -> None:
    _login(app)
    resp = app.post("/settings/instances", data=_VALID_FORM, headers=csrf_headers(app))
    assert resp.status_code == 200
    assert b"Search enabled" in resp.content


def test_create_instance_missing_enabled_on_checkbox_round_trips(app: TestClient) -> None:
    """The new missing_enabled checkbox (issue #619) round-trips through
    the route handler when checked: the form sends ``missing_enabled=on``
    and the resulting edit form re-renders the checkbox as ``checked``.
    """
    _login(app)
    form = {**_VALID_FORM, "missing_enabled": "on"}
    resp = app.post("/settings/instances", data=form, headers=csrf_headers(app))
    assert resp.status_code == 200

    edit_resp = app.get("/settings/instances/1/edit")
    assert edit_resp.status_code == 200
    body = edit_resp.content
    assert b'name="missing_enabled"' in body
    # The macro emits the bare ``checked`` attribute (whitespace-delimited)
    # just after ``value="on"``; the leading space disambiguates it from
    # the ``check`` substring in ``type="checkbox"`` that lives in the
    # same tag.
    name_idx = body.index(b'name="missing_enabled"')
    input_window = body[name_idx : name_idx + 300]
    assert b" checked" in input_window


def test_create_instance_missing_enabled_omitted_round_trips_unchecked(
    app: TestClient,
) -> None:
    """When the checkbox is unchecked the browser omits the field; the
    route handler coerces an absent value to ``missing_enabled=False`` so
    operators can disable the missing pass without zeroing their batch
    size (the workaround issue #619 was designed to retire).
    """
    _login(app)
    # _VALID_FORM intentionally omits missing_enabled so this asserts the
    # "field absent -> False" branch of the == "on" coercion.
    resp = app.post("/settings/instances", data=_VALID_FORM, headers=csrf_headers(app))
    assert resp.status_code == 200

    edit_resp = app.get("/settings/instances/1/edit")
    assert edit_resp.status_code == 200
    body = edit_resp.content
    assert b'name="missing_enabled"' in body
    name_idx = body.index(b'name="missing_enabled"')
    input_window = body[name_idx : name_idx + 300]
    assert b" checked" not in input_window


def test_create_instance_invalid_type_returns_422(app: TestClient) -> None:
    _login(app)
    form = {**_VALID_FORM, "type": "plex"}
    resp = app.post("/settings/instances", data=form, headers=csrf_headers(app))
    assert resp.status_code == 422


def test_create_instance_requires_successful_test(app: TestClient) -> None:
    _login(app)
    form = {k: v for k, v in _VALID_FORM.items() if k != "connection_verified"}
    resp = app.post("/settings/instances", data=form, headers=csrf_headers(app))
    assert resp.status_code == 422
    assert b"Test connection successfully before adding" in resp.content


def test_create_instance_missing_name_returns_422(app: TestClient) -> None:
    _login(app)
    form = {k: v for k, v in _VALID_FORM.items() if k != "name"}
    resp = app.post("/settings/instances", data=form, headers=csrf_headers(app))
    assert resp.status_code == 422


def test_htmx_validation_error_returns_empty_html_with_reswap_none(app: TestClient) -> None:
    """FastAPI's default 422 body is JSON; with the base-template config
    opting 422 into HTMX swaps, that JSON would render as raw text in a
    UI slot.  The app-level ``RequestValidationError`` handler returns
    an empty HTML body with ``HX-Reswap: none`` for HTMX requests so
    the swap is suppressed and no JSON leaks into the DOM.
    """
    _login(app)
    form = {**_VALID_FORM}
    form.pop("name")  # trigger FastAPI's automatic 422 on missing Form()
    headers = {**csrf_headers(app), "HX-Request": "true"}
    resp = app.post("/settings/instances", data=form, headers=headers)
    assert resp.status_code == 422
    assert resp.headers.get("content-type", "").startswith("text/html"), resp.headers
    assert resp.headers.get("hx-reswap") == "none", resp.headers
    assert resp.content == b""


def test_non_htmx_validation_error_still_returns_json(app: TestClient) -> None:
    """Non-HTMX API consumers must keep getting FastAPI's JSON 422."""
    _login(app)
    form = {**_VALID_FORM}
    form.pop("name")
    resp = app.post("/settings/instances", data=form, headers=csrf_headers(app))
    assert resp.status_code == 422
    assert resp.headers.get("content-type", "").startswith("application/json"), resp.headers
    payload = resp.json()
    assert "detail" in payload


def test_create_instance_missing_api_key_returns_422(app: TestClient) -> None:
    _login(app)
    form = {k: v for k, v in _VALID_FORM.items() if k != "api_key"}
    resp = app.post("/settings/instances", data=form, headers=csrf_headers(app))
    assert resp.status_code == 422


# ---------------------------------------------------------------------------
# GET /settings/instances/{id}/edit
# ---------------------------------------------------------------------------


def test_edit_form_returns_partial(app: TestClient) -> None:
    _login(app)
    app.post("/settings/instances", data=_VALID_FORM, headers=csrf_headers(app))
    resp = app.get("/settings/instances/1/edit")
    assert resp.status_code == 200
    assert b"My Sonarr" in resp.content
    assert b"Save Changes" in resp.content
    assert b"<tr" not in resp.content
    assert b'data-form-mode="edit"' in resp.content
    assert b'name="enabled"' not in resp.content
    # API key field must not contain the real key - only the sentinel
    assert b"__UNCHANGED__" in resp.content


def test_edit_form_is_never_stored_by_the_browser(app: TestClient) -> None:
    """The form shows the *arr URL as entered, so its password stays out of the disk cache."""
    _login(app)
    app.post("/settings/instances", data=_VALID_FORM, headers=csrf_headers(app))
    resp = app.get("/settings/instances/1/edit")
    assert resp.status_code == 200
    assert resp.headers["cache-control"] == "no-store"
    # app.js drops the form from history snapshots by this id.
    assert b'id="edit-instance-form-shell-1"' in resp.content


@pytest.mark.parametrize("path", ["/settings/instances/add-form", "/settings/instances/1/edit"])
def test_url_input_stays_out_of_form_history(app: TestClient, path: str) -> None:
    """The *arr URL can carry a password, which the browser must not remember."""
    _login(app)
    app.post("/settings/instances", data=_VALID_FORM, headers=csrf_headers(app))
    url_input = re.search(r'<input[^>]*\bname="url"[^>]*>', app.get(path).text)
    assert url_input is not None
    assert 'autocomplete="off"' in url_input.group(0)


def test_edit_form_not_found(app: TestClient) -> None:
    _login(app)
    resp = app.get("/settings/instances/9999/edit")
    assert resp.status_code == 404


# ---------------------------------------------------------------------------
# POST /settings/instances/{id} (update)
# ---------------------------------------------------------------------------


def test_update_instance(app: TestClient) -> None:
    _login(app)
    app.post("/settings/instances", data=_VALID_FORM, headers=csrf_headers(app))
    updated_form = {**_VALID_FORM, "name": "Renamed Sonarr"}
    resp = app.post("/settings/instances/1", data=updated_form, headers=csrf_headers(app))
    assert resp.status_code == 200
    assert b"Renamed Sonarr" in resp.content


def test_update_instance_with_unchanged_api_key(app: TestClient) -> None:
    """Submitting the sentinel key value should preserve the existing stored key."""
    _login(app)
    app.post("/settings/instances", data=_VALID_FORM, headers=csrf_headers(app))
    # Use the sentinel value - server must keep the original key
    sentinel_form = {**_VALID_FORM, "name": "Renamed Sonarr", "api_key": "__UNCHANGED__"}
    resp = app.post("/settings/instances/1", data=sentinel_form, headers=csrf_headers(app))
    assert resp.status_code == 200
    assert b"Renamed Sonarr" in resp.content


def test_update_instance_preserves_enabled_state(app: TestClient) -> None:
    _login(app)
    app.post("/settings/instances", data=_VALID_FORM, headers=csrf_headers(app))
    app.post("/settings/instances/1/toggle-enabled", headers=csrf_headers(app))

    updated_form = {**_VALID_FORM, "name": "Still Disabled"}
    resp = app.post("/settings/instances/1", data=updated_form, headers=csrf_headers(app))

    assert resp.status_code == 200
    assert b"Still Disabled" in resp.content
    assert b"Search disabled" in resp.content
    assert b"Enable" in resp.content


def test_update_instance_requires_successful_test(app: TestClient) -> None:
    _login(app)
    app.post("/settings/instances", data=_VALID_FORM, headers=csrf_headers(app))
    updated_form = {k: v for k, v in _VALID_FORM.items() if k != "connection_verified"}
    resp = app.post("/settings/instances/1", data=updated_form, headers=csrf_headers(app))
    assert resp.status_code == 422
    assert b"Test connection successfully before saving changes" in resp.content


def test_update_rejects_type_mismatch(app: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    """Instance update should be blocked if the remote app type mismatches."""
    _login(app)
    # Create the instance first with the default mock (appName matches).
    app.post("/settings/instances", data=_VALID_FORM, headers=csrf_headers(app))

    # Now switch the mock to return a different appName.
    async def _radarr_response(self: ArrClient) -> SystemStatus | None:
        return SystemStatus(app_name="Radarr", version="6.0.0")

    monkeypatch.setattr(ArrClient, "ping", _radarr_response)
    resp = app.post("/settings/instances/1", data=_VALID_FORM, headers=csrf_headers(app))
    assert resp.status_code == 422
    assert b"Type mismatch" in resp.content


def test_update_instance_not_found(app: TestClient) -> None:
    """Saving the Edit dialog of a deleted instance says so in the dialog (#931)."""
    _login(app)
    resp = app.post("/settings/instances/9999", data=_VALID_FORM, headers=csrf_headers(app))
    _assert_connection_refusal(resp, "Instance not found.")


def test_toggle_instance_enabled(app: TestClient) -> None:
    _login(app)
    app.post("/settings/instances", data=_VALID_FORM, headers=csrf_headers(app))

    first = app.post("/settings/instances/1/toggle-enabled", headers=csrf_headers(app))
    assert first.status_code == 200
    assert b"Enable" in first.content
    assert b"Search disabled" in first.content

    second = app.post("/settings/instances/1/toggle-enabled", headers=csrf_headers(app))
    assert second.status_code == 200
    assert b"Disable" in second.content
    assert b"Search enabled" in second.content


def test_toggle_instance_not_found(app: TestClient) -> None:
    _login(app)
    resp = app.post("/settings/instances/9999/toggle-enabled", headers=csrf_headers(app))
    assert resp.status_code == 404


# Each fake commits a write inside the route's last await before the read it renders.


def _change_during_error_read(
    monkeypatch: pytest.MonkeyPatch, change: Callable[[], Awaitable[object]]
) -> None:
    async def _ids_after_change() -> set[int]:
        await change()
        return set()

    monkeypatch.setattr(
        "houndarr.routes.settings.instances.active_error_instance_ids", _ids_after_change
    )


def _master_key(client: TestClient) -> bytes:
    return client.app.state.master_key  # type: ignore[attr-defined]


async def _delete_first_instance(client: TestClient) -> None:
    supervisor = client.app.state.supervisor  # type: ignore[attr-defined]
    assert isinstance(supervisor, Supervisor)
    await supervisor.stop_instance_task(1)
    await instance_service.delete_instance(1)


def test_toggle_renders_a_rename_committed_while_it_ran(
    app: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    _login(app)
    app.post("/settings/instances", data=_VALID_FORM, headers=csrf_headers(app))
    key = _master_key(app)
    _change_during_error_read(
        monkeypatch,
        lambda: instance_service.update_instance(1, master_key=key, name="Renamed elsewhere"),
    )

    resp = app.post("/settings/instances/1/toggle-enabled", headers=csrf_headers(app))

    assert resp.status_code == 200
    assert b"Renamed elsewhere" in resp.content
    assert b"Search disabled" in resp.content


def test_update_renders_a_toggle_committed_while_it_ran(
    app: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    _login(app)
    app.post("/settings/instances", data=_VALID_FORM, headers=csrf_headers(app))
    key = _master_key(app)
    _change_during_error_read(
        monkeypatch, lambda: instance_service.update_instance(1, master_key=key, enabled=False)
    )

    resp = app.post(
        "/settings/instances/1", data={**_VALID_FORM, "name": "Saved"}, headers=csrf_headers(app)
    )

    assert resp.status_code == 200
    assert b"Saved" in resp.content
    assert b"Search disabled" in resp.content
    assert b"Enable" in resp.content


def test_create_lists_rows_after_its_last_await(
    app: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    _login(app)
    app.post("/settings/instances", data=_VALID_FORM, headers=csrf_headers(app))
    key = _master_key(app)
    _change_during_error_read(
        monkeypatch, lambda: instance_service.update_instance(1, master_key=key, enabled=False)
    )

    resp = app.post(
        "/settings/instances",
        data={**_VALID_FORM, "name": "Second Sonarr"},
        headers=csrf_headers(app),
    )

    assert resp.status_code == 200
    first_row = resp.text.split('id="instance-row-1"', 1)[1].split("</tr>", 1)[0]
    assert "Search disabled" in first_row


def test_toggle_answers_404_for_an_instance_deleted_before_render(
    app: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    _login(app)
    app.post("/settings/instances", data=_VALID_FORM, headers=csrf_headers(app))
    _change_during_error_read(monkeypatch, lambda: _delete_first_instance(app))

    resp = app.post("/settings/instances/1/toggle-enabled", headers=csrf_headers(app))

    assert resp.status_code == 404


def test_update_says_not_found_for_an_instance_deleted_before_render(
    app: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    _login(app)
    app.post("/settings/instances", data=_VALID_FORM, headers=csrf_headers(app))
    _change_during_error_read(monkeypatch, lambda: _delete_first_instance(app))

    resp = app.post("/settings/instances/1", data=_VALID_FORM, headers=csrf_headers(app))

    _assert_connection_refusal(resp, "Instance not found.")


# ---------------------------------------------------------------------------
# DELETE /settings/instances/{id}
# ---------------------------------------------------------------------------


def test_delete_instance_returns_200(app: TestClient) -> None:
    _login(app)
    app.post("/settings/instances", data=_VALID_FORM, headers=csrf_headers(app))
    resp = app.delete("/settings/instances/1", headers=csrf_headers(app))
    assert resp.status_code == 200


def test_delete_instance_gone_from_settings(app: TestClient) -> None:
    _login(app)
    app.post("/settings/instances", data=_VALID_FORM, headers=csrf_headers(app))
    app.delete("/settings/instances/1", headers=csrf_headers(app))
    resp = app.get("/settings")
    assert resp.status_code == 200
    assert b"No instances configured" in resp.content


def test_delete_instance_forgets_its_chronological_walk(app: TestClient) -> None:
    """The deleted instance's walk is dropped, not kept in memory until a restart."""
    _login(app)
    app.post("/settings/instances", data=_VALID_FORM, headers=csrf_headers(app))
    for key in ((1, "missing"), (1, "cutoff"), (2, "missing")):
        walk = search_loop._ChronologicalWalk(_VALID_FORM["url"], 1, 10, {101})
        search_loop._chronological_walks[key] = walk

    app.delete("/settings/instances/1", headers=csrf_headers(app))

    assert list(search_loop._chronological_walks) == [(2, "missing")]


def test_delete_nonexistent_returns_200(app: TestClient) -> None:
    """Deleting a non-existent ID is idempotent - still 200."""
    _login(app)
    resp = app.delete("/settings/instances/9999", headers=csrf_headers(app))
    assert resp.status_code == 200


# ---------------------------------------------------------------------------
# GET /settings/instances/add-form
# ---------------------------------------------------------------------------


def test_add_form_partial_renders(app: TestClient) -> None:
    _login(app)
    resp = app.get("/settings/instances/add-form")
    assert resp.status_code == 200
    assert b"Add Instance" in resp.content
    assert b'name="enabled"' not in resp.content
    assert b'name="cutoff_cooldown_days"' in resp.content
    assert b'name="cutoff_hourly_cap"' in resp.content
    assert b'name="batch_size" type="number" min="1" max="250"' in resp.content
    assert b'value="2"' in resp.content
    assert b'name="sleep_interval_mins" type="number" min="1"' in resp.content
    assert b'value="30"' in resp.content
    assert b'name="hourly_cap" type="number" min="0"' in resp.content
    assert b'value="4"' in resp.content
    assert b'name="cooldown_days" type="number" min="0"' in resp.content
    assert b'value="14"' in resp.content
    assert b'name="post_release_grace_hrs" type="number" min="0"' in resp.content
    assert b'value="6"' in resp.content
    assert b'name="missing_hot_retry_window_hrs" type="number" min="0"' in resp.content
    assert b'name="missing_hot_retry_interval_hrs" type="number" min="1"' in resp.content
    assert b"tip-missing_hot_retry_window_hrs" in resp.content
    assert b"tip-missing_hot_retry_interval_hrs" in resp.content
    assert b'name="sonarr_search_mode"' in resp.content
    assert b"Season-context search (advanced)" in resp.content
    assert b'href="/settings/help"' not in resp.content
    assert b'target="_blank"' not in resp.content


def test_add_form_exposes_reset_button_and_default_attrs(app: TestClient) -> None:
    _login(app)
    resp = app.get("/settings/instances/add-form")
    assert resp.status_code == 200
    # Reset button is present in the footer.
    assert b'id="instance-reset-btn"' in resp.content
    assert b'data-reset-instance-form="true"' in resp.content
    assert b"Reset to Defaults" in resp.content
    # Policy inputs expose their defaults via data-default-* attributes.
    assert b'data-default-value="2"' in resp.content  # batch_size default
    assert b'data-default-value="30"' in resp.content  # sleep_interval_mins default
    assert b'data-default-value="14"' in resp.content  # cooldown_days default
    hot_window_idx = resp.content.find(b'name="missing_hot_retry_window_hrs"')
    hot_window_tag_end = resp.content.find(b"/>", hot_window_idx)
    assert b'data-default-value="0"' in resp.content[hot_window_idx:hot_window_tag_end]
    hot_interval_idx = resp.content.find(b'name="missing_hot_retry_interval_hrs"')
    hot_interval_tag_end = resp.content.find(b"/>", hot_interval_idx)
    assert b'data-default-value="2"' in resp.content[hot_interval_idx:hot_interval_tag_end]
    assert b'data-default-checked="0"' in resp.content  # cutoff/upgrade defaults
    # Connection fields must NOT carry default attributes.
    assert b'name="name"' in resp.content
    assert b'name="url"' in resp.content
    name_segment_idx = resp.content.find(b'name="name"')
    name_tag_end = resp.content.find(b"/>", name_segment_idx)
    assert b"data-default-value" not in resp.content[name_segment_idx:name_tag_end]


def test_edit_form_default_and_live_value_are_independent(app: TestClient) -> None:
    _login(app)
    created = app.post(
        "/settings/instances",
        data={
            **_VALID_FORM,
            "batch_size": "50",
            "cooldown_days": "99",
            "missing_hot_retry_window_hrs": "24",
            "missing_hot_retry_interval_hrs": "3",
        },
        headers=csrf_headers(app),
    )
    assert created.status_code == 200

    resp = app.get("/settings/instances/1/edit")
    assert resp.status_code == 200
    # Live value reflects the saved configuration.
    assert b'value="50"' in resp.content
    assert b'value="99"' in resp.content
    assert b'value="24"' in resp.content
    assert b'value="3"' in resp.content
    # Default attributes continue to expose the Houndarr defaults.
    assert b'data-default-value="2"' in resp.content
    assert b'data-default-value="14"' in resp.content
    # Reset button is available in edit mode too.
    assert b'id="instance-reset-btn"' in resp.content


def test_create_instance_stores_sonarr_search_mode(app: TestClient) -> None:
    _login(app)
    form = {**_VALID_FORM, "sonarr_search_mode": "season_context"}
    app.post("/settings/instances", data=form, headers=csrf_headers(app))
    settings_resp = app.get("/settings")
    assert settings_resp.status_code == 200

    edit_resp = app.get("/settings/instances/1/edit")
    assert edit_resp.status_code == 200
    assert b'name="sonarr_search_mode"' in edit_resp.content
    assert b'value="season_context"' in edit_resp.content
    assert b"selected" in edit_resp.content


def test_create_radarr_forces_episode_search_mode(app: TestClient) -> None:
    _login(app)
    form = {
        **_VALID_FORM,
        "name": "My Radarr",
        "type": "radarr",
        "url": "http://radarr:7878",
        "sonarr_search_mode": "season_context",
    }
    app.post("/settings/instances", data=form, headers=csrf_headers(app))
    edit_resp = app.get("/settings/instances/1/edit")
    assert edit_resp.status_code == 200
    assert b'value="episode"' in edit_resp.content


def _selected(html: str, name: str) -> str:
    """Return the option the form shows as chosen in the *name* select."""
    select = re.search(rf'<select[^>]*name="{name}".*?</select>', html, re.S)
    assert select is not None, name
    chosen = re.findall(r'<option value="([^"]*)"\s+selected', select.group(0))
    assert len(chosen) == 1, f"{name}: {chosen}"
    return chosen[0]


_CUTOFF_MODES = {
    "sonarr": ("episode", "season_context"),
    "lidarr": ("album", "artist_context"),
    "readarr": ("book", "author_context"),
}


@pytest.mark.parametrize("app_type", _CUTOFF_MODES)
def test_cutoff_search_mode_saves_apart_from_the_other_passes(
    app: TestClient, app_type: str
) -> None:
    """Create and update store the mode, and the Edit form shows it (#1002)."""
    _login(app)
    per_item, grouped = _CUTOFF_MODES[app_type]
    cutoff_field = f"cutoff_{app_type}_search_mode"
    form = {**_VALID_FORM, "type": app_type}

    created = app.post(
        "/settings/instances", data={**form, cutoff_field: grouped}, headers=csrf_headers(app)
    )
    assert created.status_code == 200
    html = app.get("/settings/instances/1/edit").text
    assert _selected(html, cutoff_field) == grouped
    assert _selected(html, f"{app_type}_search_mode") == per_item
    assert _selected(html, f"upgrade_{app_type}_search_mode") == per_item

    updated = app.post(
        "/settings/instances/1",
        data={
            **form,
            "api_key": "__UNCHANGED__",
            cutoff_field: per_item,
            f"{app_type}_search_mode": grouped,
        },
        headers=csrf_headers(app),
    )
    assert updated.status_code == 200
    html = app.get("/settings/instances/1/edit").text
    assert _selected(html, cutoff_field) == per_item
    assert _selected(html, f"{app_type}_search_mode") == grouped


@pytest.mark.parametrize("app_type", ["radarr", "whisparr_v2", "whisparr_v3", "lidarr"])
def test_cutoff_search_mode_of_another_app_is_not_stored(app: TestClient, app_type: str) -> None:
    """The form posts every app's select, so only the chosen type's value counts."""
    _login(app)
    others = {
        f"cutoff_{name}_search_mode": grouped
        for name, (_, grouped) in _CUTOFF_MODES.items()
        if name != app_type
    }

    created = app.post(
        "/settings/instances",
        data={**_VALID_FORM, "type": app_type, **others},
        headers=csrf_headers(app),
    )

    assert created.status_code == 200, created.text
    html = app.get("/settings/instances/1/edit").text
    for name, (per_item, _) in _CUTOFF_MODES.items():
        assert _selected(html, f"cutoff_{name}_search_mode") == per_item
    assert "cutoff_whisparr_v2_search_mode" not in html


def test_connection_check_endpoint_success(app: TestClient) -> None:
    _login(app)
    resp = app.post(
        "/settings/instances/test-connection",
        data={"type": "sonarr", "url": "http://sonarr:8989", "api_key": "abc"},
        headers=csrf_headers(app),
    )
    assert resp.status_code == 200
    assert b"Connected to Sonarr v4.0.0" in resp.content


def test_connection_check_type_mismatch(app: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    """Selecting Radarr for a Sonarr URL should report the mismatch."""

    async def _sonarr_response(self: ArrClient) -> SystemStatus | None:
        return SystemStatus(app_name="Sonarr", version="4.0.0")

    monkeypatch.setattr(ArrClient, "ping", _sonarr_response)
    _login(app)
    resp = app.post(
        "/settings/instances/test-connection",
        data={"type": "radarr", "url": "http://sonarr:8989", "api_key": "abc"},
        headers=csrf_headers(app),
    )
    assert resp.status_code == 422
    assert b"Type mismatch" in resp.content
    assert b"Sonarr" in resp.content


def test_connection_check_appname_null(app: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    """Missing appName in system/status response should still succeed."""

    async def _no_appname(self: ArrClient) -> SystemStatus | None:
        return SystemStatus(version="4.0.0")

    monkeypatch.setattr(ArrClient, "ping", _no_appname)
    _login(app)
    resp = app.post(
        "/settings/instances/test-connection",
        data={"type": "sonarr", "url": "http://sonarr:8989", "api_key": "abc"},
        headers=csrf_headers(app),
    )
    assert resp.status_code == 200
    assert b"Connection successful" in resp.content


def test_connection_check_appname_unknown(app: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    """Unrecognized appName (e.g. a Readarr fork) should still succeed."""

    async def _fork_response(self: ArrClient) -> SystemStatus | None:
        return SystemStatus(app_name="Bookshelf", version="1.0.0")

    monkeypatch.setattr(ArrClient, "ping", _fork_response)
    _login(app)
    resp = app.post(
        "/settings/instances/test-connection",
        data={"type": "readarr", "url": "http://readarr:8787", "api_key": "abc"},
        headers=csrf_headers(app),
    )
    assert resp.status_code == 200
    assert b"Connected to Bookshelf" in resp.content


def test_connection_check_shows_the_refused_hostname(
    app: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The dialog gets the Allowed Hosts advice, escaped for HTML (#1028)."""
    request = httpx.Request("GET", "http://sonarr:8989/api/v3/system/status")
    refusal = httpx.Response(400, text="Bad Request - Invalid Hostname", request=request)

    async def _refused(self: ArrClient) -> SystemStatus:
        raise httpx.HTTPStatusError("400", request=request, response=refusal)

    monkeypatch.setattr(ArrClient, "ping", _refused)
    _login(app)
    resp = app.post(
        "/settings/instances/test-connection",
        data={"type": "sonarr", "url": "http://sonarr:8989", "api_key": "abc"},
        headers=csrf_headers(app),
    )
    assert resp.status_code == 422
    assert resp.headers["HX-Trigger"] == "houndarr-connection-test-failure"
    assert (
        "Sonarr refused the hostname &quot;sonarr&quot;. "
        "In Sonarr, add it to Allowed Hosts under Settings &gt; General"
    ) in resp.text


def test_create_rejects_type_mismatch(app: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    """Instance creation should be blocked if the remote app type mismatches."""

    async def _radarr_response(self: ArrClient) -> SystemStatus | None:
        return SystemStatus(app_name="Radarr", version="6.0.0")

    monkeypatch.setattr(ArrClient, "ping", _radarr_response)
    _login(app)
    form = {**_VALID_FORM, "type": "sonarr"}
    resp = app.post("/settings/instances", data=form, headers=csrf_headers(app))
    assert resp.status_code == 422
    assert b"Type mismatch" in resp.content


def test_connection_check_endpoint_invalid_type(app: TestClient) -> None:
    _login(app)
    resp = app.post(
        "/settings/instances/test-connection",
        data={"type": "plex", "url": "http://sonarr:8989", "api_key": "abc"},
        headers=csrf_headers(app),
    )
    assert resp.status_code == 422
    assert b"Invalid instance type" in resp.content


def test_create_instance_rejects_invalid_cutoff_controls(app: TestClient) -> None:
    _login(app)
    form = {**_VALID_FORM, "cutoff_batch_size": "0", "cutoff_cooldown_days": "-1"}
    resp = app.post("/settings/instances", data=form, headers=csrf_headers(app))
    assert resp.status_code == 422
    assert b"Cutoff Batch must" in resp.content


def test_create_instance_rejects_invalid_hot_retry_controls(app: TestClient) -> None:
    _login(app)
    form = {
        **_VALID_FORM,
        "missing_hot_retry_window_hrs": "24",
        "missing_hot_retry_interval_hrs": "0",
    }
    resp = app.post("/settings/instances", data=form, headers=csrf_headers(app))
    assert resp.status_code == 422
    assert b"Hot Retry Interval (hrs) must" in resp.content


def test_create_instance_rejects_negative_hot_retry_window(app: TestClient) -> None:
    _login(app)
    form = {**_VALID_FORM, "missing_hot_retry_window_hrs": "-1"}
    resp = app.post("/settings/instances", data=form, headers=csrf_headers(app))
    assert resp.status_code == 422
    assert b"Hot Retry Window (hrs) must" in resp.content


def test_update_instance_rejects_invalid_hot_retry_controls(app: TestClient) -> None:
    _login(app)
    create_resp = app.post("/settings/instances", data=_VALID_FORM, headers=csrf_headers(app))
    assert create_resp.status_code == 200

    form = {
        **_VALID_FORM,
        "api_key": "__UNCHANGED__",
        "missing_hot_retry_window_hrs": "12",
        "missing_hot_retry_interval_hrs": "0",
    }
    resp = app.post("/settings/instances/1", data=form, headers=csrf_headers(app))
    assert resp.status_code == 422
    assert b"Hot Retry Interval (hrs) must" in resp.content


def _assert_settings_refusal(resp: Response, message: str) -> None:
    """A refused setting shows in the dialog and leaves the tested connection verified."""
    assert resp.status_code == 422
    assert resp.headers["HX-Retarget"] == "#instance-connection-status"
    assert "HX-Trigger" not in resp.headers
    assert message.encode() in resp.content


def _assert_connection_refusal(resp: Response, message: str) -> None:
    """A refused connection shows in the dialog and asks for a new test."""
    assert resp.status_code == 422
    assert resp.headers["HX-Retarget"] == "#instance-connection-status"
    assert resp.headers["HX-Trigger"] == "houndarr-connection-test-failure"
    assert message.encode() in resp.content


@pytest.mark.parametrize(
    ("field", "value", "message"),
    [
        (
            "upgrade_series_window_size",
            "0",
            "Upgrade Series Window (per cycle) must be at least 1.",
        ),
        (
            "upgrade_series_window_size",
            "101",
            "Upgrade Series Window (per cycle) must be 100 or less.",
        ),
        ("sleep_interval_mins", "0", "Sleep (minutes) must be at least 1."),
        ("batch_size", "251", "Batch Size must be 250 or less."),
        ("sleep_interval_mins", str(2**63), "Sleep (minutes) must be 525600 or less."),
        ("queue_limit", str(-(2**63) - 1), "Queue Limit must be 0 or greater."),
    ],
)
def test_create_and_update_reject_out_of_range_numbers(
    app: TestClient, field: str, value: str, message: str
) -> None:
    """Server-side bounds hold for crafted posts on both create and edit."""
    _login(app)
    created = app.post(
        "/settings/instances", data={**_VALID_FORM, "name": "Kept"}, headers=csrf_headers(app)
    )
    assert created.status_code == 200

    _assert_settings_refusal(
        app.post(
            "/settings/instances", data={**_VALID_FORM, field: value}, headers=csrf_headers(app)
        ),
        message,
    )
    _assert_settings_refusal(
        app.post(
            "/settings/instances/1",
            data={**_VALID_FORM, "api_key": "__UNCHANGED__", field: value},
            headers=csrf_headers(app),
        ),
        message,
    )

    assert b"My Sonarr" not in app.get("/settings").content
    stored = {
        "upgrade_series_window_size": "5",
        "sleep_interval_mins": "30",
        "batch_size": "2",
        "queue_limit": "0",
    }
    edit = app.get("/settings/instances/1/edit").content.decode()
    assert _input_value(edit, field) == stored[field]


_NUMBER_FIELDS = sorted(
    name
    for name, param in inspect.signature(
        instance_submit._validate_form, eval_str=True
    ).parameters.items()
    if param.annotation is int
)


@pytest.mark.parametrize("field", _NUMBER_FIELDS)
def test_create_and_update_check_every_number_field(app: TestClient, field: str) -> None:
    """Both routes pass each posted number to the server check (#916)."""
    _login(app)
    created = app.post(
        "/settings/instances", data={**_VALID_FORM, "name": "Kept"}, headers=csrf_headers(app)
    )
    assert created.status_code == 200
    before = _input_value(app.get("/settings/instances/1/edit").content.decode(), field)

    for url, extra in (
        ("/settings/instances", {}),
        ("/settings/instances/1", {"api_key": "__UNCHANGED__"}),
    ):
        resp = app.post(
            url, data={**_VALID_FORM, **extra, field: str(2**63)}, headers=csrf_headers(app)
        )
        _assert_settings_refusal(resp, " or less.")

    assert b"My Sonarr" not in app.get("/settings").content
    after = _input_value(app.get("/settings/instances/1/edit").content.decode(), field)
    assert after == before


_SAVE_ROUTES = (
    ("/settings/instances", {}),
    ("/settings/instances/1", {"api_key": "__UNCHANGED__"}),
)


@pytest.mark.parametrize(
    ("field", "value", "message"),
    [
        ("allowed_time_window", "nonsense", "Invalid time range format."),
        ("search_order", "sideways", "Invalid search order."),
        ("sonarr_search_mode", "sideways", "Invalid Sonarr search mode."),
        ("cutoff_sonarr_search_mode", "sideways", "Invalid Sonarr search mode."),
        ("upgrade_sonarr_search_mode", "sideways", "Invalid Sonarr search mode."),
        ("tag_filter_include", "x" * 65, "Tag Filter · Include: each label must be"),
        ("tag_filter_upgrade_exclude", "x" * 65, "Upgrade Tag Exclude: each label must be"),
    ],
)
def test_refused_setting_keeps_the_tested_connection(
    app: TestClient, field: str, value: str, message: str
) -> None:
    """Only a connection refusal makes the dialog ask for a new connection test (#931)."""
    _login(app)
    created = app.post(
        "/settings/instances", data={**_VALID_FORM, "name": "Kept"}, headers=csrf_headers(app)
    )
    assert created.status_code == 200

    for url, extra in _SAVE_ROUTES:
        resp = app.post(url, data={**_VALID_FORM, **extra, field: value}, headers=csrf_headers(app))
        _assert_settings_refusal(resp, message)


@pytest.mark.parametrize(
    ("overrides", "message"),
    [
        ({"type": "bogus"}, "Invalid instance type."),
        ({"url": "ftp://sonarr:8989"}, "is not allowed. Use http:// or https://."),
        ({"connection_verified": "false"}, "Test connection successfully before"),
    ],
)
def test_refused_connection_asks_for_a_new_test(
    app: TestClient, overrides: dict[str, str], message: str
) -> None:
    _login(app)
    created = app.post(
        "/settings/instances", data={**_VALID_FORM, "name": "Kept"}, headers=csrf_headers(app)
    )
    assert created.status_code == 200

    for url, extra in _SAVE_ROUTES:
        resp = app.post(url, data={**_VALID_FORM, **extra, **overrides}, headers=csrf_headers(app))
        _assert_connection_refusal(resp, message)


@pytest.mark.parametrize(
    ("status", "message"),
    [
        (httpx.ConnectError("refused"), "Connection test failed. Re-test before"),
        (SystemStatus(app_name="Radarr", version="6.0.0"), "Type mismatch"),
    ],
)
def test_remote_refusal_asks_for_a_new_test(
    app: TestClient,
    monkeypatch: pytest.MonkeyPatch,
    status: SystemStatus | httpx.ConnectError,
    message: str,
) -> None:
    _login(app)
    created = app.post(
        "/settings/instances", data={**_VALID_FORM, "name": "Kept"}, headers=csrf_headers(app)
    )
    assert created.status_code == 200

    async def _ping(self: ArrClient) -> SystemStatus:
        if isinstance(status, httpx.ConnectError):
            raise status
        return status

    monkeypatch.setattr(ArrClient, "ping", _ping)
    for url, extra in _SAVE_ROUTES:
        resp = app.post(url, data={**_VALID_FORM, **extra}, headers=csrf_headers(app))
        _assert_connection_refusal(resp, message)


def test_test_connection_for_a_deleted_instance_shows_in_the_dialog(app: TestClient) -> None:
    """422 is the only error htmx-config swaps; a 404 left the old status and a toast (#931)."""
    _login(app)
    resp = app.post(
        "/settings/instances/test-connection",
        data={
            "type": "sonarr",
            "url": "http://sonarr:8989",
            "api_key": "__UNCHANGED__",
            "instance_id": "9999",
        },
        headers=csrf_headers(app),
    )
    assert resp.status_code == 422
    assert resp.headers["HX-Trigger"] == "houndarr-connection-test-failure"
    assert b"Instance not found." in resp.content


def test_create_and_update_hot_retry_controls_round_trip(app: TestClient) -> None:
    _login(app)
    form = {
        **_VALID_FORM,
        "missing_hot_retry_window_hrs": "24",
        "missing_hot_retry_interval_hrs": "2",
    }
    create_resp = app.post("/settings/instances", data=form, headers=csrf_headers(app))
    assert create_resp.status_code == 200

    edit_resp = app.get("/settings/instances/1/edit")
    assert edit_resp.status_code == 200
    assert b'name="missing_hot_retry_window_hrs"' in edit_resp.content
    assert b'value="24"' in edit_resp.content
    assert b'value="2"' in edit_resp.content

    updated = {
        **_VALID_FORM,
        "api_key": "__UNCHANGED__",
        "missing_hot_retry_window_hrs": "12",
        "missing_hot_retry_interval_hrs": "3",
    }
    update_resp = app.post("/settings/instances/1", data=updated, headers=csrf_headers(app))
    assert update_resp.status_code == 200

    refreshed = app.get("/settings/instances/1/edit")
    assert refreshed.status_code == 200
    assert b'value="12"' in refreshed.content
    assert b'value="3"' in refreshed.content


def test_password_change_success(app: TestClient) -> None:
    _login(app)
    resp = app.post(
        "/settings/account/password",
        data={
            "current_password": "ValidPass1!",
            "new_password": "BetterPass2!",
            "new_password_confirm": "BetterPass2!",
        },
        headers={**csrf_headers(app), "HX-Request": "true"},
    )
    assert resp.status_code == 200
    assert b"Password updated successfully" in resp.content
    assert b'id="admin-security"' in resp.content

    app.post("/logout", headers=csrf_headers(app))
    login_resp = app.post(
        "/login",
        data={"username": "admin", "password": "BetterPass2!"},
        follow_redirects=False,
    )
    assert login_resp.status_code == 303


def test_password_change_requires_correct_current_password(app: TestClient) -> None:
    _login(app)
    resp = app.post(
        "/settings/account/password",
        data={
            "current_password": "WrongPass1!",
            "new_password": "AnotherGoodPass2!",
            "new_password_confirm": "AnotherGoodPass2!",
        },
        headers=csrf_headers(app),
    )
    assert resp.status_code == 422
    error_message = b"Current password is incorrect"
    assert resp.content.count(error_message) > 0
    assert b'id="admin-security"' in resp.content


def test_password_change_requires_matching_confirmation(app: TestClient) -> None:
    _login(app)
    resp = app.post(
        "/settings/account/password",
        data={
            "current_password": "ValidPass1!",
            "new_password": "AnotherGoodPass2!",
            "new_password_confirm": "MismatchPass2!",
        },
        headers=csrf_headers(app),
    )
    assert resp.status_code == 422
    assert b"New passwords do not match" in resp.content
    assert b'id="admin-security"' in resp.content


def test_password_change_htmx(app: TestClient) -> None:
    """Password change via HTMX returns success message."""
    _login(app)
    resp = app.post(
        "/settings/account/password",
        data={
            "current_password": "ValidPass1!",
            "new_password": "BetterPass2!",
            "new_password_confirm": "BetterPass2!",
        },
        headers={**csrf_headers(app), "HX-Request": "true"},
    )
    assert resp.status_code == 200
    assert b"Password updated successfully" in resp.content


def test_password_change_sets_hx_refresh_header(app: TestClient) -> None:
    """After rotation the response body still embeds the OLD csrf_token
    (it was rendered before create_session ran) and app.js stamps
    hx-headers once at page load. HX-Refresh forces the tab to reload so
    the new cookies populate every form and the body attribute alike.
    """
    _login(app)
    resp = app.post(
        "/settings/account/password",
        data={
            "current_password": "ValidPass1!",
            "new_password": "BetterPass2!",
            "new_password_confirm": "BetterPass2!",
        },
        headers={**csrf_headers(app), "HX-Request": "true"},
    )
    assert resp.status_code == 200
    assert resp.headers.get("HX-Refresh") == "true"


def test_password_change_invalidates_prior_session_cookie(app: TestClient) -> None:
    """Old session cookies stop validating after rotate_session_secret.

    Models the stolen-cookie scenario: an attacker holds a valid session
    cookie; the admin changes their password; the attacker's cookie must
    not validate against the next protected request.
    """
    from houndarr.auth import SESSION_COOKIE_NAME

    _login(app)
    old_session = app.cookies.get(SESSION_COOKIE_NAME)
    assert old_session, "login did not issue a session cookie"

    resp = app.post(
        "/settings/account/password",
        data={
            "current_password": "ValidPass1!",
            "new_password": "BetterPass2!",
            "new_password_confirm": "BetterPass2!",
        },
        headers=csrf_headers(app),
    )
    assert resp.status_code == 200

    # Pin only the OLD cookie back; the serializer has rotated so the old
    # signature is no longer verifiable and the middleware must redirect
    # to /login instead of serving the protected page.
    app.cookies.clear()
    app.cookies.set(SESSION_COOKIE_NAME, old_session)
    resp = app.get("/settings", follow_redirects=False)
    assert resp.status_code == 302
    assert resp.headers["location"].endswith("/login")


def test_password_change_rate_limit_returns_429_after_five_bad_attempts(
    app: TestClient,
) -> None:
    """Six failed attempts from one IP must trip the shared /login bucket.

    Guards the rate-limit wiring: a session-compromised attacker trying
    to brute-force the current password through /settings/account/password
    gets the same 5-per-60s ceiling as /login.
    """
    _login(app)
    wrong = {
        "current_password": "WrongPass1!",
        "new_password": "AnotherGoodPass2!",
        "new_password_confirm": "AnotherGoodPass2!",
    }
    for _ in range(5):
        resp = app.post(
            "/settings/account/password",
            data=wrong,
            headers=csrf_headers(app),
        )
        assert resp.status_code == 422

    resp = app.post(
        "/settings/account/password",
        data=wrong,
        headers=csrf_headers(app),
    )
    assert resp.status_code == 429
    assert b"Too many password attempts" in resp.content
    # app.js swaps a 429 into the page only when it carries this marker.
    assert resp.headers["X-Houndarr-Swap-Error"] == "true"


# ---------------------------------------------------------------------------
# allowed_time_window validation on create + update
# ---------------------------------------------------------------------------


def test_create_accepts_valid_time_window(app: TestClient) -> None:
    _login(app)
    form = {**_VALID_FORM, "allowed_time_window": "09:00-23:00"}
    resp = app.post("/settings/instances", data=form, headers=csrf_headers(app))
    assert resp.status_code == 200


def test_create_rejects_malformed_time_window(app: TestClient) -> None:
    _login(app)
    form = {**_VALID_FORM, "allowed_time_window": "9:00-bogus"}
    resp = app.post("/settings/instances", data=form, headers=csrf_headers(app))
    assert resp.status_code == 422
    assert b"Invalid time range" in resp.content


def test_create_rejects_out_of_range_hour(app: TestClient) -> None:
    _login(app)
    form = {**_VALID_FORM, "allowed_time_window": "25:00-26:00"}
    resp = app.post("/settings/instances", data=form, headers=csrf_headers(app))
    assert resp.status_code == 422
    assert b"Out-of-range" in resp.content


def test_create_persists_time_window_through_round_trip(app: TestClient) -> None:
    """A valid window should survive round-trip to the DB and reappear in the edit form."""
    _login(app)
    form = {**_VALID_FORM, "allowed_time_window": "22:00-06:00"}
    create_resp = app.post("/settings/instances", data=form, headers=csrf_headers(app))
    assert create_resp.status_code == 200

    # The first (and only) instance in this test DB has id=1.
    edit_resp = app.get("/settings/instances/1/edit")
    assert edit_resp.status_code == 200
    # The form must pre-fill the value.
    assert b'value="22:00-06:00"' in edit_resp.content


def test_create_canonicalizes_whitespace_and_stores_normalized_form(
    app: TestClient,
) -> None:
    """Inner whitespace around the comma should be normalized out on save."""
    _login(app)
    form = {
        **_VALID_FORM,
        "allowed_time_window": "  09:00-12:00 , 14:00-22:00  ",
    }
    create_resp = app.post("/settings/instances", data=form, headers=csrf_headers(app))
    assert create_resp.status_code == 200

    edit_resp = app.get("/settings/instances/1/edit")
    assert b'value="09:00-12:00,14:00-22:00"' in edit_resp.content


def test_update_rejects_malformed_time_window(app: TestClient) -> None:
    """Updating with an invalid window is a 422 and leaves the old value intact."""
    _login(app)
    # First create a valid instance.
    create_resp = app.post(
        "/settings/instances",
        data={**_VALID_FORM, "allowed_time_window": "09:00-18:00"},
        headers=csrf_headers(app),
    )
    assert create_resp.status_code == 200

    # Now try to update with a bogus spec.
    bad_form = {**_VALID_FORM, "allowed_time_window": "not-a-window"}
    update_resp = app.post("/settings/instances/1", data=bad_form, headers=csrf_headers(app))
    assert update_resp.status_code == 422
    assert b"Invalid time range" in update_resp.content

    # The stored value must still be the original.
    edit_resp = app.get("/settings/instances/1/edit")
    assert b'value="09:00-18:00"' in edit_resp.content


# ---------------------------------------------------------------------------
# search_order (#394)
# ---------------------------------------------------------------------------


def _option_selected(content: bytes, value: str) -> bool:
    """Return True when `<option value="{value}" ... selected ...>` appears in *content*.

    Matches `selected` strictly inside the opening tag of the target option so
    that "option exists" and "something else is selected" cannot both be true
    simultaneously and pass the assertion.
    """
    import re

    pattern = rb'<option\s+value="' + re.escape(value).encode("ascii") + rb'"[^>]*\sselected\b'
    return re.search(pattern, content) is not None


def test_add_form_preselects_random_by_default(app: TestClient) -> None:
    """A fresh Add Instance form pre-selects Random.

    Regression guard for the case where ``_blank_instance()`` or the Instance
    dataclass default silently falls back to chronological.  A real browser
    submits the selected option's ``value``; if this renders chronological,
    new instances get chronological persisted without user interaction.
    """
    _login(app)
    resp = app.get("/settings/instances/add-form")
    assert resp.status_code == 200
    assert b'name="search_order"' in resp.content
    assert _option_selected(resp.content, "random"), resp.content
    assert not _option_selected(resp.content, "chronological")


def test_create_instance_accepts_random_search_order(app: TestClient) -> None:
    _login(app)
    form = {**_VALID_FORM, "search_order": "random"}
    resp = app.post("/settings/instances", data=form, headers=csrf_headers(app))
    assert resp.status_code == 200
    edit = app.get("/settings/instances/1/edit")
    assert b'name="search_order"' in edit.content
    assert _option_selected(edit.content, "random"), edit.content


def test_create_instance_defaults_to_random(app: TestClient) -> None:
    _login(app)
    resp = app.post("/settings/instances", data=_VALID_FORM, headers=csrf_headers(app))
    assert resp.status_code == 200
    edit = app.get("/settings/instances/1/edit")
    assert _option_selected(edit.content, "random"), edit.content


def test_create_instance_rejects_invalid_search_order(app: TestClient) -> None:
    _login(app)
    form = {**_VALID_FORM, "search_order": "backwards"}
    resp = app.post("/settings/instances", data=form, headers=csrf_headers(app))
    assert resp.status_code == 422
    assert b"Invalid search order" in resp.content


def test_update_instance_toggles_search_order(app: TestClient) -> None:
    _login(app)
    app.post("/settings/instances", data=_VALID_FORM, headers=csrf_headers(app))

    update_form = {**_VALID_FORM, "search_order": "random"}
    resp = app.post("/settings/instances/1", data=update_form, headers=csrf_headers(app))
    assert resp.status_code == 200

    edit = app.get("/settings/instances/1/edit")
    assert _option_selected(edit.content, "random")

    revert = app.post(
        "/settings/instances/1",
        data={**_VALID_FORM, "search_order": "chronological"},
        headers=csrf_headers(app),
    )
    assert revert.status_code == 200
    edit_after = app.get("/settings/instances/1/edit")
    assert _option_selected(edit_after.content, "chronological")


# ---------------------------------------------------------------------------
# Tag filters (#637, #833)
# ---------------------------------------------------------------------------

_TOO_LONG_LABEL = "a" * 65
_TOO_MANY_LABELS = ",".join(f"t{i}" for i in range(33))


@pytest.mark.parametrize("path", ["create", "update"])
@pytest.mark.parametrize(
    ("field", "raw", "message"),
    [
        (
            "tag_filter_include",
            _TOO_LONG_LABEL,
            "Tag Filter · Include: each label must be 64 characters or fewer.",
        ),
        ("tag_filter_include", _TOO_MANY_LABELS, "Tag Filter · Include: at most 32 tags allowed."),
        (
            "tag_filter_exclude",
            _TOO_LONG_LABEL,
            "Tag Filter · Exclude: each label must be 64 characters or fewer.",
        ),
        ("tag_filter_exclude", _TOO_MANY_LABELS, "Tag Filter · Exclude: at most 32 tags allowed."),
    ],
)
def test_instance_wide_tag_filter_errors_unchanged(
    app: TestClient, path: str, field: str, raw: str, message: str
) -> None:
    _login(app)
    target = "/settings/instances"
    if path == "update":
        created = app.post(target, data=_VALID_FORM, headers=csrf_headers(app))
        assert created.status_code == 200
        target = "/settings/instances/1"

    resp = app.post(target, data={**_VALID_FORM, field: raw}, headers=csrf_headers(app))

    assert resp.status_code == 422
    assert resp.text == f'<span class="text-xs text-red-400">{message}</span>'


def test_add_form_every_tip_ref_has_a_template(app: TestClient) -> None:
    """A tooltip trigger whose template is missing opens an empty panel."""
    import re

    _login(app)
    html = app.get("/settings/instances/add-form").text

    refs = set(re.findall(r'data-tip-ref="([^"]+)"', html))
    templates = set(re.findall(r'<template id="tip-([^"]+)"', html))
    assert refs
    assert refs <= templates, refs - templates


@pytest.mark.parametrize("path", ["/settings/instances/add-form", "/settings/help"])
def test_help_texts_use_no_terms_from_the_code(app: TestClient, path: str) -> None:
    """The reader of a tooltip or the help page has never seen the source."""
    _login(app)
    html = app.get(path, headers={"HX-Request": "true"}).text
    text = re.sub(r"<[^>]+>", " ", re.sub(r"<(svg|script|style)\b.*?</\1>", "", html, flags=re.S))
    assert "Batch Size" in text

    terms = (
        r"pass(?:es)?|dispatch\w*|commands?|endpoints?|budgets?|backlogs?|offsets?|clamp\w*"
        r"|snapshots?|cadence|\w+Search"
    )
    assert re.findall(rf"[^.]*\b(?:{terms})\b[^.]*", text, flags=re.I) == []


_PER_PASS_TAG_FIELDS = {
    "missing": ("tag_filter_missing_exclude", "e.g. no-backfill"),
    "cutoff": ("tag_filter_cutoff_exclude", "e.g. no-upgrade"),
    "upgrade": ("tag_filter_upgrade_exclude", "e.g. no-upgrade"),
}


def _input_tag(html: str, name: str) -> str:
    import re

    match = re.search(rf'<input[^>]*\sname="{name}"[^>]*/>', html)
    assert match is not None, name
    return match.group(0)


def _input_value(html: str, name: str) -> str:
    import re

    match = re.search(r'\svalue="([^"]*)"', _input_tag(html, name))
    assert match is not None, name
    return match.group(1)


@pytest.mark.parametrize("kind", list(_PER_PASS_TAG_FIELDS))
def test_add_form_renders_per_pass_tag_exclude_field(app: TestClient, kind: str) -> None:
    _login(app)
    html = app.get("/settings/instances/add-form").text
    name, placeholder = _PER_PASS_TAG_FIELDS[kind]
    title = kind.capitalize()

    tag = _input_tag(html, name)
    assert 'type="text"' in tag
    assert f'placeholder="{placeholder}"' in tag
    assert ' value=""' in tag
    assert 'data-default-value=""' in tag
    assert f">{title} Tag Exclude<button" in html
    assert f'data-tip-ref="{name}"' in html
    assert f'<template id="tip-{name}">' in html
    assert f'<p class="tip__eyebrow">{title} tag exclude</p>' in html
    assert (
        f"<p>{title} searches also skip items that have any of these tags, on top of "
        "Tag Filter · Exclude. Separate tags with commas." in html
    )
    assert (
        f'<p class="mt-1.5 text-xs text-slate-600">{title} searches also skip items that have '
        "any of these tags. Separate tags with commas. Blank = nothing extra is skipped.</p>"
        in html
    )


def test_add_form_places_per_pass_tag_excludes_in_their_sections(app: TestClient) -> None:
    _login(app)
    html = app.get("/settings/instances/add-form").text

    def at(marker: str) -> int:
        return html.index(marker)

    assert (
        at('name="tag_filter_exclude"')
        < at('name="tag_filter_missing_exclude"')
        < at('name="search_order"')
    )
    assert (
        at("Cutoff Upgrades</h4>")
        < at('name="cutoff_hourly_cap"')
        < at('name="tag_filter_cutoff_exclude"')
        < at("Library Upgrades</h4>")
    )
    assert (
        at('name="upgrade_hourly_cap"')
        < at('name="tag_filter_upgrade_exclude"')
        < at('name="upgrade_series_window_size"')
    )


def test_create_and_update_per_pass_tag_excludes_round_trip(app: TestClient) -> None:
    _login(app)
    created = app.post(
        "/settings/instances",
        data={
            **_VALID_FORM,
            "tag_filter_exclude": " Skip ",
            "tag_filter_missing_exclude": "No-Backfill, no-backfill ,",
            "tag_filter_cutoff_exclude": " No-Upgrade ,SD-Keep",
            "tag_filter_upgrade_exclude": "4K-HDR,, Keep-Original",
        },
        headers=csrf_headers(app),
    )
    assert created.status_code == 200

    edit = app.get("/settings/instances/1/edit").text
    assert _input_value(edit, "tag_filter_exclude") == "skip"
    assert _input_value(edit, "tag_filter_missing_exclude") == "no-backfill"
    assert _input_value(edit, "tag_filter_cutoff_exclude") == "no-upgrade,sd-keep"
    assert _input_value(edit, "tag_filter_upgrade_exclude") == "4k-hdr,keep-original"
    for name, _ in _PER_PASS_TAG_FIELDS.values():
        assert 'data-default-value=""' in _input_tag(edit, name)

    updated = app.post(
        "/settings/instances/1",
        data={
            **_VALID_FORM,
            "api_key": "__UNCHANGED__",
            "tag_filter_exclude": "skip",
            "tag_filter_missing_exclude": "",
            "tag_filter_cutoff_exclude": "Only-Cutoff",
            "tag_filter_upgrade_exclude": " Only-Upgrade ",
        },
        headers=csrf_headers(app),
    )
    assert updated.status_code == 200

    edit = app.get("/settings/instances/1/edit").text
    assert _input_value(edit, "tag_filter_exclude") == "skip"
    assert _input_value(edit, "tag_filter_missing_exclude") == ""
    assert _input_value(edit, "tag_filter_cutoff_exclude") == "only-cutoff"
    assert _input_value(edit, "tag_filter_upgrade_exclude") == "only-upgrade"


@pytest.mark.parametrize("kind", list(_PER_PASS_TAG_FIELDS))
@pytest.mark.parametrize(
    ("raw", "problem"),
    [
        (_TOO_LONG_LABEL, "each label must be 64 characters or fewer."),
        (_TOO_MANY_LABELS, "at most 32 tags allowed."),
    ],
)
def test_create_rejects_invalid_per_pass_tag_exclude(
    app: TestClient, kind: str, raw: str, problem: str
) -> None:
    _login(app)
    name, _ = _PER_PASS_TAG_FIELDS[kind]
    resp = app.post(
        "/settings/instances", data={**_VALID_FORM, name: raw}, headers=csrf_headers(app)
    )
    assert resp.status_code == 422
    assert resp.text == (
        f'<span class="text-xs text-red-400">{kind.capitalize()} Tag Exclude: {problem}</span>'
    )
    assert app.get("/settings/instances/1/edit").status_code == 404


@pytest.mark.parametrize("kind", list(_PER_PASS_TAG_FIELDS))
def test_update_rejects_invalid_per_pass_tag_exclude(app: TestClient, kind: str) -> None:
    _login(app)
    name, _ = _PER_PASS_TAG_FIELDS[kind]
    created = app.post(
        "/settings/instances", data={**_VALID_FORM, name: "keep-me"}, headers=csrf_headers(app)
    )
    assert created.status_code == 200

    resp = app.post(
        "/settings/instances/1",
        data={**_VALID_FORM, "api_key": "__UNCHANGED__", name: _TOO_LONG_LABEL},
        headers=csrf_headers(app),
    )
    assert resp.status_code == 422
    assert resp.text == (
        f'<span class="text-xs text-red-400">{kind.capitalize()} Tag Exclude: '
        "each label must be 64 characters or fewer.</span>"
    )
    assert _input_value(app.get("/settings/instances/1/edit").text, name) == "keep-me"
