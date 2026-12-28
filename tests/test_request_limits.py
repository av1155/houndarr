"""One request can't fill the memory, block the others or forge a log line."""

from __future__ import annotations

import asyncio
import logging
import os
import runpy
import signal
import socket
import subprocess
import sys
import threading
import time
from collections.abc import Generator, Iterator
from contextlib import contextmanager

import httpx
import pytest
from fastapi.testclient import TestClient

import houndarr.auth as _auth
from houndarr.__main__ import _end_at_once
from houndarr.app import create_app
from houndarr.clients.base import ClientRedirectError, _redirect_guard
from houndarr.config import bootstrap_settings
from houndarr.services import url_validation
from houndarr.services.url_validation import validate_instance_url
from tests.conftest import csrf_headers

_ONE_MB = 1024 * 1024
_PASSWORD = "ValidPass1!"
_FORM = {"Content-Type": "application/x-www-form-urlencoded"}


def _sign_in(client: TestClient) -> None:
    account = {"username": "admin", "password": _PASSWORD, "password_confirm": _PASSWORD}
    client.post("/setup", data=account)
    client.post("/login", data=account)


@contextmanager
def _behind_a_proxy(data_dir: str, trusted: str) -> Generator[TestClient]:
    """Yield a client from 127.0.0.1 of a Houndarr that leaves sign-in to a proxy."""
    bootstrap_settings(
        data_dir=data_dir,
        auth_mode="proxy",
        auth_proxy_header="Remote-User",
        trusted_proxies=trusted,
    )
    _auth.reset_auth_caches()
    with TestClient(create_app(), client=("127.0.0.1", 50000)) as client:
        yield client
    bootstrap_settings()


# Request size (#1059)


def _large_form() -> bytes:
    """Return a form over the limit whose fields are each small enough for the parser."""
    return b"&".join(b"field%d=" % n + b"a" * 100_000 for n in range(11))


def _without_length(body: bytes) -> Iterator[bytes]:
    """Yield *body* in pieces; the client sends a generator without its length."""
    yield body[: _ONE_MB // 2]
    yield body[_ONE_MB // 2 :]


@pytest.mark.parametrize("path", ["/login", "/setup"])
@pytest.mark.parametrize("stated", [True, False], ids=["length stated", "no length"])
def test_a_large_post_is_refused_signed_out(app: TestClient, path: str, stated: bool) -> None:
    body = _large_form() if stated else _without_length(_large_form())

    resp = app.post(path, content=body, headers=_FORM)

    assert resp.status_code == 413


@pytest.mark.parametrize("stated", [True, False], ids=["length stated", "no length"])
def test_a_large_post_is_refused_signed_in(app: TestClient, stated: bool) -> None:
    _sign_in(app)
    body = _large_form() if stated else _without_length(_large_form())

    resp = app.post("/settings/instances", content=body, headers={**_FORM, **csrf_headers(app)})

    assert resp.status_code == 413


def test_a_large_post_is_refused_while_the_token_is_read(app: TestClient) -> None:
    """The token check reads the form first, and a failure there is a 403."""
    _sign_in(app)

    resp = app.post("/settings/instances", content=_without_length(_large_form()), headers=_FORM)

    assert resp.status_code == 413


def test_a_large_post_is_refused_in_proxy_mode(tmp_data_dir: str) -> None:
    with _behind_a_proxy(tmp_data_dir, trusted="127.0.0.1") as client:
        client.headers["Remote-User"] = "alice"
        client.get("/")
        resp = client.post(
            "/settings/instances", content=_without_length(_large_form()), headers=_FORM
        )

    assert resp.status_code == 413


def test_a_post_of_one_megabyte_is_read(app: TestClient) -> None:
    body = (b"username=admin&password=wrong&x=").ljust(_ONE_MB, b"a")
    assert app.post("/login", content=body, headers=_FORM).status_code != 413


# Slow name lookups (#1060)


@pytest.fixture()
def hanging_lookup(monkeypatch: pytest.MonkeyPatch) -> Generator[threading.Event]:
    """Make every name lookup hang until the test ends; the event tells that one started."""
    started, released = threading.Event(), threading.Event()

    def lookup(*_args: object, **_kwargs: object) -> list[object]:
        started.set()
        released.wait(10)
        return []

    monkeypatch.setattr(socket, "getaddrinfo", lookup)
    yield started
    released.set()


async def test_other_requests_are_answered_during_a_lookup(
    async_client: httpx.AsyncClient, hanging_lookup: threading.Event
) -> None:
    check = asyncio.create_task(validate_instance_url("http://sonarr:8989"))
    while not hanging_lookup.is_set():
        await asyncio.sleep(0.01)

    start = time.monotonic()
    assert (await async_client.get("/api/health")).status_code == 200
    assert time.monotonic() - start < 1
    assert not check.done()
    check.cancel()


async def test_a_lookup_that_takes_too_long_is_refused(
    hanging_lookup: threading.Event, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An address nobody could check must not count as a safe one."""
    monkeypatch.setattr(url_validation, "_LOOKUP_TIMEOUT_SECONDS", 0.05)

    error = await validate_instance_url("http://sonarr:8989")

    assert error is not None
    assert "'sonarr'" in error
    assert "could not be looked up" in error


async def test_a_redirect_to_a_name_that_cannot_be_looked_up_is_refused(
    hanging_lookup: threading.Event, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(url_validation, "_LOOKUP_TIMEOUT_SECONDS", 0.05)
    redirect = httpx.Response(302, headers={"Location": "http://elsewhere:8989/"})

    with pytest.raises(ClientRedirectError, match="could not be looked up"):
        await _redirect_guard(redirect)


def test_a_hanging_lookup_does_not_hold_the_exit() -> None:
    """Python waits for the threads of the default executor when it exits."""
    code = """
import asyncio, socket, time
from houndarr.services import url_validation
socket.getaddrinfo = lambda *args, **kwargs: time.sleep(30)
url_validation._LOOKUP_TIMEOUT_SECONDS = 0.05
print(asyncio.run(url_validation.validate_instance_url("http://sonarr:8989")))
"""
    done = subprocess.run(  # noqa: S603
        [sys.executable, "-c", code], capture_output=True, text=True, timeout=15, check=True
    )
    assert "could not be looked up" in done.stdout


def test_sigterm_ends_process_1_after_the_shutdown(monkeypatch: pytest.MonkeyPatch) -> None:
    """Linux ignores the signal for process 1, so the call after it has to end the process."""
    calls: list[object] = []
    monkeypatch.setattr(signal, "signal", lambda *args: calls.append(args))
    monkeypatch.setattr(signal, "raise_signal", calls.append)
    monkeypatch.setattr(os, "_exit", lambda code: calls.append(f"exit {code}"))

    _end_at_once(signal.SIGTERM, None)

    assert calls == [(signal.SIGTERM, signal.SIG_DFL), signal.SIGTERM, "exit 0"]


def test_the_program_handles_sigterm_before_it_starts(monkeypatch: pytest.MonkeyPatch) -> None:
    installed: dict[int, str] = {}
    monkeypatch.setattr(signal, "signal", lambda sig, fn: installed.update({sig: fn.__name__}))
    monkeypatch.setattr(sys, "argv", ["houndarr", "--version"])
    monkeypatch.delitem(sys.modules, "houndarr.__main__")

    with pytest.raises(SystemExit):
        runpy.run_module("houndarr", run_name="__main__")

    assert installed == {signal.SIGTERM: "_end_at_once"}


# Forged log lines (#1061)

_FORGED = "/%0a2026-01-01%20ERROR%20forged%1b[31m"


def _logged(caplog: pytest.LogCaptureFixture, start: str) -> str:
    [message] = [r.getMessage() for r in caplog.records if r.getMessage().startswith(start)]
    return message


def _assert_one_plain_line(message: str) -> None:
    assert message.isprintable()
    assert r"\n2026-01-01 ERROR forged\x1b[31m" in message


def test_a_path_cannot_forge_a_log_line_at_the_token_check(
    app: TestClient, caplog: pytest.LogCaptureFixture
) -> None:
    _sign_in(app)
    with caplog.at_level(logging.WARNING):
        assert app.post(_FORGED).status_code == 403

    _assert_one_plain_line(_logged(caplog, "CSRF validation failed"))


def test_a_path_cannot_forge_a_log_line_at_a_refused_value(
    app: TestClient, caplog: pytest.LogCaptureFixture
) -> None:
    """An htmx request with a bad instance number gets a line of its own."""
    _sign_in(app)
    headers = {**csrf_headers(app), "HX-Request": "true"}
    with caplog.at_level(logging.WARNING):
        assert app.delete(f"/settings/instances{_FORGED}", headers=headers).status_code == 422

    _assert_one_plain_line(_logged(caplog, "HTMX validation error"))


@pytest.mark.parametrize(
    ("trusted", "headers", "start"),
    [
        pytest.param("10.0.0.1", {}, "Proxy auth: blocked request", id="not the proxy"),
        pytest.param("127.0.0.1", {}, "Proxy auth: missing header", id="no user name"),
        pytest.param(
            "127.0.0.1",
            {"Remote-User": b"al\x9bice"},
            "CSRF validation failed",
            id="no token, and a terminal code in the user name",
        ),
    ],
)
def test_a_path_cannot_forge_a_log_line_in_proxy_mode(
    tmp_data_dir: str,
    caplog: pytest.LogCaptureFixture,
    trusted: str,
    headers: dict[str, bytes],
    start: str,
) -> None:
    with _behind_a_proxy(tmp_data_dir, trusted) as client:
        client.post(_FORGED, headers=headers)

    _assert_one_plain_line(_logged(caplog, start))
