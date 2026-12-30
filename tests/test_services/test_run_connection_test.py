"""Pinning tests for services.instance_validation.run_connection_test.

:func:`houndarr.services.instance_validation.run_connection_test`
owns the full test-connection orchestration.  The route is a thin
dispatch: it calls the service, gets a :class:`ConnectionTestOutcome`,
and feeds the three fields straight into
:func:`connection_status_response`.

These tests lock the per-branch behaviour of the service so later
edits cannot silently drift it.  Every branch of the orchestration
has one test:

* Invalid type string -> 422, "Invalid instance type."
* URL that fails the SSRF gate -> 422, URL-validation message.
* ``__UNCHANGED__`` sentinel with a non-numeric instance_id -> 422,
  "Invalid instance ID for key lookup."
* Sentinel with an instance_id that does not exist -> 422,
  "Instance not found."
* Sentinel with an existing instance_id -> uses the stored api_key
  on the probe (verified by asserting the bytes passed into the
  monkey-patched check_connection).
* Reachable=False from the probe -> 422, "Connection failed. ...", or
  "Connection failed: HTTP <status>. ..." with advice that fits the
  status when the *arr answered with an error.
* Type mismatch (app_name disagrees) -> 422, mismatch message.
* Success without instance_id (add flow) -> 200, "add this instance".
* Success with instance_id (edit flow) -> 200, "save changes".
* Success without app_name -> 200, generic success message.
* Success with app_name but no version -> 200, no-version message.
"""

from __future__ import annotations

from typing import Any

import httpx
import pytest
import respx
from cryptography.fernet import Fernet

from houndarr.services.instance_validation import (
    API_KEY_UNCHANGED,
    ConnectionCheck,
    ConnectionTestOutcome,
    run_connection_test,
)
from houndarr.services.instances import InstanceType, create_instance

pytestmark = pytest.mark.pinning


@pytest.fixture()
def master_key() -> bytes:
    """Fresh Fernet key per test."""
    return Fernet.generate_key()


@pytest.mark.asyncio()
async def test_invalid_type_returns_422() -> None:
    """Unknown type strings produce the validation error."""
    outcome = await run_connection_test(
        master_key=b"",
        type_value="not-a-type",
        url="http://sonarr:8989",
        api_key="key",
    )
    assert outcome == ConnectionTestOutcome(
        ok=False, message="Invalid instance type.", status_code=422
    )


@pytest.mark.asyncio()
async def test_ssrf_gate_blocks_loopback_literal() -> None:
    """The SSRF validator's message bubbles through unchanged."""
    outcome = await run_connection_test(
        master_key=b"",
        type_value="sonarr",
        url="http://169.254.169.254/latest/",
        api_key="key",
    )
    assert outcome.ok is False
    assert outcome.status_code == 422
    # The message is the validator's; it is specific to the reason
    # the URL is rejected.  We assert on status_code + ok flag rather
    # than on the exact wording to stay decoupled from the validator.


@pytest.mark.asyncio()
async def test_sentinel_without_instance_id_returns_422() -> None:
    """Sentinel api_key with no instance_id produces the 'Provide an API key.' error.

    The add-instance form never submits the sentinel; the edit form
    always populates instance_id.  A hand-crafted POST that sends
    ``api_key=__UNCHANGED__`` with no instance_id used to fall
    through and probe the remote with the literal sentinel string,
    producing a generic "Connection failed" message.  The guard
    surfaces the specific error instead.
    """
    outcome = await run_connection_test(
        master_key=b"",
        type_value="sonarr",
        url="http://sonarr:8989",
        api_key=API_KEY_UNCHANGED,
        instance_id="",
    )
    assert outcome == ConnectionTestOutcome(
        ok=False, message="Provide an API key.", status_code=422
    )


@pytest.mark.asyncio()
async def test_sentinel_with_non_numeric_instance_id_returns_422() -> None:
    """Sentinel path with a malformed instance_id fails fast."""
    outcome = await run_connection_test(
        master_key=b"",
        type_value="sonarr",
        url="http://sonarr:8989",
        api_key=API_KEY_UNCHANGED,
        instance_id="not-a-number",
    )
    assert outcome == ConnectionTestOutcome(
        ok=False,
        message="Invalid instance ID for key lookup.",
        status_code=422,
    )


@pytest.mark.asyncio()
async def test_sentinel_with_unknown_instance_id_returns_422(db: None, master_key: bytes) -> None:
    """A deleted instance gets a 422 like every other failure, so the dialog shows it."""
    outcome = await run_connection_test(
        master_key=master_key,
        type_value="sonarr",
        url="http://sonarr:8989",
        api_key=API_KEY_UNCHANGED,
        instance_id="9999",
    )
    assert outcome == ConnectionTestOutcome(
        ok=False, message="Instance not found.", status_code=422
    )


@pytest.mark.asyncio()
async def test_sentinel_resolves_stored_api_key(
    db: None, master_key: bytes, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The sentinel path pulls the stored decrypted api_key for the probe."""
    inst = await create_instance(
        master_key=master_key,
        name="Sonarr",
        type=InstanceType.sonarr,
        url="http://sonarr:8989",
        api_key="stored-secret",
    )

    captured: dict[str, Any] = {}

    async def fake_check_connection(instance_type: Any, url: str, api_key: str) -> ConnectionCheck:
        captured["api_key"] = api_key
        return ConnectionCheck(reachable=True, app_name="Sonarr", version="4.0.0")

    monkeypatch.setattr(
        "houndarr.services.instance_validation.check_connection", fake_check_connection
    )

    outcome = await run_connection_test(
        master_key=master_key,
        type_value="sonarr",
        url="http://sonarr:8989",
        api_key=API_KEY_UNCHANGED,
        instance_id=str(inst.core.id),
    )
    assert outcome.ok is True
    assert outcome.status_code == 200
    assert captured["api_key"] == "stored-secret"


@pytest.mark.asyncio()
async def test_unreachable_returns_422(monkeypatch: pytest.MonkeyPatch) -> None:
    """reachable=False from the probe renders the canonical failure message."""

    async def fake_check_connection(instance_type: Any, url: str, api_key: str) -> ConnectionCheck:
        return ConnectionCheck(reachable=False)

    monkeypatch.setattr(
        "houndarr.services.instance_validation.check_connection", fake_check_connection
    )

    outcome = await run_connection_test(
        master_key=b"",
        type_value="sonarr",
        url="http://sonarr:8989",
        api_key="key",
    )
    assert outcome == ConnectionTestOutcome(
        ok=False,
        message="Connection failed. Check URL/API key and try again.",
        status_code=422,
    )


@pytest.mark.asyncio()
async def test_type_mismatch_returns_422(monkeypatch: pytest.MonkeyPatch) -> None:
    """An app_name that contradicts the selected type surfaces the mismatch."""

    async def fake_check_connection(instance_type: Any, url: str, api_key: str) -> ConnectionCheck:
        return ConnectionCheck(reachable=True, app_name="Radarr", version="5.0.0")

    monkeypatch.setattr(
        "houndarr.services.instance_validation.check_connection", fake_check_connection
    )

    outcome = await run_connection_test(
        master_key=b"",
        type_value="sonarr",
        url="http://sonarr:8989",
        api_key="key",
    )
    assert outcome.ok is False
    assert outcome.status_code == 422
    # The mismatch text comes from type_mismatch_message; assert its
    # core shape.
    assert "Radarr" in outcome.message
    assert "Sonarr" in outcome.message


@pytest.mark.asyncio()
async def test_success_add_flow_uses_add_phrasing(monkeypatch: pytest.MonkeyPatch) -> None:
    """Successful probe without instance_id renders the add-phrasing."""

    async def fake_check_connection(instance_type: Any, url: str, api_key: str) -> ConnectionCheck:
        return ConnectionCheck(reachable=True, app_name="Sonarr", version="4.0.0")

    monkeypatch.setattr(
        "houndarr.services.instance_validation.check_connection", fake_check_connection
    )

    outcome = await run_connection_test(
        master_key=b"",
        type_value="sonarr",
        url="http://sonarr:8989",
        api_key="key",
    )
    assert outcome.ok is True
    assert outcome.status_code == 200
    assert outcome.message == "Connected to Sonarr v4.0.0. You can now add this instance."


@pytest.mark.asyncio()
async def test_success_edit_flow_uses_save_phrasing(monkeypatch: pytest.MonkeyPatch) -> None:
    """Successful probe with instance_id set renders the save-phrasing."""

    async def fake_check_connection(instance_type: Any, url: str, api_key: str) -> ConnectionCheck:
        return ConnectionCheck(reachable=True, app_name="Sonarr", version="4.0.0")

    monkeypatch.setattr(
        "houndarr.services.instance_validation.check_connection", fake_check_connection
    )

    outcome = await run_connection_test(
        master_key=b"",
        type_value="sonarr",
        url="http://sonarr:8989",
        api_key="key",
        instance_id="42",
    )
    assert outcome.ok is True
    assert outcome.message == "Connected to Sonarr v4.0.0. You can now save changes."


@pytest.mark.asyncio()
async def test_success_without_app_name_uses_generic_phrasing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A reachable probe that does not report app_name still succeeds."""

    async def fake_check_connection(instance_type: Any, url: str, api_key: str) -> ConnectionCheck:
        return ConnectionCheck(reachable=True)

    monkeypatch.setattr(
        "houndarr.services.instance_validation.check_connection", fake_check_connection
    )

    outcome = await run_connection_test(
        master_key=b"",
        type_value="sonarr",
        url="http://sonarr:8989",
        api_key="key",
    )
    assert outcome.ok is True
    assert outcome.message == "Connection successful. You can now add this instance."


@pytest.mark.asyncio()
async def test_success_with_app_name_no_version(monkeypatch: pytest.MonkeyPatch) -> None:
    """A probe that reports app_name without version uses the no-version message."""

    async def fake_check_connection(instance_type: Any, url: str, api_key: str) -> ConnectionCheck:
        return ConnectionCheck(reachable=True, app_name="Sonarr", version=None)

    monkeypatch.setattr(
        "houndarr.services.instance_validation.check_connection", fake_check_connection
    )

    outcome = await run_connection_test(
        master_key=b"",
        type_value="sonarr",
        url="http://sonarr:8989",
        api_key="key",
    )
    assert outcome.ok is True
    assert outcome.message == "Connected to Sonarr. You can now add this instance."


@pytest.mark.asyncio()
async def test_success_with_custom_instance_name_shows_it(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A customised instanceName is echoed so multi-instance mixups are visible."""

    async def fake_check_connection(instance_type: Any, url: str, api_key: str) -> ConnectionCheck:
        return ConnectionCheck(
            reachable=True, app_name="Radarr", version="5.11.0", instance_name="Radarr4K"
        )

    monkeypatch.setattr(
        "houndarr.services.instance_validation.check_connection", fake_check_connection
    )

    outcome = await run_connection_test(
        master_key=b"",
        type_value="radarr",
        url="http://radarr:7878",
        api_key="key",
    )
    assert outcome.ok is True
    assert outcome.message == (
        'Connected to Radarr v5.11.0 (instance "Radarr4K"). You can now add this instance.'
    )


@pytest.mark.asyncio()
async def test_success_with_default_instance_name_suppresses_it(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The factory-default instanceName (equal to the app name) stays hidden.

    Case differences do not count as customisation; upstream forks have
    shipped both casings of the default.
    """

    async def fake_check_connection(instance_type: Any, url: str, api_key: str) -> ConnectionCheck:
        return ConnectionCheck(
            reachable=True, app_name="Radarr", version="5.11.0", instance_name="radarr"
        )

    monkeypatch.setattr(
        "houndarr.services.instance_validation.check_connection", fake_check_connection
    )

    outcome = await run_connection_test(
        master_key=b"",
        type_value="radarr",
        url="http://radarr:7878",
        api_key="key",
    )
    assert outcome.ok is True
    assert outcome.message == "Connected to Radarr v5.11.0. You can now add this instance."


@pytest.mark.asyncio()
async def test_success_with_instance_name_but_no_version(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The instance-name suffix also rides the no-version message shape."""

    async def fake_check_connection(instance_type: Any, url: str, api_key: str) -> ConnectionCheck:
        return ConnectionCheck(
            reachable=True, app_name="Sonarr", version=None, instance_name="Sonarr Anime"
        )

    monkeypatch.setattr(
        "houndarr.services.instance_validation.check_connection", fake_check_connection
    )

    outcome = await run_connection_test(
        master_key=b"",
        type_value="sonarr",
        url="http://sonarr:8989",
        api_key="key",
    )
    assert outcome.ok is True
    assert outcome.message == (
        'Connected to Sonarr (instance "Sonarr Anime"). You can now add this instance.'
    )


# Failure messages, through each app's real client

_APPS = [
    ("radarr", "/api/v3", "Radarr"),
    ("sonarr", "/api/v3", "Sonarr"),
    ("lidarr", "/api/v1", "Lidarr"),
    ("readarr", "/api/v1", "Readarr"),
    ("whisparr_v2", "/api/v3", "Whisparr v2"),
    ("whisparr_v3", "/api/v3", "Whisparr v3"),
]
_APPS_WITH_ALLOWED_HOSTS = [app for app in _APPS if app[0] != "readarr"]

# ASP.NET Core's answer to a hostname its host filter does not list.
_INVALID_HOSTNAME = httpx.Response(
    400,
    html=(
        "<HTML><HEAD><TITLE>Bad Request</TITLE></HEAD>"
        "<BODY><h2>Bad Request - Invalid Hostname</h2>"
        "<hr><p>HTTP Error 400. The request hostname is invalid.</p></BODY></HTML>"
    ),
)
_PLAIN_HTTP_TO_HTTPS_PORT = httpx.Response(
    400, html="<center>The plain HTTP request was sent to HTTPS port</center>"
)
_NO_STATUS_MESSAGE = "Connection failed. Check URL/API key and try again."


async def _failed_test_message(
    type_value: str,
    api: str,
    *,
    answer: httpx.Response | None = None,
    error: Exception | None = None,
    url: str = "http://arr.example:8989",
) -> str:
    """Run a connection test against a mocked *arr and return the refusal's text."""
    with respx.mock:
        route = respx.get(path=f"{api}/system/status")
        route.mock(return_value=answer, side_effect=error)
        outcome = await run_connection_test(
            master_key=b"", type_value=type_value, url=url, api_key="secret-key"
        )
        assert route.call_count == 1
    assert outcome.ok is False
    assert outcome.status_code == 422
    return outcome.message


@pytest.mark.asyncio()
@pytest.mark.parametrize(("type_value", "api", "app"), _APPS_WITH_ALLOWED_HOSTS)
async def test_refused_hostname_points_at_allowed_hosts(
    type_value: str, api: str, app: str
) -> None:
    """The host filter's 400 names the hostname to list and the restart it needs (#1028)."""
    message = await _failed_test_message(type_value, api, answer=_INVALID_HOSTNAME)
    assert message == (
        f'Connection failed: HTTP 400. {app} refused the hostname "arr.example". '
        f"In {app}, add it to Allowed Hosts under Settings > General, then restart {app}."
    )


@pytest.mark.asyncio()
@pytest.mark.parametrize("charset", ["hex", "utf-16"])
async def test_refusal_body_with_a_charset_python_cannot_read(charset: str) -> None:
    """The body is matched as bytes: decoding it with these codecs raises."""
    answer = httpx.Response(
        400,
        content=b"Bad Request - Invalid Hostname.",
        headers={"Content-Type": f"text/html; charset={charset}"},
    )
    message = await _failed_test_message("sonarr", "/api/v3", answer=answer)
    assert 'Sonarr refused the hostname "arr.example".' in message


@pytest.mark.asyncio()
@pytest.mark.parametrize(("type_value", "api", "app"), _APPS)
async def test_other_http_400_points_at_the_url(type_value: str, api: str, app: str) -> None:
    """A 400 that is not the host filter's never mentions Allowed Hosts."""
    message = await _failed_test_message(type_value, api, answer=_PLAIN_HTTP_TO_HTTPS_PORT)
    assert message == (
        "Connection failed: HTTP 400. Check the URL, including http or https, "
        f"and any reverse proxy in front of {app}."
    )


@pytest.mark.asyncio()
async def test_a_fork_added_as_readarr_is_told_about_allowed_hosts() -> None:
    """Chaptarr is added as Readarr and has the setting; Readarr itself does not."""
    message = await _failed_test_message("readarr", "/api/v1", answer=_INVALID_HOSTNAME)
    assert message == (
        'Connection failed: HTTP 400. The app refused the hostname "arr.example". '
        "If it has Allowed Hosts under Settings > General, as Chaptarr does, add it there, "
        "then restart the app."
    )


@pytest.mark.asyncio()
@pytest.mark.parametrize("status", [500, 502, 503, 504, 522])
async def test_server_error_says_to_try_again(status: int) -> None:
    """A starting *arr answers 503, so the API key is not what to check."""
    message = await _failed_test_message("sonarr", "/api/v3", answer=httpx.Response(status))
    assert message == (
        f"Connection failed: HTTP {status}. Sonarr, or a proxy in front of it, "
        "cannot answer right now. Try again shortly."
    )


@pytest.mark.asyncio()
@pytest.mark.parametrize(("type_value", "api"), [("radarr", "/api/v3"), ("readarr", "/api/v1")])
async def test_http_404_asks_for_the_type_too(type_value: str, api: str) -> None:
    """Lidarr and Readarr serve /api/v1 and the rest /api/v3, so a wrong type is a 404."""
    message = await _failed_test_message(type_value, api, answer=httpx.Response(404))
    assert message == (
        "Connection failed: HTTP 404. Check the URL, and that the type matches the app."
    )


@pytest.mark.asyncio()
@pytest.mark.parametrize("status", [302, 307, 401, 403, 407, 429])
async def test_other_statuses_are_named(status: int) -> None:
    """Every other refusal keeps the URL and API key advice and names its status."""
    message = await _failed_test_message("sonarr", "/api/v3", answer=httpx.Response(status))
    assert message == f"Connection failed: HTTP {status}. Check URL/API key and try again."


@pytest.mark.asyncio()
@pytest.mark.parametrize(
    "error",
    [
        httpx.ConnectError("refused"),
        httpx.ReadTimeout(""),
        httpx.DecodingError("bad gzip"),
    ],
    ids=lambda error: type(error).__name__,
)
async def test_no_answer_names_no_status(error: Exception) -> None:
    """Without an answer there is no status to name."""
    assert await _failed_test_message("sonarr", "/api/v3", error=error) == _NO_STATUS_MESSAGE


@pytest.mark.asyncio()
@pytest.mark.parametrize(
    "answer",
    [
        httpx.Response(200, html="<title>Log in</title>"),
        httpx.Response(200, json=["not", "a", "status"]),
        httpx.Response(302, headers={"Location": "http://127.0.0.1/login"}),
    ],
    ids=["login-page", "wrong-shape", "redirect-to-loopback"],
)
async def test_unusable_answer_names_no_status(answer: httpx.Response) -> None:
    """An answer Houndarr cannot use keeps the plain message."""
    assert await _failed_test_message("sonarr", "/api/v3", answer=answer) == _NO_STATUS_MESSAGE


@pytest.mark.asyncio()
@pytest.mark.parametrize(
    ("url", "api_key"),
    [
        ("http://sonarr:abc", "key"),
        ("http://sonarr:8989", "kéy"),
        # An address, since some resolvers refuse this port before the connect does.
        ("http://192.0.2.1:89890", "key"),
    ],
    ids=["port-not-a-number", "key-not-ascii", "port-out-of-range"],
)
async def test_input_the_client_refuses_fails_the_test(url: str, api_key: str) -> None:
    """These raise before a connection is made, two of them while the client is built."""
    outcome = await run_connection_test(
        master_key=b"", type_value="sonarr", url=url, api_key=api_key
    )
    assert outcome == ConnectionTestOutcome(ok=False, message=_NO_STATUS_MESSAGE, status_code=422)


@pytest.mark.asyncio()
@pytest.mark.parametrize(
    ("url", "hostname"),
    [
        ("http://bob:hunter2@sonarr.lan:8989/sonarr", "sonarr.lan"),
        ("http://bob:hunter2@Sonarr.LAN:8989/", "sonarr.lan"),
        ("http://[fd00::10]:8989", "fd00::10"),
        ("http://192.168.0.100:8989", "192.168.0.100"),
    ],
)
async def test_refused_hostname_is_the_only_part_of_the_url_shown(url: str, hostname: str) -> None:
    """The message never carries the URL's login, port or path, nor the API key."""
    path = httpx.URL(url).path.rstrip("/")
    message = await _failed_test_message(
        "sonarr", f"{path}/api/v3", answer=_INVALID_HOSTNAME, url=url
    )
    assert f'refused the hostname "{hostname}".' in message
    for secret in ("bob", "hunter2", "8989", "secret-key"):
        assert secret not in message


def test_failed_check_repr_keeps_the_url_password_out() -> None:
    """The error's own text holds the full URL, so the repr leaves it out."""
    error = httpx.ConnectError("for url 'http://bob:hunter2@sonarr:8989'")
    assert "hunter2" not in repr(ConnectionCheck(reachable=False, error=error))


def test_connection_test_outcome_is_frozen_slotted() -> None:
    """ConnectionTestOutcome stays frozen + slotted for the slots audit."""
    import dataclasses

    assert dataclasses.is_dataclass(ConnectionTestOutcome)
    params = ConnectionTestOutcome.__dataclass_params__  # type: ignore[attr-defined]
    assert params.frozen is True
    assert "__slots__" in ConnectionTestOutcome.__dict__
