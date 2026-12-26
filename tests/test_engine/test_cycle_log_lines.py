"""The container log says when each pass and the cycle itself start and end (#993).

``cycle complete`` is the last line of a cycle that finished, and its count
is the total across the passes.  Every test compares the whole ordered list
of these lines, so a line logged twice, early or by a skipped pass fails.
"""

from __future__ import annotations

import dataclasses
import logging
from collections import Counter
from typing import Any
from unittest.mock import AsyncMock

import httpx
import pytest
import respx

from houndarr.engine import search_loop
from houndarr.engine.search_loop import run_instance_search
from houndarr.errors import ClientHTTPError, EngineError
from houndarr.services.instances import InstanceType, TagFilterPolicy

from .conftest import (
    _COMMAND_RESP,
    _MOVIE_RECORD,
    MASTER_KEY,
    RADARR_URL,
    get_log_rows,
    make_instance,
)

_START = "[Test Instance] starting search cycle"
_MISSING_START = "[Test Instance] starting missing pass (batch_size=10)"
_CUTOFF_START = "[Test Instance] starting cutoff-unmet pass (cutoff_batch_size=5)"
_UPGRADE_START = "[Test Instance] starting upgrade pass (upgrade_batch_size=3)"


def _done(what: str, searched: int) -> str:
    return f"[Test Instance] {what} complete: {searched} searched"


def _radarr(**overrides: Any) -> Any:
    """Return a Radarr instance with all three passes on unless *overrides* say otherwise."""
    settings = {
        "cutoff_enabled": True,
        "cutoff_hourly_cap": 0,
        "upgrade_enabled": True,
        "upgrade_batch_size": 3,
        "upgrade_hourly_cap": 5,
    }
    return make_instance(instance_id=2, itype=InstanceType.radarr, **(settings | overrides))


def _serve_wanted(kind: str, movie_ids: list[int]) -> None:
    """Serve *movie_ids* as page 1 of the *kind* list and nothing after it."""

    def answer(request: httpx.Request) -> httpx.Response:
        page = int(request.url.params["page"])
        records = [_MOVIE_RECORD | {"id": i} for i in movie_ids] if page == 1 else []
        return httpx.Response(
            200,
            json={
                "page": page,
                "pageSize": int(request.url.params["pageSize"]),
                "totalRecords": len(movie_ids),
                "records": records,
            },
        )

    respx.get(f"{RADARR_URL}/api/v3/wanted/{kind}").mock(side_effect=answer)


def _serve_library(movie_ids: list[int]) -> None:
    movies = [
        _MOVIE_RECORD
        | {
            "id": i,
            "monitored": True,
            "hasFile": True,
            "movieFile": {"qualityCutoffNotMet": False},
        }
        for i in movie_ids
    ]
    respx.get(f"{RADARR_URL}/api/v3/movie").mock(return_value=httpx.Response(200, json=movies))


def _serve_searches() -> None:
    respx.post(f"{RADARR_URL}/api/v3/command").mock(
        return_value=httpx.Response(201, json=_COMMAND_RESP)
    )


@pytest.fixture(autouse=True)
def _capture_info(caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.INFO, logger="houndarr.engine.search_loop")


def _milestones(caplog: pytest.LogCaptureFixture) -> list[str]:
    """Return the lines that open or close a pass or the cycle, in log order."""
    messages = [r.getMessage() for r in caplog.records if r.levelno == logging.INFO]
    return [m for m in messages if "] starting " in m or " complete: " in m]


@pytest.mark.asyncio()
@respx.mock
async def test_cycle_complete_comes_last_with_the_total_of_the_three_passes(
    seeded_instances: None, caplog: pytest.LogCaptureFixture
) -> None:
    _serve_wanted("missing", [201])
    _serve_wanted("cutoff", [301, 302])
    _serve_library([401, 402, 403])
    _serve_searches()

    searched = await run_instance_search(_radarr(), MASTER_KEY)

    assert _milestones(caplog) == [
        _START,
        _MISSING_START,
        _done("missing pass", 1),
        _CUTOFF_START,
        _done("cutoff pass", 2),
        _UPGRADE_START,
        _done("upgrade pass", 3),
        _done("cycle", 6),
    ]
    assert searched == 6
    rows = await get_log_rows()
    assert Counter((r["search_kind"], r["action"]) for r in rows) == {
        ("missing", "searched"): 1,
        ("cutoff", "searched"): 2,
        ("upgrade", "searched"): 3,
    }


@pytest.mark.asyncio()
@respx.mock
@pytest.mark.parametrize(
    "missing", [{"missing_enabled": False}, {"batch_size": 0}], ids=["off", "batch-size-0"]
)
async def test_an_upgrade_only_cycle_logs_no_missing_pass(
    seeded_instances: None, caplog: pytest.LogCaptureFixture, missing: dict[str, Any]
) -> None:
    _serve_library([401, 402])
    _serve_searches()

    await run_instance_search(_radarr(cutoff_enabled=False, **missing), MASTER_KEY)

    assert _milestones(caplog) == [
        _START,
        _UPGRADE_START,
        _done("upgrade pass", 2),
        _done("cycle", 2),
    ]


@pytest.mark.asyncio()
@pytest.mark.parametrize("trigger", ["scheduled", "run_now"])
async def test_a_cycle_with_every_pass_off_still_completes(
    seeded_instances: None, caplog: pytest.LogCaptureFixture, trigger: str
) -> None:
    instance = _radarr(missing_enabled=False, cutoff_enabled=False, upgrade_enabled=False)

    await run_instance_search(instance, MASTER_KEY, cycle_trigger=trigger)

    assert _milestones(caplog) == [_START, _done("cycle", 0)]


@pytest.mark.asyncio()
@respx.mock
async def test_a_refused_upgrade_list_ends_its_pass_and_the_cycle(
    seeded_instances: None, caplog: pytest.LogCaptureFixture
) -> None:
    """The upgrade pass writes its own error row and returns, so the cycle finishes."""
    _serve_wanted("missing", [201])
    _serve_wanted("cutoff", [])
    respx.get(f"{RADARR_URL}/api/v3/movie").mock(return_value=httpx.Response(401))
    _serve_searches()

    await run_instance_search(_radarr(), MASTER_KEY)

    assert _milestones(caplog) == [
        _START,
        _MISSING_START,
        _done("missing pass", 1),
        _CUTOFF_START,
        _done("cutoff pass", 0),
        _UPGRADE_START,
        _done("upgrade pass", 0),
        _done("cycle", 1),
    ]
    rows = await get_log_rows()
    assert [(r["search_kind"], r["action"]) for r in rows] == [
        ("missing", "searched"),
        ("upgrade", "error"),
    ]


@pytest.mark.asyncio()
async def test_a_cycle_outside_its_time_window_does_not_complete(
    seeded_instances: None, caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(search_loop, "is_within_window", lambda _now, _ranges: False)

    await run_instance_search(_radarr(allowed_time_window="09:00-12:00"), MASTER_KEY)

    assert _milestones(caplog) == [_START]


@pytest.mark.asyncio()
@respx.mock
async def test_a_cycle_held_back_by_the_queue_does_not_complete(
    seeded_instances: None, caplog: pytest.LogCaptureFixture
) -> None:
    respx.get(f"{RADARR_URL}/api/v3/queue/status").mock(
        return_value=httpx.Response(200, json={"totalCount": 5})
    )

    await run_instance_search(_radarr(queue_limit=5), MASTER_KEY)

    assert _milestones(caplog) == [_START]


@pytest.mark.asyncio()
@respx.mock
async def test_a_refused_missing_list_leaves_its_pass_open(
    seeded_instances: None, caplog: pytest.LogCaptureFixture
) -> None:
    respx.get(f"{RADARR_URL}/api/v3/wanted/missing").mock(return_value=httpx.Response(401))

    with pytest.raises(EngineError, match="missing list fetch failed"):
        await run_instance_search(_radarr(), MASTER_KEY)

    assert _milestones(caplog) == [_START, _MISSING_START]


@pytest.mark.asyncio()
@respx.mock
async def test_a_refused_cutoff_list_leaves_the_cycle_open(
    seeded_instances: None, caplog: pytest.LogCaptureFixture
) -> None:
    _serve_wanted("missing", [201])
    respx.get(f"{RADARR_URL}/api/v3/wanted/cutoff").mock(return_value=httpx.Response(401))
    _serve_searches()

    with pytest.raises(EngineError, match="cutoff list fetch failed"):
        await run_instance_search(_radarr(), MASTER_KEY)

    assert _milestones(caplog) == [
        _START,
        _MISSING_START,
        _done("missing pass", 1),
        _CUTOFF_START,
    ]


@pytest.mark.asyncio()
@respx.mock
async def test_a_failed_tag_lookup_leaves_the_cycle_open(
    seeded_instances: None, caplog: pytest.LogCaptureFixture
) -> None:
    """The passes without tag labels run to their end before the cycle fails."""
    respx.get(f"{RADARR_URL}/api/v3/tag").mock(return_value=httpx.Response(500))
    _serve_wanted("cutoff", [301])
    _serve_library([401])
    _serve_searches()
    instance = dataclasses.replace(_radarr(), tag_filter=TagFilterPolicy(missing_exclude=("keep",)))

    with pytest.raises(ClientHTTPError):
        await run_instance_search(instance, MASTER_KEY)

    assert _milestones(caplog) == [
        _START,
        _CUTOFF_START,
        _done("cutoff pass", 1),
        _UPGRADE_START,
        _done("upgrade pass", 1),
    ]


@pytest.mark.asyncio()
@respx.mock
async def test_a_run_now_that_fails_after_its_passes_leaves_the_cycle_open(
    seeded_instances: None, caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    _serve_wanted("missing", [])
    monkeypatch.setattr(
        "houndarr.repositories.search_log.has_rows_for_cycle",
        AsyncMock(side_effect=RuntimeError("database is locked")),
    )
    instance = _radarr(cutoff_enabled=False, upgrade_enabled=False)

    with pytest.raises(EngineError, match="database is locked"):
        await run_instance_search(instance, MASTER_KEY, cycle_trigger="run_now")

    assert _milestones(caplog) == [_START, _MISSING_START, _done("missing pass", 0)]
