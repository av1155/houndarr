"""Back and Forward restores get the full page; HTMX swaps keep the partial.

HTMX 2 restores a history entry it holds no snapshot for (always the
case for Logs, whose ``hx-history="false"`` marker keeps it out of the
cache) by fetching the URL with ``HX-Request`` and
``HX-History-Restore-Request`` and swapping the reply into ``<body>``.
A partial there loses the header, the nav and Log out, so every page
route that picks a partial with ``is_hx_request`` sends the full page
for a restore.
"""

from __future__ import annotations

import re

import pytest
from fastapi.testclient import TestClient
from starlette.requests import Request

from houndarr.routes._htmx import is_hx_request

_HX = {"HX-Request": "true"}
_RESTORE = {"HX-Request": "true", "HX-History-Restore-Request": "true"}

_PAGES = [
    pytest.param("/", "Dashboard | Houndarr", "dashboard", id="dashboard"),
    pytest.param("/logs", "Logs | Houndarr", "logs", id="logs"),
    pytest.param("/settings", "Settings | Houndarr", "settings", id="settings"),
    pytest.param("/settings/help", "Settings Help | Houndarr", "settings-help", id="settings-help"),
]


def _setup_and_login(client: TestClient) -> None:
    client.post(
        "/setup",
        data={
            "username": "admin",
            "password": "ValidPass1!",
            "password_confirm": "ValidPass1!",
        },
    )
    client.post("/login", data={"username": "admin", "password": "ValidPass1!"})


def _request(headers: dict[str, str]) -> Request:
    raw = [(k.lower().encode(), v.encode()) for k, v in headers.items()]
    return Request({"type": "http", "method": "GET", "path": "/", "headers": raw})


def _assert_full_page(html: str, title: str, page_key: str) -> None:
    assert html.lower().startswith("<!doctype html>")
    assert f"<title>{title}</title>" in html
    assert 'id="app-content"' in html
    assert 'aria-label="Log out"' in html
    assert len(re.findall(r"<a [^>]*data-shell-route=", html)) >= 3
    assert html.count(f'data-page-key="{page_key}"') == 1


@pytest.mark.parametrize(
    ("headers", "expected"),
    [
        pytest.param(_HX, True, id="hx-swap"),
        pytest.param(_RESTORE, False, id="history-restore"),
        pytest.param({"HX-History-Restore-Request": "true"}, False, id="restore-only"),
        pytest.param({"HX-Request": "false"}, False, id="hx-false"),
        pytest.param({}, False, id="plain"),
    ],
)
def test_is_hx_request(headers: dict[str, str], expected: bool) -> None:
    assert is_hx_request(_request(headers)) is expected


@pytest.mark.parametrize(("path", "title", "page_key"), _PAGES)
def test_history_restore_gets_full_page(
    app: TestClient, path: str, title: str, page_key: str
) -> None:
    _setup_and_login(app)
    resp = app.get(path, headers=_RESTORE)
    assert resp.status_code == 200
    _assert_full_page(resp.text, title, page_key)


@pytest.mark.parametrize(("path", "title", "page_key"), _PAGES)
def test_hx_navigation_still_gets_partial(
    app: TestClient, path: str, title: str, page_key: str
) -> None:
    _setup_and_login(app)
    resp = app.get(path, headers=_HX)
    assert resp.status_code == 200
    assert "<!doctype html>" not in resp.text.lower()
    assert 'id="app-content"' not in resp.text
    assert f'data-page-key="{page_key}" data-page-title="{title}"' in re.sub(r"\s+", " ", resp.text)


@pytest.mark.parametrize(("path", "title", "page_key"), _PAGES)
def test_direct_load_gets_full_page(app: TestClient, path: str, title: str, page_key: str) -> None:
    _setup_and_login(app)
    resp = app.get(path)
    assert resp.status_code == 200
    _assert_full_page(resp.text, title, page_key)


def test_logs_restore_marks_logs_active_in_nav(app: TestClient) -> None:
    _setup_and_login(app)
    html = app.get("/logs", headers=_RESTORE).text
    logs_link = re.search(r'<a [^>]*data-shell-route="/logs"[^>]*>', html)
    dash_link = re.search(r'<a [^>]*data-shell-route="/"[^>]*>', html)
    assert logs_link and "pill-nav__tab--active" in logs_link.group(0)
    assert dash_link and "pill-nav__tab--active" not in dash_link.group(0)


def test_logs_restore_keeps_filters_from_query_string(app: TestClient) -> None:
    _setup_and_login(app)
    html = app.get("/logs?action=error&hide_system=false", headers=_RESTORE).text
    _assert_full_page(html, "Logs | Houndarr", "logs")
    assert '<option value="error" selected>' in html
    hide_system = re.search(r'<input[^>]*id="filter-hide-system"[^>]*>', html)
    assert hide_system and "checked" not in hide_system.group(0)
