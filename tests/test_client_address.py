"""Whose address counts when requests come through a reverse proxy (#1056).

A proxy that adds to ``X-Forwarded-For`` puts the address it saw last, so
everything before that is only what the visitor claims.
"""

from __future__ import annotations

import os
import tracemalloc
from collections.abc import Callable, Generator
from contextlib import ExitStack
from pathlib import Path
from typing import Any

import pytest
import uvicorn
from click.testing import CliRunner
from fastapi import Request
from fastapi.testclient import TestClient

import houndarr.auth as _auth
from houndarr.__main__ import cli
from houndarr.auth import _client_ip
from houndarr.config import bootstrap_settings

_VISITOR = "203.0.113.7"
_OTHER_VISITOR = "203.0.113.8"
_PROXY = "172.18.0.5"
_PASSWORD = "ValidPass1!"

ClientFactory = Callable[..., TestClient]


def _request(direct: str, *forwarded: str) -> Request:
    """Return a request from *direct*; each *forwarded* is one header line."""
    headers = [(b"x-forwarded-for", line.encode("latin-1")) for line in forwarded]
    return Request({"type": "http", "client": (direct, 50000), "headers": headers})


def _seen_from(direct: str, *forwarded: str) -> str:
    """Return the address Houndarr counts."""
    return _client_ip(_request(direct, *forwarded))


@pytest.fixture()
def trusted(tmp_data_dir: str) -> Generator[None]:
    bootstrap_settings(
        data_dir=tmp_data_dir,
        trusted_proxies="172.18.0.0/16,10.0.0.9,::ffff:10.0.0.8,::ffff:10.7.0.0/112,fe80::9%eth0",
    )
    yield
    bootstrap_settings()


@pytest.mark.parametrize(
    ("forwarded", "expected"),
    [
        pytest.param([_VISITOR], _VISITOR, id="one proxy"),
        pytest.param([f"192.0.2.1, {_VISITOR}"], _VISITOR, id="forged entry first"),
        pytest.param(["192.0.2.1", _VISITOR], _VISITOR, id="forged entry on a line of its own"),
        pytest.param([f"192.0.2.1, {_VISITOR}, 10.0.0.9"], _VISITOR, id="two trusted proxies"),
        pytest.param([_VISITOR, "10.0.0.9, 172.18.0.6"], _VISITOR, id="proxies over two lines"),
        pytest.param([f"{_VISITOR}, 198.51.100.4"], "198.51.100.4", id="second proxy not trusted"),
        pytest.param(["172.18.0.9, 10.0.0.9"], "172.18.0.9", id="visitor in the trusted range"),
        pytest.param(
            [f"{_VISITOR}, ::ffff:10.0.0.9"], _VISITOR, id="trusted proxy written as IPv6"
        ),
        pytest.param([f"{_VISITOR}, 10.0.0.8"], _VISITOR, id="trusted proxy listed as IPv6"),
        pytest.param([f"{_VISITOR}, 10.7.0.3"], _VISITOR, id="trusted subnet listed as IPv6"),
        pytest.param([f"::ffff:{_VISITOR}"], _VISITOR, id="visitor written as IPv6"),
        pytest.param([f"{_VISITOR}:51234"], _VISITOR, id="with a port"),
        pytest.param(["[2001:db8::7]:51234"], "2001:db8::7", id="IPv6 with a port"),
        pytest.param(["2001:DB8:0::7"], "2001:db8::7", id="IPv6 written differently"),
        pytest.param(["fe80::7%\x85forged\x9b31m"], "fe80::7", id="IPv6 with text after the zone"),
        pytest.param([f"{_VISITOR}, unknown"], _PROXY, id="no address at the end"),
        pytest.param(
            [f"{_VISITOR}, unknown, 10.0.0.9"], "10.0.0.9", id="no address before a proxy"
        ),
        pytest.param([""], _PROXY, id="empty"),
        pytest.param([], _PROXY, id="no header"),
    ],
)
def test_trusted_proxy_names_the_visitor(
    trusted: None, forwarded: list[str], expected: str
) -> None:
    """From the end, the first address that is no trusted proxy is the visitor."""
    assert _seen_from(_PROXY, *forwarded) == expected


def test_proxy_listed_with_its_network_card(trusted: None) -> None:
    """The web server gives the address without the card, so the list has to match without it."""
    assert _seen_from("fe80::9", _VISITOR) == _VISITOR


@pytest.mark.parametrize("direct", [_VISITOR, "172.19.0.5", "testclient"])
def test_header_from_anyone_else_is_ignored(trusted: None, direct: str) -> None:
    assert _seen_from(direct, "192.0.2.1") == direct


def test_header_from_anyone_else_costs_no_memory(trusted: None) -> None:
    """Many short entries take about 20 times their size once they are split."""
    request = _request(_VISITOR, "ab," * 500_000)

    tracemalloc.start()
    try:
        _client_ip(request)
        _, peak = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()

    assert peak < 100_000


@pytest.fixture()
def served(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Generator[ClientFactory]:
    """Return clients of the web server that ``cli()`` starts, from an address of choice."""
    captured: dict[str, Any] = {}

    def fake_run(app: str, **kwargs: Any) -> None:
        captured.update(kwargs, app=app)

    monkeypatch.setattr(uvicorn, "run", fake_run)
    monkeypatch.setattr(os, "environ", dict(os.environ))
    with ExitStack() as stack:

        def start(direct: str, *options: str) -> TestClient:
            result = CliRunner().invoke(cli, ["--data-dir", str(tmp_path), *options])
            assert result.exit_code == 0, result.output
            _auth.reset_auth_caches()
            config = uvicorn.Config(**{**captured, "log_config": None, "ws": "none"})
            config.load()
            client = TestClient(config.loaded_app, client=(direct, 50000), follow_redirects=False)
            return stack.enter_context(client)

        yield start
    _auth.reset_auth_caches()
    bootstrap_settings()


def _wrong_passwords(client: TestClient, forwarded: list[str]) -> list[int]:
    """Create the account, then send one wrong password per *forwarded* value."""
    account = {"username": "admin", "password": _PASSWORD, "password_confirm": _PASSWORD}
    assert client.post("/setup", data=account).status_code == 303
    wrong = {"username": "admin", "password": "WrongPass1!"}
    return [
        client.post("/login", data=wrong, headers={"X-Forwarded-For": value}).status_code
        for value in forwarded
    ]


def test_header_from_this_machine_is_ignored_by_default(served: ClientFactory) -> None:
    """The docs say so, and uvicorn believed ``127.0.0.1`` all the same."""
    client = served("127.0.0.1")

    codes = _wrong_passwords(client, [f"192.0.2.{n}" for n in range(6)])

    assert codes == [401] * 5 + [429]


@pytest.mark.parametrize("proxy", ["127.0.0.1", _PROXY])
def test_forged_addresses_share_the_visitors_limit(served: ClientFactory, proxy: str) -> None:
    """The visitor's own entry comes first, the one the proxy adds comes last."""
    client = served(proxy, "--trusted-proxies", proxy)

    codes = _wrong_passwords(client, [f"192.0.2.{n}, {_VISITOR}" for n in range(6)])

    assert codes == [401] * 5 + [429]
    other = {"X-Forwarded-For": f"192.0.2.1, {_OTHER_VISITOR}"}
    login = {"username": "admin", "password": _PASSWORD}
    assert client.post("/login", data=login, headers=other).status_code == 303


def test_proxy_sign_in_through_a_proxy_on_this_machine(served: ClientFactory) -> None:
    """The proxy's own address decides, not the visitor's in the header."""
    client = served(
        "127.0.0.1",
        "--auth-mode=proxy",
        "--auth-proxy-header=Remote-User",
        "--trusted-proxies=127.0.0.1",
    )
    client.headers["X-Forwarded-For"] = _VISITOR

    assert client.get("/settings").status_code == 401
    assert client.get("/settings", headers={"Remote-User": "alice"}).status_code == 200


def test_proxy_sign_in_refuses_a_visitor_who_claims_a_trusted_address(
    served: ClientFactory,
) -> None:
    client = served(
        "127.0.0.1",
        "--auth-mode=proxy",
        "--auth-proxy-header=Remote-User",
        "--trusted-proxies=10.0.0.9",
    )

    headers = {"X-Forwarded-For": "10.0.0.9", "Remote-User": "alice"}
    assert client.get("/settings", headers=headers).status_code == 403
