"""No read surface returns an instance URL's password (#955).

1.13.4 and older stored the password in ``search_log`` text in clear
(1.13.0-1.13.2 unmasked, 1.13.3-1.13.4 missed an empty username and
stopped at the password's first ``@``), and the Settings table printed
the URL as typed.  The rows below are seeded exactly as those releases
stored them.
"""

from __future__ import annotations

import asyncio
import json
import re
from datetime import UTC, datetime, timedelta

import pytest
from fastapi.testclient import TestClient

from houndarr.clients._wire_models import SystemStatus
from houndarr.clients.base import ArrClient
from houndarr.database import get_db
from houndarr.engine import supervisor as supervisor_module
from tests.conftest import csrf_headers

STORED_BY_OLD_RELEASES = [
    ("error", "Could not reach http://:s3cret@sonarr:8989/sonarr"),
    ("error", "Could not reach http://admin:p@ss@sonarr:8989/sonarr"),
    ("error", "Could not reach http://admin:[secure]@ss@sonarr:8989/sonarr"),
    ("error", "Could not reach http://me@example.com:s3cret@sonarr:8989/sonarr"),
    ("error", "Could not reach http://admin:my s3cret@sonarr:8989/sonarr"),
    ("info", "'My Sonarr' (http://:s3cret@sonarr:8989/sonarr) is reachable again"),
    ("info", "'My Sonarr' (http://admin:my s3cret@sonarr:8989/sonarr) is reachable again"),
]
OLD_ERRORS = [message for action, message in STORED_BY_OLD_RELEASES if action == "error"]
LEAKS = ("s3cret", "p@ss", "[secure]@ss")

_CREDENTIAL_URLS = {
    "no-username": "http://:s3cret@sonarr:8989/sonarr",
    "at-in-password": "http://admin:p@ss@sonarr:8989/sonarr",
    "at-in-username": "http://me@example.com:s3cret@sonarr:8989/sonarr",
    "space-in-password": "http://admin:my s3cret@sonarr:8989/sonarr",
}

_FORM = {
    "name": "My Sonarr",
    "type": "sonarr",
    "url": "http://sonarr:8989",
    "api_key": "test-api-key",
    "connection_verified": "true",
}


@pytest.fixture(autouse=True)
def _mock_connection_ping(monkeypatch: pytest.MonkeyPatch) -> None:
    async def _always_ok(self: ArrClient) -> SystemStatus | None:
        return SystemStatus(app_name="Sonarr", version="4.0.0")

    monkeypatch.setattr(ArrClient, "ping", _always_ok)


@pytest.fixture(autouse=True)
def _mock_supervisor_search(monkeypatch: pytest.MonkeyPatch) -> None:
    async def _no_op(*_args: object, **_kwargs: object) -> int:
        return 0

    monkeypatch.setattr(supervisor_module, "run_instance_search", _no_op)


def _login(client: TestClient) -> None:
    client.post(
        "/setup",
        data={"username": "admin", "password": "ValidPass1!", "password_confirm": "ValidPass1!"},
    )
    client.post("/login", data={"username": "admin", "password": "ValidPass1!"})


def _create_instance(client: TestClient, url: str = "http://sonarr:8989") -> int:
    resp = client.post(
        "/settings/instances", data={**_FORM, "url": url}, headers=csrf_headers(client)
    )
    assert resp.status_code == 200, resp.text
    return int(client.get("/api/status").json()["instances"][0]["id"])


async def _seed_rows(
    instance_id: int, rows: list[tuple[str, str]], *, reason: str | None = None
) -> None:
    """Insert ``(action, message)`` rows straight into search_log, as an old release left them."""
    now = datetime.now(UTC)
    values = [
        (
            instance_id,
            action,
            reason,
            message,
            (now - timedelta(minutes=len(rows) - i)).strftime("%Y-%m-%dT%H:%M:%S.000Z"),
        )
        for i, (action, message) in enumerate(rows)
    ]
    async with get_db() as conn:
        await conn.executemany(
            "INSERT INTO search_log (instance_id, action, reason, message, timestamp)"
            " VALUES (?, ?, ?, ?, ?)",
            values,
        )
        await conn.commit()


async def _seed_errors(instance_id: int, messages: list[str], *, reason: str | None = None) -> None:
    await _seed_rows(instance_id, [("error", message) for message in messages], reason=reason)


def _assert_masked(body: str, *, at_least: int) -> None:
    for leak in LEAKS:
        assert leak not in body, leak
    assert body.count("[secure]") >= at_least


@pytest.mark.parametrize(
    "path",
    [
        "/logs?hide_system=false",
        "/api/logs?hide_system=false",
        "/api/logs/partial?hide_system=false",
    ],
)
def test_log_surfaces_mask_passwords_old_releases_stored(app: TestClient, path: str) -> None:
    _login(app)
    iid = _create_instance(app)
    asyncio.run(_seed_rows(iid, STORED_BY_OLD_RELEASES))

    resp = app.get(path)

    assert resp.status_code == 200
    _assert_masked(resp.text, at_least=len(STORED_BY_OLD_RELEASES))


def test_logs_api_masks_the_reason_column(app: TestClient) -> None:
    _login(app)
    iid = _create_instance(app)
    asyncio.run(_seed_errors(iid, ["boom"], reason="Could not reach http://:s3cret@sonarr:8989"))

    rows = app.get("/api/logs?hide_system=false").json()

    reasons = [row["reason"] for row in rows if row["reason"]]
    assert reasons == ["Could not reach http://:[secure]@sonarr:8989"]


def test_logs_api_returns_rows_without_a_clear_password_unchanged(app: TestClient) -> None:
    stored = [
        "Could not reach http://admin:[secure]@sonarr:8989/sonarr",
        "upgrade pool fetch failed: HTTP 500 from /api/v3/series",
        "'My Sonarr' (http://sonarr:8989) is reachable again",
    ]
    _login(app)
    iid = _create_instance(app)
    asyncio.run(_seed_errors(iid, stored))

    rows = app.get("/api/logs?hide_system=false").json()

    assert sorted(row["message"] for row in rows if row["message"] in stored) == sorted(stored)


@pytest.mark.parametrize("message", OLD_ERRORS)
def test_status_masks_the_active_error(app: TestClient, message: str) -> None:
    _login(app)
    iid = _create_instance(app)
    asyncio.run(_seed_errors(iid, [message], reason=message))

    resp = app.get("/api/status")

    error = resp.json()["instances"][0]["active_error"]
    assert error is not None
    _assert_masked(error["message"], at_least=1)
    _assert_masked(error["reason"], at_least=1)
    _assert_masked(resp.text, at_least=2)


@pytest.mark.parametrize("message", OLD_ERRORS)
def test_dashboard_inline_status_masks_the_active_error(app: TestClient, message: str) -> None:
    _login(app)
    iid = _create_instance(app)
    asyncio.run(_seed_errors(iid, [message]))

    page = app.get("/").text

    match = re.search(
        r'<script id="dash-initial-status" type="application/json">(.*?)</script>', page, re.S
    )
    assert match is not None
    error = json.loads(match.group(1))["instances"][0]["active_error"]
    _assert_masked(error["message"], at_least=1)
    _assert_masked(page, at_least=1)


def _row_html(html: str) -> str:
    match = re.search(r'<td data-col="url"[^>]*>([^<]*)</td>', html)
    assert match is not None
    return match.group(1)


@pytest.mark.parametrize("url", _CREDENTIAL_URLS.values(), ids=_CREDENTIAL_URLS.keys())
def test_settings_table_masks_the_instance_password(app: TestClient, url: str) -> None:
    _login(app)
    created = app.post("/settings/instances", data={**_FORM, "url": url}, headers=csrf_headers(app))
    page = app.get("/settings")
    saved = app.post("/settings/instances/1", data={**_FORM, "url": url}, headers=csrf_headers(app))
    toggled = app.post("/settings/instances/1/toggle-enabled", headers=csrf_headers(app))

    for resp in (created, page, saved, toggled):
        assert resp.status_code == 200, resp.text
        assert "s3cret" not in resp.text
        assert "p@ss" not in resp.text
        assert ":[secure]@sonarr:8989/sonarr" in _row_html(resp.text)


@pytest.mark.parametrize("url", _CREDENTIAL_URLS.values(), ids=_CREDENTIAL_URLS.keys())
def test_edit_dialog_keeps_the_real_url(app: TestClient, url: str) -> None:
    _login(app)
    app.post("/settings/instances", data={**_FORM, "url": url}, headers=csrf_headers(app))

    html = app.get("/settings/instances/1/edit").text

    tag = re.search(r'<input[^>]*\sname="url"[^>]*/?>', html)
    assert tag is not None
    value = re.search(r'\svalue="([^"]*)"', tag.group(0))
    assert value is not None
    assert value.group(1) == url
