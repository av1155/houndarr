"""Form posts that no Houndarr page sends while htmx works (#1053, #1055).

``TestClient`` re-raises whatever the app raises, so a request that used to
answer 500 fails its test here with the original exception.
"""

from __future__ import annotations

import asyncio
import re
from typing import Any

import pytest
from fastapi.testclient import TestClient

from houndarr.repositories.settings import get_setting, set_setting
from tests.conftest import csrf_headers, get_csrf_token

_PASSWORD = "ValidPass1!"
_NEW_PASSWORD = "BetterPass2!"
_PASSWORD_CHANGE = {
    "current_password": _PASSWORD,
    "new_password": _NEW_PASSWORD,
    "new_password_confirm": _NEW_PASSWORD,
}
_PAST_64_BITS = 2**63


def _setup(client: TestClient, password: str = _PASSWORD) -> Any:
    form = {"username": "admin", "password": password, "password_confirm": password}
    return client.post("/setup", data=form, follow_redirects=False)


def _login(client: TestClient, password: str = _PASSWORD) -> Any:
    form = {"username": "admin", "password": password}
    return client.post("/login", data=form, follow_redirects=False)


@pytest.fixture()
def signed_in(app: TestClient) -> TestClient:
    _setup(app)
    _login(app)
    return app


def _multipart(fields: dict[str, str]) -> dict[str, tuple[None, str]]:
    return {name: (None, value) for name, value in fields.items()}


# Token as a form field


@pytest.mark.parametrize("encoding", ["urlencoded", "multipart"])
@pytest.mark.parametrize(
    ("route", "setting", "off", "on"),
    [
        ("/settings/changelog/preferences", "changelog_popups_disabled", "1", "0"),
        ("/settings/admin/update-check/preferences", "update_check_enabled", "0", "1"),
    ],
)
def test_a_switch_saves_what_was_sent_with_the_token_as_a_field(
    signed_in: TestClient, route: str, setting: str, off: str, on: str, encoding: str
) -> None:
    """Every field of these two forms has a default, so a lost form saved the opposite."""
    asyncio.run(set_setting(setting, off))
    form = {"enabled": "on", "csrf_token": get_csrf_token(signed_in)}

    sent = {"data": form} if encoding == "urlencoded" else {"files": _multipart(form)}
    resp = signed_in.post(route, **sent)

    assert resp.is_success
    assert asyncio.run(get_setting(setting)) == on


def test_the_password_changes_with_the_token_as_a_field(signed_in: TestClient) -> None:
    form = {**_PASSWORD_CHANGE, "csrf_token": get_csrf_token(signed_in)}

    resp = signed_in.post("/settings/account/password", data=form, follow_redirects=False)

    assert resp.status_code == 303
    assert resp.headers["location"] == "/settings"
    assert "houndarr_flash" in resp.cookies
    # The change issues a new token, and the next page has to carry that one.
    token = get_csrf_token(signed_in)
    assert token != form["csrf_token"]
    assert f'name="csrf_token" value="{token}"' in signed_in.get("/settings").text
    assert _login(signed_in, _NEW_PASSWORD).status_code == 303


def test_a_refused_change_without_htmx_opens_the_panel_with_the_message(
    signed_in: TestClient,
) -> None:
    """The message sits in the Admin panel, which starts closed on every other page."""
    panel = re.compile(r'<section\s+id="admin-grouped"[^>]*>')
    assert 'data-open="false"' in panel.findall(signed_in.get("/settings").text)[0]
    form = {**_PASSWORD_CHANGE, "new_password_confirm": "OtherValidPass1!"}

    page = signed_in.post(
        "/settings/account/password", data={**form, "csrf_token": get_csrf_token(signed_in)}
    ).text

    assert "New passwords do not match." in page
    assert 'data-open="true"' in panel.findall(page)[0]
    assert "data-start-open" in panel.findall(page)[0]


def test_no_form_with_a_password_can_put_it_in_the_address(signed_in: TestClient) -> None:
    """A form without a method is a GET when htmx does not load, factory reset included."""
    forms = re.findall(r"<form.*?</form>", signed_in.get("/settings").text, re.DOTALL)
    with_password = [form for form in forms if 'type="password"' in form]

    assert len(with_password) == 2
    for form in with_password:
        assert 'method="post"' in form[: form.index(">")]


def test_the_password_form_works_without_htmx(signed_in: TestClient) -> None:
    """Without a method of its own the browser puts the passwords in the address."""
    page = signed_in.get("/settings").text
    at = page.index('hx-post="/settings/account/password"')
    form = page[page.rindex("<form", 0, at) : page.index("</form>", at)]

    assert 'method="post"' in form
    assert ' action="/settings/account/password"' in form
    assert f'name="csrf_token" value="{get_csrf_token(signed_in)}"' in form


@pytest.mark.parametrize(
    "sent",
    [
        {"headers": {"X-CSRF-Token": "é".encode()}},
        {"data": {"csrf_token": "é"}},
        {"files": {"csrf_token": (None, b"\xff")}},
        {"files": {"csrf_token": ("é.txt", b"x")}},
        {"files": {"csrf_token": ("a.txt", b"x")}},
        {"content": b"x", "headers": {"Content-Type": "multipart/form-data"}},
    ],
    ids=["header", "field", "multipart", "file", "ascii-file", "no-boundary"],
)
def test_a_token_that_cannot_match_is_refused(signed_in: TestClient, sent: dict[str, Any]) -> None:
    assert signed_in.post("/settings/changelog/dismiss", **sent).status_code == 403


# A file where text is expected


@pytest.mark.parametrize("route", ["/setup", "/login"])
def test_a_file_part_is_refused_without_a_session(app: TestClient, route: str) -> None:
    if route == "/login":
        _setup(app)

    resp = app.post(route, files={"username": ("a.txt", b"admin"), "password": (None, _PASSWORD)})

    assert resp.status_code == 422
    assert ["body", "username"] in [error["loc"] for error in resp.json()["detail"]]


def test_a_file_part_is_refused_with_a_session(signed_in: TestClient) -> None:
    files = {**_multipart(_PASSWORD_CHANGE), "current_password": ("a.txt", b"x")}

    resp = signed_in.post(
        "/settings/account/password", files=files, headers=csrf_headers(signed_in)
    )

    assert resp.status_code == 422


# bcrypt takes 72 bytes at most


@pytest.mark.parametrize("password", ["a" * 72, "é" * 36], ids=["ascii", "accented"])
def test_a_password_of_72_bytes_works(app: TestClient, password: str) -> None:
    assert _setup(app, password).status_code == 303
    assert _login(app, password).status_code == 303


@pytest.mark.parametrize("password", ["a" * 73, "é" * 37], ids=["ascii", "accented"])
def test_a_longer_password_is_refused_at_setup(app: TestClient, password: str) -> None:
    resp = _setup(app, password)

    assert resp.status_code == 422
    assert "Password must be at most 72 characters" in resp.text
    assert _setup(app).status_code == 303


@pytest.mark.parametrize("password", ["a" * 73, "é" * 37], ids=["ascii", "accented"])
def test_a_longer_password_is_refused_at_the_change(signed_in: TestClient, password: str) -> None:
    form = {**_PASSWORD_CHANGE, "new_password": password, "new_password_confirm": password}

    resp = signed_in.post("/settings/account/password", data=form, headers=csrf_headers(signed_in))

    assert resp.status_code == 422
    assert "New password must be at most 72 characters" in resp.text
    assert _login(signed_in).status_code == 303


# Instance numbers SQLite cannot hold


@pytest.mark.parametrize(
    "instance_id", [_PAST_64_BITS, -_PAST_64_BITS - 1, 10**400], ids=["high", "low", "long"]
)
@pytest.mark.parametrize(
    ("method", "route"),
    [
        ("GET", "/settings/instances/{}/edit"),
        ("POST", "/settings/instances/{}"),
        ("POST", "/settings/instances/{}/toggle-enabled"),
        ("DELETE", "/settings/instances/{}"),
        ("POST", "/api/instances/{}/run-now"),
    ],
)
def test_a_huge_instance_number_is_an_unknown_one(
    signed_in: TestClient, method: str, route: str, instance_id: int
) -> None:
    form = {"name": "x", "type": "sonarr", "url": "http://sonarr:8989", "api_key": "k" * 32}
    sent = {"headers": csrf_headers(signed_in), "data": form if method == "POST" else None}

    unknown = signed_in.request(method, route.format(99), **sent)
    huge = signed_in.request(method, route.format(instance_id), **sent)

    assert (huge.status_code, huge.text) == (unknown.status_code, unknown.text)


def test_a_huge_instance_number_has_no_stored_key_to_test(signed_in: TestClient) -> None:
    form = {"type": "sonarr", "url": "http://sonarr:8989", "api_key": "__UNCHANGED__"}
    route = "/settings/instances/test-connection"
    headers = csrf_headers(signed_in)

    unknown = signed_in.post(route, data={**form, "instance_id": "99"}, headers=headers)
    huge = signed_in.post(route, data={**form, "instance_id": str(_PAST_64_BITS)}, headers=headers)

    assert (huge.status_code, huge.text) == (unknown.status_code, unknown.text)


@pytest.mark.parametrize(
    ("route", "status"), [("/api/logs", 422), ("/api/logs/partial", 422), ("/logs", 200)]
)
def test_a_huge_instance_number_is_no_log_filter(
    signed_in: TestClient, route: str, status: int
) -> None:
    resp = signed_in.get(route, params={"instance_id": str(_PAST_64_BITS)})

    assert resp.status_code == status
