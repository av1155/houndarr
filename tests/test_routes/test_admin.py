"""Integration tests for /settings/admin/* routes in both auth modes."""

from __future__ import annotations

import sqlite3
from collections.abc import AsyncGenerator, Generator
from contextlib import closing
from pathlib import Path
from unittest.mock import AsyncMock

import pytest
import pytest_asyncio
from fastapi.testclient import TestClient

import houndarr.auth as _auth_mod
from houndarr.auth import CSRF_COOKIE_NAME
from houndarr.clients._wire_models import SystemStatus
from houndarr.clients.base import ArrClient
from houndarr.config import (
    DEFAULT_BATCH_SIZE,
    DEFAULT_SLEEP_INTERVAL_MINUTES,
    AppSettings,
    bootstrap_settings,
)
from houndarr.database import get_db
from houndarr.services.instances import update_instance
from tests.conftest import csrf_headers

# ---------------------------------------------------------------------------
# Shared fixtures / helpers
# ---------------------------------------------------------------------------

_TRUSTED_IP = "172.18.0.5"
_AUTH_HEADER = "Remote-User"
_AUTH_USER = "alice"


@pytest.fixture(autouse=True)
def _mock_connection_ping(monkeypatch: pytest.MonkeyPatch) -> None:
    """Instance creation below calls ArrClient.ping during the route flow."""

    async def _always_ok(self: ArrClient) -> SystemStatus | None:
        name = type(self).__name__.replace("Client", "")
        return SystemStatus(app_name=name, version="4.0.0")

    monkeypatch.setattr(ArrClient, "ping", _always_ok)


def _login(client: TestClient) -> None:
    """Complete setup + login so subsequent builtin requests are authenticated."""
    client.post(
        "/setup",
        data={
            "username": "admin",
            "password": "ValidPass1!",
            "password_confirm": "ValidPass1!",
        },
    )
    client.post("/login", data={"username": "admin", "password": "ValidPass1!"})


def _proxy_csrf(client: TestClient) -> str:
    """Prime the CSRF cookie in proxy mode and return its value."""
    client.get("/", headers={_AUTH_HEADER: _AUTH_USER})
    return client.cookies.get(CSRF_COOKIE_NAME) or ""


# ---------------------------------------------------------------------------
# Proxy-mode fixtures mirror tests/test_proxy_auth.py
# ---------------------------------------------------------------------------


@pytest.fixture()
def proxy_settings(tmp_data_dir: str) -> AppSettings:
    settings = bootstrap_settings(
        data_dir=tmp_data_dir,
        auth_mode="proxy",
        auth_proxy_header=_AUTH_HEADER,
        trusted_proxies=_TRUSTED_IP,
    )
    _auth_mod.reset_auth_caches()
    return settings


@pytest.fixture()
def proxy_app(proxy_settings: AppSettings) -> Generator[TestClient]:
    from houndarr.app import create_app

    application = create_app()
    original_app = application

    async def _patched_app(scope, receive, send):  # type: ignore[no-untyped-def]
        if scope["type"] == "http":
            scope["client"] = (_TRUSTED_IP, 0)
        await original_app(scope, receive, send)

    with TestClient(_patched_app, raise_server_exceptions=True) as client:
        yield client


# ---------------------------------------------------------------------------
# Unauth / CSRF guards (builtin)
# ---------------------------------------------------------------------------


_ADMIN_POSTS = [
    "/settings/admin/reset-instances",
    "/settings/admin/clear-logs",
    "/settings/admin/factory-reset",
]


@pytest.mark.parametrize("path", _ADMIN_POSTS)
def test_admin_post_redirects_unauthenticated(app: TestClient, path: str) -> None:
    resp = app.post(path, follow_redirects=False)
    assert resp.status_code in {302, 303}


@pytest.mark.parametrize("path", _ADMIN_POSTS)
def test_admin_post_requires_csrf(app: TestClient, path: str) -> None:
    _login(app)
    # No X-CSRF-Token header → middleware rejects.
    resp = app.post(path, follow_redirects=False)
    assert resp.status_code == 403


# ---------------------------------------------------------------------------
# Reset all instance settings
# ---------------------------------------------------------------------------


_VALID_INSTANCE = {
    "name": "My Sonarr",
    "type": "sonarr",
    "url": "http://sonarr:8989",
    "api_key": "test-api-key",
    "sonarr_search_mode": "episode",
    "connection_verified": "true",
}


def test_reset_instances_happy_path(app: TestClient) -> None:
    _login(app)
    # Create an instance with a non-default batch_size so we can observe the reset.
    app.post(
        "/settings/instances",
        data={**_VALID_INSTANCE, "batch_size": "99"},
        headers=csrf_headers(app),
    )
    resp = app.post(
        "/settings/admin/reset-instances",
        headers=csrf_headers(app),
    )
    assert resp.status_code == 200
    assert b"Policy settings reset" in resp.content


def test_reset_instances_no_instances_returns_flash(app: TestClient) -> None:
    _login(app)
    resp = app.post(
        "/settings/admin/reset-instances",
        headers=csrf_headers(app),
    )
    assert resp.status_code == 200
    assert b"No instances configured" in resp.content
    # The table body partial has no empty-state row, so swapping it in would blank the table.
    assert b"hx-swap-oob" not in resp.content


def _abort_writes(db_path: Path, trigger_sql: str) -> None:
    with closing(sqlite3.connect(db_path)) as conn:
        conn.execute(trigger_sql)
        conn.commit()


def test_reset_instances_refreshes_instance_table(app: TestClient) -> None:
    _login(app)
    app.post(
        "/settings/instances",
        data={**_VALID_INSTANCE, "batch_size": "99"},
        headers=csrf_headers(app),
    )
    resp = app.post("/settings/admin/reset-instances", headers=csrf_headers(app))

    assert resp.status_code == 200
    oob = resp.text.split('hx-swap-oob="innerHTML:#instance-tbody"', 1)
    assert len(oob) == 2
    assert "My Sonarr" in oob[1]
    assert f"{DEFAULT_BATCH_SIZE} / {DEFAULT_SLEEP_INTERVAL_MINUTES}m" in oob[1]
    assert "99 /" not in oob[1]


def test_reset_instances_lists_rows_after_its_last_await(
    app: TestClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The refreshed table replaces every row shown by then, so it holds a change made meanwhile."""
    _login(app)
    app.post(
        "/settings/instances",
        data={**_VALID_INSTANCE, "batch_size": "99"},
        headers=csrf_headers(app),
    )
    master_key = app.app.state.master_key  # type: ignore[attr-defined]

    async def _ids_after_rename() -> set[int]:
        await update_instance(1, master_key=master_key, name="Renamed during reset")
        return set()

    monkeypatch.setattr("houndarr.routes.admin.active_error_instance_ids", _ids_after_rename)

    resp = app.post("/settings/admin/reset-instances", headers=csrf_headers(app))

    assert resp.status_code == 200
    oob = resp.text.split('hx-swap-oob="innerHTML:#instance-tbody"', 1)
    assert len(oob) == 2
    assert "Renamed during reset" in oob[1]


def test_reset_instances_reports_success_when_table_refresh_fails(
    app: TestClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _login(app)
    app.post(
        "/settings/instances",
        data={**_VALID_INSTANCE, "batch_size": "99"},
        headers=csrf_headers(app),
    )
    monkeypatch.setattr(
        "houndarr.routes.admin.active_error_instance_ids",
        AsyncMock(side_effect=RuntimeError("read failed")),
    )

    resp = app.post("/settings/admin/reset-instances", headers=csrf_headers(app))

    assert resp.status_code == 200
    assert 'data-admin-flash-tone="success"' in resp.text
    assert "hx-swap-oob" not in resp.text
    assert f"{DEFAULT_BATCH_SIZE} / {DEFAULT_SLEEP_INTERVAL_MINUTES}m" in app.get("/settings").text


def test_reset_instances_failure_returns_danger_flash_and_changes_nothing(
    app: TestClient,
    test_settings: AppSettings,
) -> None:
    _login(app)
    app.post(
        "/settings/instances",
        data={**_VALID_INSTANCE, "batch_size": "99"},
        headers=csrf_headers(app),
    )
    _abort_writes(
        test_settings.db_path,
        "CREATE TRIGGER fail_reset BEFORE UPDATE ON instances"
        " BEGIN SELECT RAISE(ABORT, 'injected'); END",
    )

    resp = app.post("/settings/admin/reset-instances", headers=csrf_headers(app))

    assert resp.status_code == 422
    assert 'data-admin-flash-tone="danger"' in resp.text
    assert "Policy reset failed, so no instance was changed." in resp.text
    assert "hx-swap-oob" not in resp.text
    settings_page = app.get("/settings")
    assert "99 / " in settings_page.text


# ---------------------------------------------------------------------------
# Clear all logs
# ---------------------------------------------------------------------------


@pytest_asyncio.fixture()
async def seed_one_log_row() -> AsyncGenerator[None]:
    """Insert one search_log row before the test so clear-logs removes something."""
    async with get_db() as conn:
        await conn.execute("INSERT INTO search_log (action, message) VALUES ('info', 'seed')")
        await conn.commit()
    yield


def test_clear_logs_happy_path(
    app: TestClient,
    seed_one_log_row: None,
) -> None:
    _login(app)
    resp = app.post("/settings/admin/clear-logs", headers=csrf_headers(app))
    assert resp.status_code == 200
    # Message varies by rowcount; the success flash should mention "Cleared".
    assert b"Cleared" in resp.content or b"already empty" in resp.content


def test_clear_logs_failure_returns_danger_flash_and_keeps_rows(
    app: TestClient,
    test_settings: AppSettings,
    seed_one_log_row: None,
) -> None:
    _login(app)
    _abort_writes(
        test_settings.db_path,
        "CREATE TRIGGER fail_breadcrumb BEFORE INSERT ON search_log"
        " WHEN NEW.cycle_trigger = 'system' BEGIN SELECT RAISE(ABORT, 'injected'); END",
    )

    resp = app.post("/settings/admin/clear-logs", headers=csrf_headers(app))

    assert resp.status_code == 422
    assert 'data-admin-flash-tone="danger"' in resp.text
    assert "nothing was removed" in resp.text
    with closing(sqlite3.connect(test_settings.db_path)) as conn:
        messages = [row[0] for row in conn.execute("SELECT message FROM search_log")]
    assert messages == ["seed"]


# ---------------------------------------------------------------------------
# Factory reset - builtin mode
# ---------------------------------------------------------------------------


@pytest.fixture()
def _stub_factory_reset(monkeypatch: pytest.MonkeyPatch) -> AsyncMock:
    """Stub out the destructive factory_reset call so tests don't wipe tmp_data_dir."""
    stub = AsyncMock(return_value=None)
    monkeypatch.setattr("houndarr.routes.admin.factory_reset", stub)
    return stub


def test_factory_reset_rejects_wrong_phrase(
    app: TestClient,
    _stub_factory_reset: AsyncMock,
) -> None:
    _login(app)
    resp = app.post(
        "/settings/admin/factory-reset",
        data={"confirm_phrase": "reset", "current_password": "ValidPass1!"},
        headers=csrf_headers(app),
    )
    assert resp.status_code == 422
    assert b"Type RESET" in resp.content
    _stub_factory_reset.assert_not_called()


def test_factory_reset_rejects_wrong_password(
    app: TestClient,
    _stub_factory_reset: AsyncMock,
) -> None:
    _login(app)
    resp = app.post(
        "/settings/admin/factory-reset",
        data={"confirm_phrase": "RESET", "current_password": "not-the-password"},
        headers=csrf_headers(app),
    )
    assert resp.status_code == 422
    error_message = b"password is incorrect"
    assert resp.content.count(error_message) > 0
    _stub_factory_reset.assert_not_called()


def test_factory_reset_rejects_missing_password(
    app: TestClient,
    _stub_factory_reset: AsyncMock,
) -> None:
    _login(app)
    resp = app.post(
        "/settings/admin/factory-reset",
        data={"confirm_phrase": "RESET"},
        headers=csrf_headers(app),
    )
    assert resp.status_code == 422
    _stub_factory_reset.assert_not_called()


def test_factory_reset_happy_path(
    app: TestClient,
    _stub_factory_reset: AsyncMock,
) -> None:
    _login(app)
    resp = app.post(
        "/settings/admin/factory-reset",
        data={"confirm_phrase": "RESET", "current_password": "ValidPass1!"},
        headers=csrf_headers(app),
    )
    assert resp.status_code == 200
    assert resp.headers.get("HX-Redirect") == "/setup"
    _stub_factory_reset.assert_awaited_once()


def test_factory_reset_rate_limit_returns_429_after_five_bad_attempts(
    app: TestClient,
    _stub_factory_reset: AsyncMock,
) -> None:
    """Six failed attempts trip the shared /login bucket so a session-
    compromised attacker cannot brute-force the admin password through
    the destructive /settings/admin/factory-reset endpoint.
    """
    _login(app)
    bad = {"confirm_phrase": "RESET", "current_password": "not-the-password"}
    for _ in range(5):
        resp = app.post(
            "/settings/admin/factory-reset",
            data=bad,
            headers=csrf_headers(app),
        )
        assert resp.status_code == 422

    resp = app.post(
        "/settings/admin/factory-reset",
        data=bad,
        headers=csrf_headers(app),
    )
    assert resp.status_code == 429
    assert b"Too many attempts" in resp.content
    # app.js swaps a 429 into the page only when it carries this marker.
    assert resp.headers["X-Houndarr-Swap-Error"] == "true"
    _stub_factory_reset.assert_not_called()


# ---------------------------------------------------------------------------
# Proxy mode
# ---------------------------------------------------------------------------


def test_reset_instances_proxy_happy_path(proxy_app: TestClient) -> None:
    csrf = _proxy_csrf(proxy_app)
    resp = proxy_app.post(
        "/settings/admin/reset-instances",
        headers={_AUTH_HEADER: _AUTH_USER, "X-CSRF-Token": csrf},
    )
    assert resp.status_code == 200


def test_reset_instances_proxy_requires_csrf(proxy_app: TestClient) -> None:
    resp = proxy_app.post(
        "/settings/admin/reset-instances",
        headers={_AUTH_HEADER: _AUTH_USER},
    )
    assert resp.status_code == 403


def test_clear_logs_proxy_happy_path(proxy_app: TestClient) -> None:
    csrf = _proxy_csrf(proxy_app)
    resp = proxy_app.post(
        "/settings/admin/clear-logs",
        headers={_AUTH_HEADER: _AUTH_USER, "X-CSRF-Token": csrf},
    )
    assert resp.status_code == 200


def test_factory_reset_proxy_rejects_wrong_username(
    proxy_app: TestClient,
    _stub_factory_reset: AsyncMock,
) -> None:
    csrf = _proxy_csrf(proxy_app)
    resp = proxy_app.post(
        "/settings/admin/factory-reset",
        data={"confirm_phrase": "RESET", "confirm_username": "not-alice"},
        headers={_AUTH_HEADER: _AUTH_USER, "X-CSRF-Token": csrf},
    )
    assert resp.status_code == 422
    assert b"does not match" in resp.content
    _stub_factory_reset.assert_not_called()


def test_factory_reset_proxy_happy_path(
    proxy_app: TestClient,
    _stub_factory_reset: AsyncMock,
) -> None:
    csrf = _proxy_csrf(proxy_app)
    resp = proxy_app.post(
        "/settings/admin/factory-reset",
        data={"confirm_phrase": "RESET", "confirm_username": _AUTH_USER},
        headers={_AUTH_HEADER: _AUTH_USER, "X-CSRF-Token": csrf},
    )
    assert resp.status_code == 200
    assert resp.headers.get("HX-Redirect") == "/"
    _stub_factory_reset.assert_awaited_once()


def test_factory_reset_proxy_username_case_insensitive(
    proxy_app: TestClient,
    _stub_factory_reset: AsyncMock,
) -> None:
    csrf = _proxy_csrf(proxy_app)
    resp = proxy_app.post(
        "/settings/admin/factory-reset",
        data={"confirm_phrase": "RESET", "confirm_username": _AUTH_USER.upper()},
        headers={_AUTH_HEADER: _AUTH_USER, "X-CSRF-Token": csrf},
    )
    assert resp.status_code == 200
    assert resp.headers.get("HX-Redirect") == "/"


@pytest.mark.parametrize("name", ["Alice", "andré", "niccolà", "用户"])
def test_factory_reset_proxy_username_in_any_script(
    proxy_app: TestClient, _stub_factory_reset: AsyncMock, name: str
) -> None:
    """The page shows the name as it is, and typing it confirms the reset (#1057)."""
    sent = {_AUTH_HEADER.encode(): name.encode()}
    proxy_app.headers.update({"X-CSRF-Token": _proxy_csrf(proxy_app)})
    assert name in proxy_app.get("/settings", headers=sent).text

    form = {"confirm_phrase": "RESET", "confirm_username": name + "é"}
    resp = proxy_app.post("/settings/admin/factory-reset", data=form, headers=sent)
    assert resp.status_code == 422
    assert f"does not match &#39;{name}&#39;" in resp.text
    _stub_factory_reset.assert_not_called()

    form["confirm_username"] = name.upper()
    resp = proxy_app.post("/settings/admin/factory-reset", data=form, headers=sent)
    assert resp.status_code == 200
    _stub_factory_reset.assert_awaited_once()


def test_factory_reset_proxy_username_cannot_write_into_the_log(
    proxy_app: TestClient, _stub_factory_reset: AsyncMock, caplog: pytest.LogCaptureFixture
) -> None:
    """Byte 0x9b starts a terminal code, like ESC and a bracket."""
    resp = proxy_app.post(
        "/settings/admin/factory-reset",
        data={"confirm_phrase": "RESET", "confirm_username": "al\x9bice"},
        headers={_AUTH_HEADER: b"al\x9bice", "X-CSRF-Token": _proxy_csrf(proxy_app)},
    )
    assert resp.status_code == 200

    [line] = [m for m in caplog.messages if m.startswith("Factory reset triggered")]
    assert line.isprintable()


def test_factory_reset_proxy_refuses_an_accent_typed_by_mistake(
    proxy_app: TestClient, _stub_factory_reset: AsyncMock
) -> None:
    csrf = _proxy_csrf(proxy_app)
    resp = proxy_app.post(
        "/settings/admin/factory-reset",
        data={"confirm_phrase": "RESET", "confirm_username": "álice"},
        headers={_AUTH_HEADER: _AUTH_USER, "X-CSRF-Token": csrf},
    )
    assert resp.status_code == 422
    assert b"does not match" in resp.content
    _stub_factory_reset.assert_not_called()


# ---------------------------------------------------------------------------
# Settings page rendering in proxy mode: Security sub-section hides the
# password form and echoes the proxy identity instead.
# ---------------------------------------------------------------------------


def test_settings_security_in_proxy_renders_signed_in_card(proxy_app: TestClient) -> None:
    resp = proxy_app.get("/settings", headers={_AUTH_HEADER: _AUTH_USER})
    assert resp.status_code == 200
    # Signed-in-as echoes the proxy user, not the stored admin username.
    assert _AUTH_USER.encode() in resp.content
    # Password form is hidden in proxy mode; no Update Password submit.
    assert b"Update Password" not in resp.content
    # Factory reset prompts for the typed username instead of password.
    assert b"Type your current username" in resp.content
    assert b"current_password" not in resp.content
