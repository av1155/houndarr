"""Whisparr v3 scenes without a release date, which the app cannot search (issue #1037)."""

from __future__ import annotations

import json
from typing import Any

import httpx
import pytest
import respx

from houndarr.database import get_db
from houndarr.engine.search_loop import run_instance_search
from houndarr.services.instances import Instance, InstanceType, SearchOrder

from .conftest import (
    MASTER_KEY,
    WHISPARR_V3_URL,
    get_log_rows,
    make_instance,
    stored_offsets,
    sync_instance_row,
)

_REASON = "no release date"
_KINDS = ["missing", "cutoff", "upgrade"]


def _item(kind: str, item_id: int, **overrides: Any) -> dict[str, Any]:
    """Build a ``/movie`` row that belongs to the *kind* pass."""
    return {
        "id": item_id,
        "title": f"Scene {item_id}",
        "year": 2023,
        "status": "released",
        "isAvailable": True,
        "itemType": "scene",
        "monitored": True,
        "hasFile": kind != "missing",
        "movieFile": None if kind == "missing" else {"qualityCutoffNotMet": kind == "cutoff"},
        "releaseDate": "2023-02-01T00:00:00Z",
        **overrides,
    }


async def _instance(kind: str, *, batch_size: int = 10, upgrade_item_offset: int = 0) -> Instance:
    instance = make_instance(
        instance_id=6,
        itype=InstanceType.whisparr_v3,
        url=WHISPARR_V3_URL,
        missing_enabled=kind == "missing",
        batch_size=batch_size,
        cutoff_enabled=kind == "cutoff",
        cutoff_batch_size=batch_size,
        cutoff_hourly_cap=20,
        upgrade_enabled=kind == "upgrade",
        upgrade_batch_size=batch_size,
        upgrade_hourly_cap=20,
        upgrade_item_offset=upgrade_item_offset,
        search_order=SearchOrder.chronological,
    )
    await sync_instance_row(instance)
    return instance


def _serve(library: list[dict[str, Any]]) -> respx.Route:
    respx.get(f"{WHISPARR_V3_URL}/api/v3/movie").mock(
        return_value=httpx.Response(200, json=library)
    )
    return respx.post(f"{WHISPARR_V3_URL}/api/v3/command").mock(
        return_value=httpx.Response(201, json={"id": 1, "name": "MoviesSearch"})
    )


def _searched(command_route: respx.Route) -> list[int]:
    return [json.loads(call.request.content)["movieIds"][0] for call in command_route.calls]


async def _cooldown_ids() -> list[int]:
    async with get_db() as conn, conn.execute("SELECT item_id FROM cooldowns") as cur:
        return sorted(row[0] for row in await cur.fetchall())


@pytest.mark.asyncio()
@respx.mock
@pytest.mark.parametrize("kind", _KINDS)
async def test_undated_scene_is_skipped_and_the_rest_searched(
    seeded_instances: None, kind: str
) -> None:
    """No command and no cooldown for the scene; an undated movie is searched by its title."""
    command_route = _serve(
        [
            _item(kind, 701, releaseDate=None),
            _item(kind, 702, releaseDate=None, itemType="movie"),
            _item(kind, 703),
        ]
    )

    assert await run_instance_search(await _instance(kind), MASTER_KEY) == 2

    assert _searched(command_route) == [702, 703]
    assert await _cooldown_ids() == [702, 703]
    rows = await get_log_rows()
    assert [(r["item_id"], r["search_kind"], r["action"], r["reason"]) for r in rows] == [
        (701, kind, "skipped", _REASON),
        (702, kind, "searched", None),
        (703, kind, "searched", None),
    ]


@pytest.mark.asyncio()
@respx.mock
@pytest.mark.parametrize("kind", _KINDS)
async def test_undated_scene_logs_once_a_day_except_on_run_now(
    seeded_instances: None, kind: str
) -> None:
    """The date can stay unknown for good, so a row per cycle would fill the log."""
    _serve([_item(kind, 701, releaseDate=None), _item(kind, 702, releaseDate=None)])
    instance = await _instance(kind)

    for trigger in ("scheduled", "scheduled", "run_now"):
        await run_instance_search(instance, MASTER_KEY, cycle_trigger=trigger)

    rows = await get_log_rows()
    assert [(r["item_id"], r["reason"], r["cycle_trigger"]) for r in rows] == [
        (701, _REASON, "scheduled"),
        (702, _REASON, "scheduled"),
        (701, _REASON, "run_now"),
        (702, _REASON, "run_now"),
    ]


@pytest.mark.asyncio()
@respx.mock
async def test_undated_scene_logs_again_when_it_moves_to_another_pass(
    seeded_instances: None,
) -> None:
    for kind in _KINDS:
        _serve([_item(kind, 701, releaseDate=None)])
        await run_instance_search(await _instance(kind), MASTER_KEY)

    rows = await get_log_rows()
    assert [(r["search_kind"], r["reason"]) for r in rows] == [(kind, _REASON) for kind in _KINDS]


@pytest.mark.asyncio()
@respx.mock
async def test_upgrade_rotation_moves_past_undated_scenes(seeded_instances: None) -> None:
    """Undated scenes count as scanned, so a run of them can't hold the rotation still.

    Batch 1 gives a scan budget of 8, which the first cycle spends on undated scenes alone.
    """
    library = [_item("upgrade", 701 + i, releaseDate=None) for i in range(10)]
    command_route = _serve([*library, _item("upgrade", 711), _item("upgrade", 712)])

    assert await run_instance_search(await _instance("upgrade", batch_size=1), MASTER_KEY) == 0
    assert (await stored_offsets(6))["upgrade_item_offset"] == 8

    second = await _instance("upgrade", batch_size=1, upgrade_item_offset=8)
    assert await run_instance_search(second, MASTER_KEY) == 1
    assert _searched(command_route) == [711]
    assert (await stored_offsets(6))["upgrade_item_offset"] == 11
