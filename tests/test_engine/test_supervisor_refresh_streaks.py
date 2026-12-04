"""A refused or unreadable *arr read during the snapshot refresh warns once per streak.

The refresh runs every 10 minutes.  A wanted list or total the *arr refuses
(a 401, a 503, a login page, a payload that does not parse) logs one WARNING
with the reason, keeps the traceback at DEBUG, and logs one INFO once a read
works again.  Transport errors keep their own branch, and any other
exception still logs ERROR with its traceback.
"""

from __future__ import annotations

import logging
from typing import Any
from unittest.mock import AsyncMock, patch

import httpx
import pytest
import respx

from houndarr.database import get_db
from houndarr.engine import supervisor as supervisor_module
from houndarr.engine.supervisor import Supervisor
from houndarr.errors import ClientTransportError
from houndarr.services.instances import Instance, InstanceType
from tests.mock_arr.server import SeedConfig, create_app

from .conftest import MASTER_KEY, make_instance

_MOCK = "http://mock-arr"
_LOGGER = "houndarr.engine.supervisor"


def _serve_mock(config: SeedConfig | None = None) -> respx.ASGIHandler:
    handler = respx.ASGIHandler(create_app(config))
    return handler


def _sonarr(**overrides: Any) -> Instance:
    defaults: dict[str, Any] = {
        "instance_id": 1,
        "itype": InstanceType.sonarr,
        "url": f"{_MOCK}/sonarr",
        "cutoff_enabled": True,
    }
    return make_instance(**{**defaults, **overrides})


def _lines(caplog: pytest.LogCaptureFixture, word: str) -> list[tuple[int, str, bool]]:
    """Return (level, message, has traceback) for the supervisor's lines containing *word*."""
    return [
        (r.levelno, r.getMessage(), r.exc_info is not None)
        for r in caplog.records
        if r.name == _LOGGER and word in r.getMessage()
    ]


async def _seed_cooldown(instance_id: int, item_id: int) -> None:
    async with get_db() as conn:
        await conn.execute(
            "INSERT INTO cooldowns (instance_id, item_id, item_type, search_kind, searched_at)"
            " VALUES (?, ?, 'episode', 'missing', datetime('now'))",
            (instance_id, item_id),
        )
        await conn.commit()


async def _cooldown_ids(instance_id: int) -> set[int]:
    async with get_db() as conn:
        async with conn.execute(
            "SELECT item_id FROM cooldowns WHERE instance_id = ?", (instance_id,)
        ) as cur:
            return {int(row["item_id"]) for row in await cur.fetchall()}


# ---------------------------------------------------------------------------
# Reconcile fetch
# ---------------------------------------------------------------------------


@pytest.mark.asyncio()
@respx.mock
@pytest.mark.parametrize(
    ("response", "reason"),
    [
        (httpx.Response(401), "(HTTP 401 from /sonarr/api/v3/wanted/cutoff)"),
        (httpx.Response(503), "(HTTP 503 from /sonarr/api/v3/wanted/cutoff)"),
        (
            httpx.Response(200, json={"page": 1, "records": "none"}),
            "(answer did not have the expected shape)",
        ),
        (
            httpx.Response(200, text="<html>sign in</html>"),
            "(answer was not JSON, such as a login page)",
        ),
        (
            httpx.Response(200, content=b"\x80\x81"),
            "(answer was not JSON, such as a login page)",
        ),
    ],
    ids=["401", "503", "malformed", "not-json", "not-utf-8"],
)
async def test_a_refused_reconcile_read_warns_once_then_logs_recovery(
    seeded_instances: None,
    caplog: pytest.LogCaptureFixture,
    response: httpx.Response,
    reason: str,
) -> None:
    handler = _serve_mock()
    cutoff_walk = respx.get(url__regex=r"/sonarr/api/v3/wanted/cutoff\?page=1&pageSize=250&")
    cutoff_walk.mock(return_value=response)
    respx.route(host="mock-arr").mock(side_effect=handler)
    await _seed_cooldown(1, 999_999)
    supervisor = Supervisor(master_key=MASTER_KEY)
    instance = _sonarr()

    with caplog.at_level(logging.DEBUG, logger=_LOGGER):
        for _ in range(3):
            await supervisor._refresh_one_snapshot(instance)
        kept = await _cooldown_ids(1)
        cutoff_walk.mock(side_effect=handler)
        for _ in range(2):
            await supervisor._refresh_one_snapshot(instance)

    lines = _lines(caplog, "reconcile")
    warnings = [message for level, message, _ in lines if level == logging.WARNING]
    assert len(warnings) == 1
    assert reason in warnings[0]
    assert warnings[0].startswith("Supervisor: reconcile fetch failed for 'Test Instance' (")
    assert warnings[0].endswith("; keeping existing cooldowns.")
    assert "\n" not in warnings[0]
    assert [level for level, _, tb in lines if tb] == [logging.DEBUG] * 3
    assert [m for level, m, _ in lines if level == logging.INFO] == [
        "Supervisor: reconcile fetch for 'Test Instance' works again"
    ]
    assert not [r.getMessage() for r in caplog.records if r.levelno >= logging.ERROR]
    assert 999_999 in kept
    assert 999_999 not in await _cooldown_ids(1)


# ---------------------------------------------------------------------------
# Snapshot read
# ---------------------------------------------------------------------------


@pytest.mark.asyncio()
@respx.mock
@pytest.mark.parametrize(
    ("route", "config", "reason"),
    [
        (
            r"/sonarr/api/v3/wanted/missing\?page=1&pageSize=1&",
            None,
            "(wanted total: HTTP 401 from /api/v3/wanted/missing)",
        ),
        (
            r"/sonarr/api/v3/wanted/missing\?page=2&pageSize=250&",
            SeedConfig(sonarr_series=60),
            "(HTTP 401 from /sonarr/api/v3/wanted/missing)",
        ),
    ],
    ids=["total", "page-2"],
)
async def test_a_refused_snapshot_read_warns_once_then_logs_recovery(
    seeded_instances: None,
    caplog: pytest.LogCaptureFixture,
    route: str,
    config: SeedConfig | None,
    reason: str,
) -> None:
    handler = _serve_mock(config)
    refused = respx.get(url__regex=route)
    refused.mock(return_value=httpx.Response(401))
    respx.route(host="mock-arr").mock(side_effect=handler)
    supervisor = Supervisor(master_key=MASTER_KEY)
    instance = _sonarr()

    with caplog.at_level(logging.DEBUG, logger=_LOGGER):
        for _ in range(3):
            await supervisor._refresh_one_snapshot(instance)
        refused.mock(side_effect=handler)
        for _ in range(2):
            await supervisor._refresh_one_snapshot(instance)

    lines = _lines(caplog, "snapshot refresh")
    warnings = [message for level, message, _ in lines if level == logging.WARNING]
    assert warnings == [
        f"Supervisor: snapshot refresh failed for 'Test Instance' {reason}; dashboard counts"
        " keep their last-known values until a refresh succeeds"
    ]
    assert [level for level, _, tb in lines if tb] == [logging.DEBUG] * 3
    assert [m for level, m, _ in lines if level == logging.INFO] == [
        "Supervisor: snapshot refresh for 'Test Instance' works again"
    ]
    assert not [r.getMessage() for r in caplog.records if r.levelno >= logging.ERROR]


@pytest.mark.asyncio()
@respx.mock
async def test_a_refused_whisparr_v3_library_read_warns_once(
    seeded_instances: None, caplog: pytest.LogCaptureFixture
) -> None:
    handler = _serve_mock()
    respx.get(url__regex=r"/whisparr_v3/api/v3/movie").mock(return_value=httpx.Response(401))
    respx.route(host="mock-arr").mock(side_effect=handler)
    supervisor = Supervisor(master_key=MASTER_KEY)
    instance = make_instance(
        instance_id=6, itype=InstanceType.whisparr_v3, url=f"{_MOCK}/whisparr_v3"
    )

    with caplog.at_level(logging.DEBUG, logger=_LOGGER):
        for _ in range(2):
            await supervisor._refresh_one_snapshot(instance)

    lines = _lines(caplog, "snapshot refresh")
    warnings = [message for level, message, _ in lines if level == logging.WARNING]
    assert len(warnings) == 1
    assert "HTTP 401 from" in warnings[0]
    assert not [r.getMessage() for r in caplog.records if r.levelno >= logging.ERROR]


@pytest.mark.asyncio()
@pytest.mark.parametrize(
    "error",
    [httpx.ConnectError("connection refused"), ClientTransportError("transport down")],
    ids=["httpx", "client"],
)
async def test_a_transport_error_keeps_its_own_branch(
    seeded_instances: None, caplog: pytest.LogCaptureFixture, error: Exception
) -> None:
    supervisor = Supervisor(master_key=MASTER_KEY)
    instance = _sonarr(url="http://user:hunter2@sonarr:8989")

    with (
        caplog.at_level(logging.DEBUG, logger=_LOGGER),
        patch.object(
            supervisor_module.get_adapter(InstanceType.sonarr),
            "fetch_instance_snapshot",
            AsyncMock(side_effect=error),
        ),
    ):
        for _ in range(2):
            await supervisor._refresh_one_snapshot(instance)

    lines = _lines(caplog, "snapshot refresh")
    assert [level for level, _, _ in lines] == [logging.WARNING, logging.DEBUG]
    assert "(http://user:[secure]@sonarr:8989)" in lines[0][1]
    assert "hunter2" not in lines[0][1]
    assert not [message for level, message, _ in lines if level == logging.INFO]


@pytest.mark.asyncio()
async def test_a_refused_read_between_two_outages_lets_the_second_warn(
    seeded_instances: None, caplog: pytest.LogCaptureFixture
) -> None:
    """Outage, then the *arr answers with a 401, then a second outage: each warns."""
    supervisor = Supervisor(master_key=MASTER_KEY)
    request = httpx.Request("GET", "http://sonarr:8989/api/v3/wanted/missing")
    refused = httpx.HTTPStatusError(
        "401", request=request, response=httpx.Response(401, request=request)
    )
    outage = httpx.ConnectError("connection refused")

    with (
        caplog.at_level(logging.DEBUG, logger=_LOGGER),
        patch.object(
            supervisor_module.get_adapter(InstanceType.sonarr),
            "fetch_instance_snapshot",
            AsyncMock(side_effect=[outage, refused, outage]),
        ),
    ):
        for _ in range(3):
            await supervisor._refresh_one_snapshot(_sonarr())

    warnings = [m for level, m, _ in _lines(caplog, "snapshot refresh") if level == logging.WARNING]
    assert len(warnings) == 3
    assert "(HTTP 401 from /api/v3/wanted/missing)" in warnings[1]


@pytest.mark.asyncio()
async def test_stopping_the_instance_warns_about_an_outage_again(
    seeded_instances: None, caplog: pytest.LogCaptureFixture
) -> None:
    supervisor = Supervisor(master_key=MASTER_KEY)
    instance = _sonarr()

    with (
        caplog.at_level(logging.DEBUG, logger=_LOGGER),
        patch.object(
            supervisor_module.get_adapter(InstanceType.sonarr),
            "fetch_instance_snapshot",
            AsyncMock(side_effect=httpx.ConnectError("connection refused")),
        ),
    ):
        for _ in range(2):
            await supervisor._refresh_one_snapshot(instance)
        await supervisor.stop_instance_task(1)
        await supervisor._refresh_one_snapshot(instance)

    levels = [level for level, _, _ in _lines(caplog, "snapshot refresh")]
    assert levels == [logging.WARNING, logging.DEBUG, logging.WARNING]


@pytest.mark.asyncio()
async def test_any_other_snapshot_error_still_logs_an_error_with_traceback(
    seeded_instances: None, caplog: pytest.LogCaptureFixture
) -> None:
    supervisor = Supervisor(master_key=MASTER_KEY)

    with (
        caplog.at_level(logging.DEBUG, logger=_LOGGER),
        patch.object(
            supervisor_module.get_adapter(InstanceType.sonarr),
            "fetch_instance_snapshot",
            AsyncMock(side_effect=RuntimeError("bug")),
        ),
    ):
        await supervisor._refresh_one_snapshot(_sonarr())

    assert _lines(caplog, "snapshot refresh") == [
        (logging.ERROR, "Supervisor: snapshot refresh failed for 'Test Instance'", True)
    ]


@pytest.mark.asyncio()
@respx.mock
async def test_stopping_the_instance_starts_new_streaks(
    seeded_instances: None, caplog: pytest.LogCaptureFixture
) -> None:
    handler = _serve_mock()
    respx.get(url__regex=r"/sonarr/api/v3/wanted/cutoff\?page=1&pageSize=250&").mock(
        return_value=httpx.Response(401)
    )
    total = respx.get(url__regex=r"/sonarr/api/v3/wanted/missing\?page=1&pageSize=1&")
    total.mock(return_value=httpx.Response(401))
    respx.route(host="mock-arr").mock(side_effect=handler)
    supervisor = Supervisor(master_key=MASTER_KEY)
    instance = _sonarr()

    with caplog.at_level(logging.DEBUG, logger=_LOGGER):
        for _ in range(2):
            await supervisor._refresh_one_snapshot(instance)
        await supervisor.stop_instance_task(1)
        await supervisor._refresh_one_snapshot(instance)
        total.mock(side_effect=handler)
        for _ in range(2):
            await supervisor._refresh_one_snapshot(instance)
        await supervisor.stop_instance_task(1)
        await supervisor._refresh_one_snapshot(instance)

    warned = [
        m.split(" for ")[0] for level, m, _ in _lines(caplog, "failed") if level == logging.WARNING
    ]
    assert warned == [
        "Supervisor: snapshot refresh failed",
        "Supervisor: snapshot refresh failed",
        "Supervisor: reconcile fetch failed",
        "Supervisor: reconcile fetch failed",
    ]


def test_the_reason_for_an_http_status_error_is_one_line_without_host_or_query() -> None:
    request = httpx.Request("GET", "http://user:pw@sonarr:8989/base/api/v3/wanted/cutoff?page=1")
    error = httpx.HTTPStatusError(
        "Client error '401 Unauthorized' for url '...'\nFor more information check: ...",
        request=request,
        response=httpx.Response(401, request=request),
    )

    assert supervisor_module._read_failure_reason(error) == (
        "HTTP 401 from /base/api/v3/wanted/cutoff"
    )
