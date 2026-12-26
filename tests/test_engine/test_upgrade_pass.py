"""Tests for _run_upgrade_pass() hard caps, rotation, and offset persistence."""

from __future__ import annotations

import logging
from typing import Any
from unittest.mock import AsyncMock, patch

import httpx
import pytest
import respx

from houndarr.engine.search_loop import CycleReport, run_instance_search
from houndarr.errors import ClientTransportError
from houndarr.services.cooldown import record_search
from houndarr.services.instances import InstanceType

from .conftest import (
    _COMMAND_RESP,
    MASTER_KEY,
    RADARR_URL,
    SONARR_URL,
    WHISPARR_V2_URL,
    get_log_rows,
    make_instance,
    stored_offsets,
    sync_instance_row,
)

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

_EMPTY_PAGE: dict[str, Any] = {
    "page": 1,
    "pageSize": 10,
    "totalRecords": 0,
    "records": [],
}


def _warnings(caplog: pytest.LogCaptureFixture) -> list[str]:
    return [r.getMessage() for r in caplog.records if r.levelno == logging.WARNING]


def _radarr_instance(**overrides: Any) -> Any:
    defaults: dict[str, Any] = {
        "instance_id": 2,
        "itype": InstanceType.radarr,
        "batch_size": 0,
        "hourly_cap": 0,
        "cooldown_days": 7,
        "upgrade_enabled": True,
        "upgrade_batch_size": 3,
        "upgrade_hourly_cap": 5,
        "upgrade_cooldown_days": 90,
    }
    defaults.update(overrides)
    return make_instance(**defaults)


def _sonarr_instance(**overrides: Any) -> Any:
    defaults: dict[str, Any] = {
        "instance_id": 1,
        "itype": InstanceType.sonarr,
        "batch_size": 0,
        "hourly_cap": 0,
        "cooldown_days": 7,
        "upgrade_enabled": True,
        "upgrade_batch_size": 3,
        "upgrade_hourly_cap": 5,
        "upgrade_cooldown_days": 90,
    }
    defaults.update(overrides)
    return make_instance(**defaults)


def _whisparr_v2_instance(**overrides: Any) -> Any:
    defaults: dict[str, Any] = {
        "instance_id": 5,
        "itype": InstanceType.whisparr_v2,
        "batch_size": 0,
        "hourly_cap": 0,
        "cooldown_days": 7,
        "upgrade_enabled": True,
        "upgrade_batch_size": 3,
        "upgrade_hourly_cap": 5,
        "upgrade_cooldown_days": 90,
    }
    defaults.update(overrides)
    return make_instance(**defaults)


def _lidarr_instance(**overrides: Any) -> Any:
    defaults: dict[str, Any] = {
        "instance_id": 3,
        "itype": InstanceType.lidarr,
        "batch_size": 0,
        "hourly_cap": 0,
        "cooldown_days": 7,
        "upgrade_enabled": True,
        "upgrade_batch_size": 3,
        "upgrade_hourly_cap": 5,
        "upgrade_cooldown_days": 90,
    }
    defaults.update(overrides)
    return make_instance(**defaults)


def _readarr_instance(**overrides: Any) -> Any:
    defaults: dict[str, Any] = {
        "instance_id": 4,
        "itype": InstanceType.readarr,
        "batch_size": 0,
        "hourly_cap": 0,
        "cooldown_days": 7,
        "upgrade_enabled": True,
        "upgrade_batch_size": 3,
        "upgrade_hourly_cap": 5,
        "upgrade_cooldown_days": 90,
    }
    defaults.update(overrides)
    return make_instance(**defaults)


def _library_movie(movie_id: int, cutoff_met: bool = True) -> dict[str, Any]:
    """Radarr library movie record eligible for upgrade."""
    return {
        "id": movie_id,
        "title": f"Movie {movie_id}",
        "year": 2023,
        "monitored": True,
        "hasFile": True,
        "movieFile": {"qualityCutoffNotMet": not cutoff_met},
        "inCinemas": "2023-01-01T00:00:00Z",
        "physicalRelease": None,
        "digitalRelease": None,
    }


def _mock_radarr_empty_missing() -> None:
    respx.get(f"{RADARR_URL}/api/v3/wanted/missing").mock(
        return_value=httpx.Response(200, json=_EMPTY_PAGE),
    )


def _mock_radarr_library(movies: list[dict[str, Any]]) -> None:
    respx.get(f"{RADARR_URL}/api/v3/movie").mock(
        return_value=httpx.Response(200, json=movies),
    )


def _mock_radarr_command() -> None:
    respx.post(f"{RADARR_URL}/api/v3/command").mock(
        return_value=httpx.Response(201, json=_COMMAND_RESP),
    )


# ---------------------------------------------------------------------------
# Batch size hard cap tests
# ---------------------------------------------------------------------------


@pytest.mark.asyncio()
@respx.mock
@patch(
    "houndarr.engine.search_loop.update_instance_offset",
    new_callable=AsyncMock,
)
async def test_upgrade_batch_size_clamped_to_5(
    mock_update: AsyncMock,
    seeded_instances: None,
) -> None:
    """upgrade_batch_size=10 is clamped to hard cap of 5."""
    movies = [_library_movie(200 + i) for i in range(8)]
    _mock_radarr_empty_missing()
    _mock_radarr_library(movies)
    _mock_radarr_command()

    inst = _radarr_instance(upgrade_batch_size=10, upgrade_hourly_cap=5)
    await run_instance_search(inst, MASTER_KEY)

    rows = await get_log_rows()
    upgrade_searched = [
        r for r in rows if r["action"] == "searched" and r["search_kind"] == "upgrade"
    ]
    assert len(upgrade_searched) == 5


@pytest.mark.asyncio()
@respx.mock
@patch(
    "houndarr.engine.search_loop.update_instance_offset",
    new_callable=AsyncMock,
)
async def test_upgrade_batch_size_3_not_clamped(
    mock_update: AsyncMock,
    seeded_instances: None,
) -> None:
    """upgrade_batch_size=3 is under hard cap; 3 items searched."""
    movies = [_library_movie(200 + i) for i in range(5)]
    _mock_radarr_empty_missing()
    _mock_radarr_library(movies)
    _mock_radarr_command()

    inst = _radarr_instance(upgrade_batch_size=3, upgrade_hourly_cap=5)
    await run_instance_search(inst, MASTER_KEY)

    rows = await get_log_rows()
    upgrade_searched = [
        r for r in rows if r["action"] == "searched" and r["search_kind"] == "upgrade"
    ]
    assert len(upgrade_searched) == 3


# ---------------------------------------------------------------------------
# Hourly cap hard cap tests
# ---------------------------------------------------------------------------


@pytest.mark.asyncio()
@respx.mock
@patch(
    "houndarr.engine.search_loop.update_instance_offset",
    new_callable=AsyncMock,
)
async def test_upgrade_hourly_cap_clamped_to_5(
    mock_update: AsyncMock,
    seeded_instances: None,
) -> None:
    """upgrade_hourly_cap=10 is clamped to 5."""
    movies = [_library_movie(200 + i) for i in range(8)]
    _mock_radarr_empty_missing()
    _mock_radarr_library(movies)
    _mock_radarr_command()

    inst = _radarr_instance(
        upgrade_batch_size=5,
        upgrade_hourly_cap=10,
    )
    await run_instance_search(inst, MASTER_KEY)

    rows = await get_log_rows()
    upgrade_searched = [
        r for r in rows if r["action"] == "searched" and r["search_kind"] == "upgrade"
    ]
    assert len(upgrade_searched) == 5


@pytest.mark.asyncio()
@respx.mock
@patch(
    "houndarr.engine.search_loop.update_instance_offset",
    new_callable=AsyncMock,
)
async def test_upgrade_hourly_cap_1_not_clamped(
    mock_update: AsyncMock,
    seeded_instances: None,
) -> None:
    """upgrade_hourly_cap=1: only 1 item searched despite 3 available."""
    movies = [_library_movie(200 + i) for i in range(3)]
    _mock_radarr_empty_missing()
    _mock_radarr_library(movies)
    _mock_radarr_command()

    inst = _radarr_instance(
        upgrade_batch_size=5,
        upgrade_hourly_cap=1,
    )
    await run_instance_search(inst, MASTER_KEY)

    rows = await get_log_rows()
    upgrade_searched = [
        r for r in rows if r["action"] == "searched" and r["search_kind"] == "upgrade"
    ]
    assert len(upgrade_searched) == 1


# ---------------------------------------------------------------------------
# Cooldown days min clamp
# ---------------------------------------------------------------------------


@pytest.mark.asyncio()
@respx.mock
@patch(
    "houndarr.engine.search_loop.update_instance_offset",
    new_callable=AsyncMock,
)
async def test_upgrade_cooldown_days_clamped_to_min_7(
    mock_update: AsyncMock,
    seeded_instances: None,
) -> None:
    """upgrade_cooldown_days=3 is clamped to minimum 7."""
    from datetime import UTC, datetime, timedelta

    from houndarr.database import get_db

    # Record a search 4 days ago (within 7-day window, outside 3-day window)
    four_days_ago = (datetime.now(UTC) - timedelta(days=4)).strftime("%Y-%m-%dT%H:%M:%S.%f") + "Z"
    movies = [_library_movie(200)]
    _mock_radarr_empty_missing()
    _mock_radarr_library(movies)
    _mock_radarr_command()

    # Manually insert cooldown 4 days old
    async with get_db() as conn:
        await conn.execute(
            "INSERT INTO cooldowns (instance_id, item_id, item_type, searched_at)"
            " VALUES (?, ?, ?, ?)",
            (2, 200, "movie", four_days_ago),
        )
        await conn.commit()

    inst = _radarr_instance(upgrade_cooldown_days=3)
    await run_instance_search(inst, MASTER_KEY)

    rows = await get_log_rows()
    upgrade_searched = [
        r for r in rows if r["action"] == "searched" and r["search_kind"] == "upgrade"
    ]
    # Clamped to 7 days, so 4-day-old cooldown still blocks
    assert len(upgrade_searched) == 0


@pytest.mark.asyncio()
@respx.mock
@patch(
    "houndarr.engine.search_loop.update_instance_offset",
    new_callable=AsyncMock,
)
async def test_upgrade_cooldown_days_90_not_clamped(
    mock_update: AsyncMock,
    seeded_instances: None,
) -> None:
    """upgrade_cooldown_days=90 stays at 90 (above min)."""
    from datetime import UTC, datetime, timedelta

    from houndarr.database import get_db

    # Record a search 10 days ago (within 90-day window)
    ten_days_ago = (datetime.now(UTC) - timedelta(days=10)).strftime("%Y-%m-%dT%H:%M:%S.%f") + "Z"
    movies = [_library_movie(200)]
    _mock_radarr_empty_missing()
    _mock_radarr_library(movies)
    _mock_radarr_command()

    async with get_db() as conn:
        await conn.execute(
            "INSERT INTO cooldowns (instance_id, item_id, item_type, searched_at)"
            " VALUES (?, ?, ?, ?)",
            (2, 200, "movie", ten_days_ago),
        )
        await conn.commit()

    inst = _radarr_instance(upgrade_cooldown_days=90)
    await run_instance_search(inst, MASTER_KEY)

    rows = await get_log_rows()
    upgrade_searched = [
        r for r in rows if r["action"] == "searched" and r["search_kind"] == "upgrade"
    ]
    # 10 days < 90 day cooldown, so still blocked
    assert len(upgrade_searched) == 0


# ---------------------------------------------------------------------------
# Zero batch size
# ---------------------------------------------------------------------------


@pytest.mark.asyncio()
@respx.mock
@patch(
    "houndarr.engine.search_loop.update_instance_offset",
    new_callable=AsyncMock,
)
async def test_upgrade_zero_batch_size_returns_zero(
    mock_update: AsyncMock,
    seeded_instances: None,
) -> None:
    """upgrade_batch_size=0 returns 0 immediately."""
    _mock_radarr_empty_missing()
    _mock_radarr_library([_library_movie(200)])
    _mock_radarr_command()

    inst = _radarr_instance(upgrade_batch_size=0)
    count = await run_instance_search(inst, MASTER_KEY)

    assert count == 0


# ---------------------------------------------------------------------------
# Empty pool
# ---------------------------------------------------------------------------


@pytest.mark.asyncio()
@respx.mock
@patch(
    "houndarr.engine.search_loop.update_instance_offset",
    new_callable=AsyncMock,
)
async def test_upgrade_empty_pool_logs_info(
    mock_update: AsyncMock,
    seeded_instances: None,
) -> None:
    """Empty library logs one info row with the user-facing phrasing."""
    from houndarr.services.cooldown import _reset_info_log_cache

    _reset_info_log_cache()
    _mock_radarr_empty_missing()
    _mock_radarr_library([])
    _mock_radarr_command()

    inst = _radarr_instance()
    await run_instance_search(inst, MASTER_KEY)

    rows = await get_log_rows()
    info_rows = [r for r in rows if r["action"] == "info" and r["search_kind"] == "upgrade"]
    assert len(info_rows) == 1
    assert "nothing to upgrade right now" in (info_rows[0].get("message") or "")


@pytest.mark.asyncio()
@respx.mock
@patch(
    "houndarr.engine.search_loop.update_instance_offset",
    new_callable=AsyncMock,
)
async def test_upgrade_empty_pool_returns_zero(
    mock_update: AsyncMock,
    seeded_instances: None,
) -> None:
    """Empty library returns 0."""
    _mock_radarr_empty_missing()
    _mock_radarr_library([])
    _mock_radarr_command()

    inst = _radarr_instance()
    count = await run_instance_search(inst, MASTER_KEY)

    assert count == 0


# ---------------------------------------------------------------------------
# Pool fetch error
# ---------------------------------------------------------------------------


@pytest.mark.asyncio()
@respx.mock
@patch(
    "houndarr.engine.search_loop.update_instance_offset",
    new_callable=AsyncMock,
)
@pytest.mark.parametrize(
    ("failure", "answered", "reason"),
    [
        (httpx.ReadTimeout("slow"), False, "slow"),
        (httpx.RemoteProtocolError("reset"), False, "reset"),
        (httpx.Response(500), True, "HTTP 500 from /api/v3/movie"),
        (httpx.Response(502), False, "HTTP 502 from /api/v3/movie"),
        (httpx.Response(503), True, "HTTP 503 from /api/v3/movie"),
        (httpx.Response(504), False, "HTTP 504 from /api/v3/movie"),
        (httpx.Response(408), True, "HTTP 408 from /api/v3/movie"),
        (httpx.Response(429), True, "HTTP 429 from /api/v3/movie"),
        (
            httpx.Response(200, json={"not": "a list"}),
            True,
            "answer did not have the expected shape",
        ),
    ],
    ids=["read-timeout", "protocol", "500", "502", "503", "504", "408", "429", "bad-payload"],
)
async def test_upgrade_pool_fetch_transient_error_defers_without_rows(
    mock_update: AsyncMock,
    seeded_instances: None,
    caplog: pytest.LogCaptureFixture,
    failure: httpx.Response | Exception,
    answered: bool,
    reason: str,
) -> None:
    """A transient library fetch failure defers the pass and writes no row.

    No ``error`` row, so a flaky *arr does not spam the log feed (#620).
    No ``nothing to upgrade right now`` row either: the list was never
    read, and that row would read as healthy over an earlier error.  A
    status code or a payload still proves the *arr answered, which ends
    an outage; a proxy's 502 or 504 says the *arr behind it did not.
    """
    _mock_radarr_empty_missing()
    route = respx.get(f"{RADARR_URL}/api/v3/movie")
    if isinstance(failure, httpx.Response):
        route.mock(return_value=failure)
    else:
        route.mock(side_effect=failure)

    report = CycleReport()
    count = await run_instance_search(_radarr_instance(), MASTER_KEY, report=report)

    assert count == 0
    assert report.upgrade_deferred is True
    assert report.reached is answered
    assert [r for r in await get_log_rows() if r["search_kind"] == "upgrade"] == []
    assert _warnings(caplog) == [f"[Test Instance] upgrade pool fetch deferred: {reason}"]


@pytest.mark.asyncio()
@respx.mock
@patch(
    "houndarr.engine.search_loop.update_instance_offset",
    new_callable=AsyncMock,
)
@pytest.mark.parametrize(
    ("answer", "reason"),
    [
        *(
            (
                httpx.Response(status, headers={"Location": "/login"}),
                f"HTTP {status} from /api/v3/movie",
            )
            for status in (301, 302, 307, 401, 403, 404)
        ),
        (
            httpx.Response(200, html="<title>Sign in</title>"),
            "answer was not JSON, such as a login page",
        ),
    ],
    ids=["301", "302", "307", "401", "403", "404", "login-page"],
)
async def test_upgrade_pool_fetch_rejected_writes_error_row(
    mock_update: AsyncMock,
    seeded_instances: None,
    caplog: pytest.LogCaptureFixture,
    answer: httpx.Response,
    reason: str,
) -> None:
    """A library fetch the *arr refuses marks the instance failing (#911).

    A wrong API key (401/403), a missing URL base (3xx, the client never
    follows redirects), a reverse proxy's login page (a 3xx, or a 200
    with HTML) or a wrong path (404) does not pass on its own, so it must
    not read as an empty upgrade list.
    """
    respx.get(f"{RADARR_URL}/api/v3/movie").mock(return_value=answer)

    report = CycleReport()
    count = await run_instance_search(_radarr_instance(), MASTER_KEY, report=report)

    assert count == 0
    assert report.upgrade_deferred is False
    rows = [r for r in await get_log_rows() if r["search_kind"] == "upgrade"]
    failure = f"upgrade pool fetch failed: {reason}"
    assert [(r["action"], r["message"]) for r in rows] == [("error", failure)]
    assert _warnings(caplog) == [f"[Test Instance] {failure}"]


@pytest.mark.asyncio()
@respx.mock
@patch(
    "houndarr.engine.search_loop.update_instance_offset",
    new_callable=AsyncMock,
)
@pytest.mark.parametrize(
    "failure",
    [httpx.ConnectError("refused"), httpx.ConnectTimeout("no answer")],
    ids=["connect-error", "connect-timeout"],
)
async def test_upgrade_pool_fetch_connect_failure_raises_transport_error(
    mock_update: AsyncMock,
    seeded_instances: None,
    failure: Exception,
) -> None:
    """A library fetch that cannot connect is an outage, not an empty list (#911).

    It surfaces as :class:`ClientTransportError` so the supervisor writes
    one ``Could not reach`` row and retries on the short cadence.
    """
    respx.get(f"{RADARR_URL}/api/v3/movie").mock(side_effect=failure)

    with pytest.raises(ClientTransportError) as info:
        await run_instance_search(_radarr_instance(), MASTER_KEY)

    assert info.value.__cause__ is failure
    assert await get_log_rows() == []


@pytest.mark.asyncio()
@respx.mock
@patch(
    "houndarr.engine.search_loop.update_instance_offset",
    new_callable=AsyncMock,
)
async def test_run_now_deferred_upgrade_list_says_so(
    mock_update: AsyncMock,
    seeded_instances: None,
) -> None:
    """A manual run whose upgrade list could not be read does not claim an empty backlog."""
    respx.get(f"{RADARR_URL}/api/v3/movie").mock(return_value=httpx.Response(503))

    await run_instance_search(_radarr_instance(), MASTER_KEY, cycle_trigger="run_now")

    rows = await get_log_rows()
    assert [(r["action"], r["message"]) for r in rows] == [
        ("info", "Run now finished: the upgrade pool could not be read; try again shortly"),
    ]


@pytest.mark.asyncio()
@respx.mock
@patch(
    "houndarr.engine.search_loop.update_instance_offset",
    new_callable=AsyncMock,
)
async def test_run_now_that_read_nothing_leaves_an_open_error_newest(
    mock_update: AsyncMock,
    seeded_instances: None,
) -> None:
    """A manual run that proves nothing must not write its closing row over an error."""
    from houndarr.repositories.search_log import insert_log_row

    inst = _radarr_instance()
    await insert_log_row(
        instance_id=inst.core.id,
        item_id=None,
        item_type=None,
        action="error",
        message="upgrade pool fetch failed: HTTP 401 from /api/v3/movie",
    )
    respx.get(f"{RADARR_URL}/api/v3/movie").mock(return_value=httpx.Response(503))

    await run_instance_search(inst, MASTER_KEY, cycle_trigger="run_now")

    assert [r["action"] for r in await get_log_rows()] == ["error"]


@pytest.mark.asyncio()
@respx.mock
@patch(
    "houndarr.engine.search_loop.update_instance_offset",
    new_callable=AsyncMock,
)
async def test_upgrade_pool_fetch_nontransient_error_writes_error_row(
    mock_update: AsyncMock,
    seeded_instances: None,
) -> None:
    """Non-transient exception on the library fetch (e.g. a programming
    bug) still writes an ``error`` row so it surfaces in the log feed.
    The transient-cause routing in ``_run_upgrade_pass`` checks the
    wrapped exception's ``__cause__``; only httpx / pydantic
    ValidationError causes go quiet."""
    _mock_radarr_empty_missing()
    respx.get(f"{RADARR_URL}/api/v3/movie").mock(
        side_effect=RuntimeError("bug"),
    )

    inst = _radarr_instance()
    count = await run_instance_search(inst, MASTER_KEY)

    assert count == 0
    rows = await get_log_rows()
    error_rows = [r for r in rows if r["action"] == "error" and r["search_kind"] == "upgrade"]
    assert len(error_rows) == 1


@pytest.mark.asyncio()
@respx.mock
@patch(
    "houndarr.engine.search_loop.update_instance_offset",
    new_callable=AsyncMock,
)
async def test_upgrade_pool_fetch_transient_error_no_error_row_lidarr(
    mock_update: AsyncMock,
    seeded_instances: None,
) -> None:
    """Direct regression test for the Reddit-reported scenario in #620:
    a transient ``GET /api/v1/album`` failure on Lidarr no longer
    writes a recurring ``error`` row to the in-app log feed.  The
    dispatcher lives in the shared ``_run_upgrade_pass``, so the
    Radarr test above proves correctness; this case defends against
    future adapter-specific drift on the originally reported path.
    """
    from .conftest import LIDARR_URL

    respx.get(f"{LIDARR_URL}/api/v1/wanted/missing").mock(
        return_value=httpx.Response(200, json=_EMPTY_PAGE),
    )
    respx.get(f"{LIDARR_URL}/api/v1/wanted/cutoff").mock(
        return_value=httpx.Response(200, json=_EMPTY_PAGE),
    )
    respx.get(f"{LIDARR_URL}/api/v1/album").mock(
        side_effect=httpx.ReadTimeout("timeout"),
    )

    report = CycleReport()
    count = await run_instance_search(_lidarr_instance(), MASTER_KEY, report=report)

    assert count == 0
    assert report.upgrade_deferred is True
    assert [r for r in await get_log_rows() if r["search_kind"] == "upgrade"] == []


# ---------------------------------------------------------------------------
# Offset rotation
# ---------------------------------------------------------------------------


@pytest.mark.asyncio()
@respx.mock
@patch(
    "houndarr.engine.search_loop.update_instance_offset",
    new_callable=AsyncMock,
)
async def test_upgrade_offset_rotation(
    mock_update: AsyncMock,
    seeded_instances: None,
) -> None:
    """offset=2, pool=[200,201,202,203,204]: starts searching from 202."""
    movies = [_library_movie(200 + i) for i in range(5)]
    _mock_radarr_empty_missing()
    _mock_radarr_library(movies)
    _mock_radarr_command()

    inst = _radarr_instance(
        upgrade_item_offset=2,
        upgrade_batch_size=1,
        upgrade_hourly_cap=5,
    )
    await run_instance_search(inst, MASTER_KEY)

    rows = await get_log_rows()
    searched = [r for r in rows if r["action"] == "searched" and r["search_kind"] == "upgrade"]
    assert len(searched) == 1
    assert searched[0]["item_id"] == 202


@pytest.mark.asyncio()
@respx.mock
@patch(
    "houndarr.engine.search_loop.update_instance_offset",
    new_callable=AsyncMock,
)
async def test_upgrade_offset_wraparound(
    mock_update: AsyncMock,
    seeded_instances: None,
) -> None:
    """offset=7, pool size 5: wraps to offset 2."""
    movies = [_library_movie(200 + i) for i in range(5)]
    _mock_radarr_empty_missing()
    _mock_radarr_library(movies)
    _mock_radarr_command()

    inst = _radarr_instance(
        upgrade_item_offset=7,
        upgrade_batch_size=1,
        upgrade_hourly_cap=5,
    )
    await run_instance_search(inst, MASTER_KEY)

    rows = await get_log_rows()
    searched = [r for r in rows if r["action"] == "searched" and r["search_kind"] == "upgrade"]
    assert len(searched) == 1
    # 7 % 5 = 2, so item 202
    assert searched[0]["item_id"] == 202


@pytest.mark.asyncio()
@respx.mock
async def test_upgrade_offset_persisted(
    seeded_instances: None,
) -> None:
    """The item offset after the searched item is stored."""
    movies = [_library_movie(200 + i) for i in range(5)]
    _mock_radarr_empty_missing()
    _mock_radarr_library(movies)
    _mock_radarr_command()

    inst = _radarr_instance(
        upgrade_item_offset=0,
        upgrade_batch_size=1,
        upgrade_hourly_cap=5,
    )
    await sync_instance_row(inst)
    await run_instance_search(inst, MASTER_KEY)

    assert (await stored_offsets(inst.core.id))["upgrade_item_offset"] == 1


@pytest.mark.asyncio()
@respx.mock
@patch(
    "houndarr.engine.search_loop.update_instance_offset",
    new_callable=AsyncMock,
)
async def test_upgrade_offset_zero_no_rotation(
    mock_update: AsyncMock,
    seeded_instances: None,
) -> None:
    """offset=0: first item (lowest ID) searched first."""
    movies = [_library_movie(203), _library_movie(201), _library_movie(202)]
    _mock_radarr_empty_missing()
    _mock_radarr_library(movies)
    _mock_radarr_command()

    inst = _radarr_instance(
        upgrade_item_offset=0,
        upgrade_batch_size=1,
        upgrade_hourly_cap=5,
    )
    await run_instance_search(inst, MASTER_KEY)

    rows = await get_log_rows()
    searched = [r for r in rows if r["action"] == "searched" and r["search_kind"] == "upgrade"]
    assert len(searched) == 1
    # Pool sorted by ID: [201, 202, 203]; offset=0 gives 201
    assert searched[0]["item_id"] == 201


# ---------------------------------------------------------------------------
# Series offset for Sonarr and Whisparr v2
# ---------------------------------------------------------------------------


@pytest.mark.asyncio()
@respx.mock
async def test_sonarr_series_offset_advanced_by_5(
    seeded_instances: None,
) -> None:
    """Sonarr: the default window of 5 moves the series offset by 5."""
    respx.get(f"{SONARR_URL}/api/v3/wanted/missing").mock(
        return_value=httpx.Response(200, json=_EMPTY_PAGE),
    )
    respx.get(f"{SONARR_URL}/api/v3/series").mock(
        return_value=httpx.Response(
            200,
            json=[
                {"id": 55, "monitored": True, "title": "Show"},
            ],
        ),
    )
    respx.get(f"{SONARR_URL}/api/v3/episode").mock(
        return_value=httpx.Response(
            200,
            json=[
                {
                    "id": 101,
                    "seriesId": 55,
                    "title": "Ep",
                    "seasonNumber": 1,
                    "episodeNumber": 1,
                    "monitored": True,
                    "hasFile": True,
                    "episodeFile": {"qualityCutoffNotMet": False},
                    "series": {"id": 55, "title": "Show"},
                },
            ],
        ),
    )
    respx.post(f"{SONARR_URL}/api/v3/command").mock(
        return_value=httpx.Response(201, json=_COMMAND_RESP),
    )

    inst = _sonarr_instance(
        upgrade_series_offset=0,
        upgrade_batch_size=1,
        upgrade_hourly_cap=5,
    )
    await sync_instance_row(inst)
    await run_instance_search(inst, MASTER_KEY)

    assert (await stored_offsets(inst.core.id))["upgrade_series_offset"] == 5


@pytest.mark.asyncio()
@respx.mock
async def test_whisparr_v2_series_offset_advanced_by_5(
    seeded_instances: None,
) -> None:
    """Whisparr v2: the default window of 5 moves the series offset by 5."""
    respx.get(f"{WHISPARR_V2_URL}/api/v3/wanted/missing").mock(
        return_value=httpx.Response(200, json=_EMPTY_PAGE),
    )
    respx.get(f"{WHISPARR_V2_URL}/api/v3/series").mock(
        return_value=httpx.Response(
            200,
            json=[
                {"id": 70, "monitored": True, "title": "Show"},
            ],
        ),
    )
    respx.get(f"{WHISPARR_V2_URL}/api/v3/episode").mock(
        return_value=httpx.Response(
            200,
            json=[
                {
                    "id": 501,
                    "seriesId": 70,
                    "title": "Scene",
                    "seasonNumber": 1,
                    "monitored": True,
                    "hasFile": True,
                    "episodeFile": {"qualityCutoffNotMet": False},
                    "series": {"id": 70, "title": "Show"},
                },
            ],
        ),
    )
    respx.post(f"{WHISPARR_V2_URL}/api/v3/command").mock(
        return_value=httpx.Response(201, json=_COMMAND_RESP),
    )

    inst = _whisparr_v2_instance(
        upgrade_series_offset=0,
        upgrade_batch_size=1,
        upgrade_hourly_cap=5,
    )
    await sync_instance_row(inst)
    await run_instance_search(inst, MASTER_KEY)

    assert (await stored_offsets(inst.core.id))["upgrade_series_offset"] == 5


def _mock_series_library(url: str, series_count: int) -> respx.Route:
    """Serve monitored series 1..N with one upgradeable episode each; return the episode route."""
    respx.get(f"{url}/api/v3/wanted/missing").mock(
        return_value=httpx.Response(200, json=_EMPTY_PAGE),
    )
    respx.get(f"{url}/api/v3/series").mock(
        return_value=httpx.Response(
            200,
            json=[
                {"id": n, "monitored": True, "title": f"Show {n}"}
                for n in range(1, series_count + 1)
            ],
        ),
    )

    def episodes(request: httpx.Request) -> httpx.Response:
        series_id = int(request.url.params["seriesId"])
        return httpx.Response(
            200,
            json=[
                {
                    "id": 1000 + series_id,
                    "seriesId": series_id,
                    "title": "Ep",
                    "seasonNumber": 1,
                    "episodeNumber": 1,
                    "monitored": True,
                    "hasFile": True,
                    "episodeFile": {"qualityCutoffNotMet": False},
                    "series": {"id": series_id, "title": f"Show {series_id}"},
                },
            ],
        )

    route = respx.get(f"{url}/api/v3/episode").mock(side_effect=episodes)
    respx.post(f"{url}/api/v3/command").mock(
        return_value=httpx.Response(201, json=_COMMAND_RESP),
    )
    return route


@pytest.mark.asyncio()
@respx.mock
@pytest.mark.parametrize("window", [1, 2, 8])
@pytest.mark.parametrize(
    ("build", "url"),
    [
        pytest.param(_sonarr_instance, SONARR_URL, id="sonarr"),
        pytest.param(_whisparr_v2_instance, WHISPARR_V2_URL, id="whisparr_v2"),
    ],
)
async def test_series_offset_moves_by_the_series_window(
    seeded_instances: None,
    build: Any,
    url: str,
    window: int,
) -> None:
    """The next cycle starts right after the series this one sampled."""
    _mock_series_library(url, series_count=20)

    inst = build(upgrade_series_offset=3, upgrade_series_window_size=window, upgrade_hourly_cap=5)
    await sync_instance_row(inst)
    await run_instance_search(inst, MASTER_KEY)

    assert (await stored_offsets(inst.core.id))["upgrade_series_offset"] == 3 + window


@pytest.mark.asyncio()
@respx.mock
async def test_a_small_series_window_reaches_every_series(
    seeded_instances: None,
) -> None:
    """Window 2 over 10 series samples each of them in 5 cycles."""
    episode_route = _mock_series_library(SONARR_URL, series_count=10)

    for _ in range(5):
        stored = await stored_offsets(1)
        inst = _sonarr_instance(
            upgrade_series_window_size=2,
            upgrade_series_offset=stored["upgrade_series_offset"],
            upgrade_item_offset=stored["upgrade_item_offset"],
            upgrade_hourly_cap=5,
        )
        await sync_instance_row(inst)
        await run_instance_search(inst, MASTER_KEY)

    sampled = {int(call.request.url.params["seriesId"]) for call in episode_route.calls}
    assert sampled == set(range(1, 11))


@pytest.mark.asyncio()
@respx.mock
async def test_a_series_slice_with_nothing_to_upgrade_still_moves_on(
    seeded_instances: None,
) -> None:
    """An empty slice advances the series offset, so one series cannot stall the rotation."""
    episode_route = _mock_series_library(SONARR_URL, series_count=3)
    episode_route.mock(return_value=httpx.Response(200, json=[]))

    inst = _sonarr_instance(upgrade_series_offset=1, upgrade_series_window_size=1)
    await sync_instance_row(inst)
    await run_instance_search(inst, MASTER_KEY)

    assert [call.request.url.params["seriesId"] for call in episode_route.calls] == ["2"]
    assert (await stored_offsets(inst.core.id))["upgrade_series_offset"] == 2


@pytest.mark.asyncio()
@respx.mock
async def test_radarr_series_offset_not_advanced(
    seeded_instances: None,
) -> None:
    """No series_offset update for Radarr."""
    movies = [_library_movie(200)]
    _mock_radarr_empty_missing()
    _mock_radarr_library(movies)
    _mock_radarr_command()

    inst = _radarr_instance(upgrade_batch_size=1, upgrade_hourly_cap=5, upgrade_series_offset=10)
    await sync_instance_row(inst)
    await run_instance_search(inst, MASTER_KEY)

    assert (await stored_offsets(inst.core.id))["upgrade_series_offset"] == 10


@pytest.mark.asyncio()
@respx.mock
async def test_lidarr_series_offset_not_advanced(
    seeded_instances: None,
) -> None:
    """No series_offset update for Lidarr."""
    from .conftest import LIDARR_URL

    respx.get(f"{LIDARR_URL}/api/v1/wanted/missing").mock(
        return_value=httpx.Response(200, json=_EMPTY_PAGE),
    )
    # Lidarr upgrade pool fetches cutoff exclusion then library
    respx.get(f"{LIDARR_URL}/api/v1/wanted/cutoff").mock(
        return_value=httpx.Response(200, json=_EMPTY_PAGE),
    )
    respx.get(f"{LIDARR_URL}/api/v1/album").mock(
        return_value=httpx.Response(
            200,
            json=[
                {
                    "id": 301,
                    "artistId": 50,
                    "title": "Album",
                    "monitored": True,
                    "statistics": {"trackFileCount": 1},
                    "releaseDate": "2023-03-15T00:00:00Z",
                    "artist": {"id": 50, "artistName": "Artist"},
                },
            ],
        ),
    )
    respx.post(f"{LIDARR_URL}/api/v1/command").mock(
        return_value=httpx.Response(201, json=_COMMAND_RESP),
    )

    inst = _lidarr_instance(upgrade_batch_size=1, upgrade_hourly_cap=5, upgrade_series_offset=10)
    await sync_instance_row(inst)
    await run_instance_search(inst, MASTER_KEY)

    assert (await stored_offsets(inst.core.id))["upgrade_series_offset"] == 10


@pytest.mark.asyncio()
@respx.mock
async def test_readarr_series_offset_not_advanced(
    seeded_instances: None,
) -> None:
    """No series_offset update for Readarr."""
    from .conftest import READARR_URL

    respx.get(f"{READARR_URL}/api/v1/wanted/missing").mock(
        return_value=httpx.Response(200, json=_EMPTY_PAGE),
    )
    respx.get(f"{READARR_URL}/api/v1/wanted/cutoff").mock(
        return_value=httpx.Response(200, json=_EMPTY_PAGE),
    )
    respx.get(f"{READARR_URL}/api/v1/book").mock(
        return_value=httpx.Response(
            200,
            json=[
                {
                    "id": 401,
                    "authorId": 60,
                    "title": "Book",
                    "monitored": True,
                    "statistics": {"bookFileCount": 1},
                    "releaseDate": "2023-06-01T00:00:00Z",
                },
            ],
        ),
    )
    respx.get(f"{READARR_URL}/api/v1/author").respond(json=[{"id": 60, "authorName": "Author"}])
    respx.post(f"{READARR_URL}/api/v1/command").mock(
        return_value=httpx.Response(201, json=_COMMAND_RESP),
    )

    inst = _readarr_instance(upgrade_batch_size=1, upgrade_hourly_cap=5, upgrade_series_offset=10)
    await sync_instance_row(inst)
    await run_instance_search(inst, MASTER_KEY)

    assert (await stored_offsets(inst.core.id))["upgrade_series_offset"] == 10


# ---------------------------------------------------------------------------
# Hourly cap blocks
# ---------------------------------------------------------------------------


@pytest.mark.asyncio()
@respx.mock
@patch(
    "houndarr.engine.search_loop.update_instance_offset",
    new_callable=AsyncMock,
)
async def test_upgrade_hourly_cap_blocks(
    mock_update: AsyncMock,
    seeded_instances: None,
) -> None:
    """3 items, cap=2: 2 searched, 1 skipped."""
    movies = [_library_movie(200 + i) for i in range(3)]
    _mock_radarr_empty_missing()
    _mock_radarr_library(movies)
    _mock_radarr_command()

    inst = _radarr_instance(
        upgrade_batch_size=5,
        upgrade_hourly_cap=2,
    )
    await run_instance_search(inst, MASTER_KEY)

    rows = await get_log_rows()
    upgrade_searched = [
        r for r in rows if r["action"] == "searched" and r["search_kind"] == "upgrade"
    ]
    upgrade_skipped = [
        r for r in rows if r["action"] == "skipped" and r["search_kind"] == "upgrade"
    ]
    assert len(upgrade_searched) == 2
    assert len(upgrade_skipped) >= 1


# ---------------------------------------------------------------------------
# Cooldown blocks
# ---------------------------------------------------------------------------


@pytest.mark.asyncio()
@respx.mock
@patch(
    "houndarr.engine.search_loop.update_instance_offset",
    new_callable=AsyncMock,
)
async def test_upgrade_cooldown_blocks_item(
    mock_update: AsyncMock,
    seeded_instances: None,
) -> None:
    """Item on cooldown is skipped in upgrade pass."""
    await record_search(2, 200, "movie")

    movies = [_library_movie(200)]
    _mock_radarr_empty_missing()
    _mock_radarr_library(movies)
    _mock_radarr_command()

    inst = _radarr_instance(
        upgrade_batch_size=1,
        upgrade_hourly_cap=5,
        upgrade_cooldown_days=90,
    )
    await run_instance_search(inst, MASTER_KEY)

    rows = await get_log_rows()
    upgrade_searched = [
        r for r in rows if r["action"] == "searched" and r["search_kind"] == "upgrade"
    ]
    assert len(upgrade_searched) == 0


# ---------------------------------------------------------------------------
# Dispatch error continues
# ---------------------------------------------------------------------------


@pytest.mark.asyncio()
@respx.mock
@patch(
    "houndarr.engine.search_loop.update_instance_offset",
    new_callable=AsyncMock,
)
async def test_upgrade_dispatch_error_continues(
    mock_update: AsyncMock,
    seeded_instances: None,
) -> None:
    """Error on item 1, item 2 still searched."""
    movies = [_library_movie(200), _library_movie(201)]
    _mock_radarr_empty_missing()
    _mock_radarr_library(movies)
    respx.post(f"{RADARR_URL}/api/v3/command").mock(
        side_effect=[
            httpx.Response(500, text="error"),
            httpx.Response(201, json=_COMMAND_RESP),
        ],
    )

    inst = _radarr_instance(
        upgrade_batch_size=5,
        upgrade_hourly_cap=5,
    )
    await run_instance_search(inst, MASTER_KEY)

    rows = await get_log_rows()
    searched = [r for r in rows if r["action"] == "searched" and r["search_kind"] == "upgrade"]
    errors = [r for r in rows if r["action"] == "error" and r["search_kind"] == "upgrade"]
    assert len(searched) == 1
    assert len(errors) == 1


# ---------------------------------------------------------------------------
# Pool sort order
# ---------------------------------------------------------------------------


@pytest.mark.asyncio()
@respx.mock
@patch(
    "houndarr.engine.search_loop.update_instance_offset",
    new_callable=AsyncMock,
)
async def test_upgrade_pool_sorted_by_item_id(
    mock_update: AsyncMock,
    seeded_instances: None,
) -> None:
    """Items arrive unsorted; searched in sorted (by ID) order."""
    movies = [
        _library_movie(205),
        _library_movie(201),
        _library_movie(203),
    ]
    _mock_radarr_empty_missing()
    _mock_radarr_library(movies)
    _mock_radarr_command()

    inst = _radarr_instance(
        upgrade_item_offset=0,
        upgrade_batch_size=3,
        upgrade_hourly_cap=5,
    )
    await run_instance_search(inst, MASTER_KEY)

    rows = await get_log_rows()
    searched = [r for r in rows if r["action"] == "searched" and r["search_kind"] == "upgrade"]
    searched_ids = [r["item_id"] for r in searched]
    assert searched_ids == [201, 203, 205]


# ---------------------------------------------------------------------------
# Offset advances on cooldown skip
# ---------------------------------------------------------------------------


@pytest.mark.asyncio()
@respx.mock
async def test_upgrade_offset_advances_on_cooldown_skip(
    seeded_instances: None,
) -> None:
    """Offset moves even for skipped (cooldown) items."""
    await record_search(2, 200, "movie")

    # Use 3 movies so (offset + scanned) % 3 != 0 after processing
    movies = [_library_movie(200), _library_movie(201), _library_movie(202)]
    _mock_radarr_empty_missing()
    _mock_radarr_library(movies)
    _mock_radarr_command()

    inst = _radarr_instance(
        upgrade_item_offset=0,
        upgrade_batch_size=1,
        upgrade_hourly_cap=5,
        upgrade_cooldown_days=90,
    )
    await sync_instance_row(inst)
    await run_instance_search(inst, MASTER_KEY)

    # Skip item 200 (cooldown) + search item 201 = scanned 2 items, (0+2)%3 = 2
    assert (await stored_offsets(inst.core.id))["upgrade_item_offset"] == 2


# ---------------------------------------------------------------------------
# Offset persist failure
# ---------------------------------------------------------------------------


@pytest.mark.asyncio()
@respx.mock
@patch(
    "houndarr.engine.search_loop.update_instance_offset",
    new_callable=AsyncMock,
    side_effect=RuntimeError("db error"),
)
async def test_upgrade_offset_persist_failure_no_crash(
    mock_update: AsyncMock,
    seeded_instances: None,
) -> None:
    """update_instance raises: warning logged, no crash."""
    movies = [_library_movie(200)]
    _mock_radarr_empty_missing()
    _mock_radarr_library(movies)
    _mock_radarr_command()

    inst = _radarr_instance(upgrade_batch_size=1, upgrade_hourly_cap=5)
    # Should not raise
    await run_instance_search(inst, MASTER_KEY)

    rows = await get_log_rows()
    upgrade_searched = [
        r for r in rows if r["action"] == "searched" and r["search_kind"] == "upgrade"
    ]
    assert len(upgrade_searched) == 1


# ---------------------------------------------------------------------------
# Scan budget limit
# ---------------------------------------------------------------------------


@pytest.mark.asyncio()
@respx.mock
@patch(
    "houndarr.engine.search_loop.update_instance_offset",
    new_callable=AsyncMock,
)
async def test_upgrade_scan_budget_limits(
    mock_update: AsyncMock,
    seeded_instances: None,
) -> None:
    """scan_budget reached before batch: stops iteration."""
    # batch_size=1 => scan_budget = clamp(1*8, 8, 40) = 8
    # Put 7 items on cooldown so they consume scan budget
    for i in range(7):
        await record_search(2, 200 + i, "movie")

    movies = [_library_movie(200 + i) for i in range(10)]
    _mock_radarr_empty_missing()
    _mock_radarr_library(movies)
    _mock_radarr_command()

    inst = _radarr_instance(
        upgrade_batch_size=1,
        upgrade_hourly_cap=5,
        upgrade_cooldown_days=90,
    )
    await run_instance_search(inst, MASTER_KEY)

    rows = await get_log_rows()
    upgrade_searched = [
        r for r in rows if r["action"] == "searched" and r["search_kind"] == "upgrade"
    ]
    # scan_budget=8: 7 on cooldown consume 7, then item 207 consumes 8th
    assert len(upgrade_searched) == 1


# ---------------------------------------------------------------------------
# Random search order for upgrade pass (#394)
# ---------------------------------------------------------------------------


@pytest.mark.asyncio()
@respx.mock
@patch(
    "houndarr.engine.search_loop.update_instance_offset",
    new_callable=AsyncMock,
)
async def test_upgrade_random_shuffles_pool(
    mock_update: AsyncMock,
    seeded_instances: None,
) -> None:
    """Random mode bypasses id-sort + rotation; the pool is shuffled."""
    import json
    import random as _random

    from houndarr.services.instances import SearchOrder

    movies = [_library_movie(200 + i) for i in range(8)]
    _mock_radarr_empty_missing()
    _mock_radarr_library(movies)
    search_route = respx.post(f"{RADARR_URL}/api/v3/command").mock(
        return_value=httpx.Response(201, json=_COMMAND_RESP),
    )

    _random.seed(7)
    inst = _radarr_instance(
        upgrade_batch_size=5,
        upgrade_hourly_cap=5,
        search_order=SearchOrder.random,
    )
    with patch("houndarr.engine.search_loop._INTER_SEARCH_DELAY_SECONDS", 0):
        await run_instance_search(inst, MASTER_KEY)

    searched_ids = [json.loads(call.request.content)["movieIds"][0] for call in search_route.calls]
    chronological_first_five = [200, 201, 202, 203, 204]
    assert len(searched_ids) == 5
    assert set(searched_ids).issubset({200 + i for i in range(8)})
    assert searched_ids != chronological_first_five, (
        "random order should differ from sorted-by-id chronological order"
    )
