"""Tests for page-offset rotation in missing and cutoff passes."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx
import pytest
import respx

from houndarr.engine import search_loop
from houndarr.engine.adapters import get_adapter
from houndarr.engine.search_loop import run_instance_search
from houndarr.errors import EngineError
from houndarr.services.cooldown import record_search
from houndarr.services.instances import (
    Instance,
    InstanceType,
    SearchOrder,
    SonarrSearchMode,
    get_instance,
)
from tests.mock_arr.server import SeedConfig, build_state, create_app

from .conftest import (
    _COMMAND_RESP,
    _EPISODE_RECORD,
    _FUTURE_AIR_DATE,
    _MOVIE_RECORD,
    MASTER_KEY,
    SONARR_URL,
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


def _sonarr_page(records: list[dict[str, Any]], page: int = 1) -> dict[str, Any]:
    return {
        "page": page,
        "pageSize": len(records),
        "totalRecords": len(records),
        "records": records,
    }


def _make_episode(episode_id: int, series_id: int = 55) -> dict[str, Any]:
    return {**_EPISODE_RECORD, "id": episode_id, "seriesId": series_id}


def _make_movie(movie_id: int) -> dict[str, Any]:
    return {**_MOVIE_RECORD, "id": movie_id}


def _sonarr_instance(**overrides: Any) -> Any:
    defaults: dict[str, Any] = {
        "instance_id": 1,
        "itype": InstanceType.sonarr,
        "batch_size": 2,
        "hourly_cap": 0,
        "cooldown_days": 7,
    }
    defaults.update(overrides)
    return make_instance(**defaults)


def _radarr_instance(**overrides: Any) -> Any:
    defaults: dict[str, Any] = {
        "instance_id": 2,
        "itype": InstanceType.radarr,
        "batch_size": 2,
        "hourly_cap": 0,
        "cooldown_days": 7,
    }
    defaults.update(overrides)
    return make_instance(**defaults)


# ---------------------------------------------------------------------------
# Page-offset rotation: missing pass
# ---------------------------------------------------------------------------


@pytest.mark.asyncio()
@respx.mock
async def test_missing_pass_starts_from_stored_page_offset(
    seeded_instances: None,
) -> None:
    """When missing_page_offset=2, the first fetch should request page 2."""
    page2 = _sonarr_page([_make_episode(201), _make_episode(202)])

    route = respx.get(f"{SONARR_URL}/api/v3/wanted/missing")
    route.mock(
        side_effect=[
            httpx.Response(200, json=page2),
            httpx.Response(200, json=_EMPTY_PAGE),
        ],
    )
    respx.post(f"{SONARR_URL}/api/v3/command").mock(
        return_value=httpx.Response(201, json=_COMMAND_RESP),
    )

    inst = _sonarr_instance(missing_page_offset=2)
    count = await run_instance_search(inst, MASTER_KEY)

    assert count == 2
    # Verify the first request used page=2
    first_request = route.calls[0].request
    assert "page=2" in str(first_request.url)


@pytest.mark.asyncio()
@respx.mock
async def test_missing_pass_wraps_on_empty_page(
    seeded_instances: None,
) -> None:
    """When start_page is past available data, wraps to page 1."""
    page1 = _sonarr_page([_make_episode(101)])

    route = respx.get(f"{SONARR_URL}/api/v3/wanted/missing")
    route.mock(
        side_effect=[
            # Page 5 (start_page) returns empty
            httpx.Response(200, json=_EMPTY_PAGE),
            # Wraps to page 1
            httpx.Response(200, json=page1),
            httpx.Response(200, json=_EMPTY_PAGE),
        ],
    )
    respx.post(f"{SONARR_URL}/api/v3/command").mock(
        return_value=httpx.Response(201, json=_COMMAND_RESP),
    )

    inst = _sonarr_instance(missing_page_offset=5, batch_size=2)
    count = await run_instance_search(inst, MASTER_KEY)

    assert count == 1
    # First fetch was page 5, second was page 1 (wrap)
    assert "page=5" in str(route.calls[0].request.url)
    assert "page=1" in str(route.calls[1].request.url)


@pytest.mark.asyncio()
@respx.mock
async def test_missing_pass_no_double_wrap(
    seeded_instances: None,
) -> None:
    """When both the start page and page 1 are empty, the pass stops."""
    route = respx.get(f"{SONARR_URL}/api/v3/wanted/missing")
    route.mock(
        side_effect=[
            # Page 3 empty
            httpx.Response(200, json=_EMPTY_PAGE),
            # Page 1 (wrap) also empty
            httpx.Response(200, json=_EMPTY_PAGE),
        ],
    )

    inst = _sonarr_instance(missing_page_offset=3, batch_size=2)
    count = await run_instance_search(inst, MASTER_KEY)

    assert count == 0
    # Only two fetches: page 3, then page 1 (wrap), then stop
    assert len(route.calls) == 2


@pytest.mark.asyncio()
@respx.mock
async def test_missing_page_offset_persisted_after_cycle(
    seeded_instances: None,
) -> None:
    """After the missing pass, the next page offset is saved to the DB."""
    page1 = _sonarr_page([_make_episode(101)])

    respx.get(f"{SONARR_URL}/api/v3/wanted/missing").mock(
        side_effect=[
            httpx.Response(200, json=page1),
            httpx.Response(200, json=_EMPTY_PAGE),
        ],
    )
    respx.post(f"{SONARR_URL}/api/v3/command").mock(
        return_value=httpx.Response(201, json=_COMMAND_RESP),
    )

    inst = _sonarr_instance(missing_page_offset=1, batch_size=2)
    await sync_instance_row(inst)
    await run_instance_search(inst, MASTER_KEY)

    # Verify the offset was persisted (should be page 2 after consuming page 1)
    updated = await get_instance(1, master_key=MASTER_KEY)
    assert updated is not None
    assert updated.schedule.missing_page_offset == 2


@pytest.mark.asyncio()
@respx.mock
async def test_missing_offset_advances_across_cycles(
    seeded_instances: None,
) -> None:
    """Consecutive cycles advance the page offset progressively."""
    # Each cycle: items on cooldown force the offset to advance.
    # Cycle 1: start at page 1, items on cooldown, advance
    await record_search(1, 101, "episode")
    await record_search(1, 102, "episode")

    page1 = _sonarr_page([_make_episode(101), _make_episode(102)])
    page2 = _sonarr_page([_make_episode(201)])

    respx.get(f"{SONARR_URL}/api/v3/wanted/missing").mock(
        side_effect=[
            httpx.Response(200, json=page1),
            httpx.Response(200, json=page2),
            httpx.Response(200, json=_EMPTY_PAGE),
        ],
    )
    respx.post(f"{SONARR_URL}/api/v3/command").mock(
        return_value=httpx.Response(201, json=_COMMAND_RESP),
    )

    inst = _sonarr_instance(missing_page_offset=1, batch_size=1)
    await sync_instance_row(inst)
    count = await run_instance_search(inst, MASTER_KEY)

    assert count == 1
    updated = await get_instance(1, master_key=MASTER_KEY)
    assert updated is not None
    # The pass consumed pages 1 and 2, so next start is page 3
    assert updated.schedule.missing_page_offset == 3


# ---------------------------------------------------------------------------
# Page-offset rotation: cutoff pass
# ---------------------------------------------------------------------------


@pytest.mark.asyncio()
@respx.mock
async def test_cutoff_pass_starts_from_stored_page_offset(
    seeded_instances: None,
) -> None:
    """When cutoff_page_offset=2, the cutoff fetch starts at page 2."""
    cutoff_page2 = _sonarr_page([_make_episode(301)])

    # Missing pass: empty (skip quickly)
    respx.get(f"{SONARR_URL}/api/v3/wanted/missing").mock(
        return_value=httpx.Response(200, json=_EMPTY_PAGE),
    )
    cutoff_route = respx.get(f"{SONARR_URL}/api/v3/wanted/cutoff")
    cutoff_route.mock(
        side_effect=[
            httpx.Response(200, json=cutoff_page2),
            # Page 3 empty, wrap to page 1, page 1 empty -> stop
            httpx.Response(200, json=_EMPTY_PAGE),
            httpx.Response(200, json=_EMPTY_PAGE),
        ],
    )
    respx.post(f"{SONARR_URL}/api/v3/command").mock(
        return_value=httpx.Response(201, json=_COMMAND_RESP),
    )

    inst = _sonarr_instance(
        cutoff_enabled=True,
        cutoff_batch_size=2,
        cutoff_cooldown_days=7,
        cutoff_hourly_cap=0,
        cutoff_page_offset=2,
        batch_size=0,
    )
    await run_instance_search(inst, MASTER_KEY)

    # Verify the first cutoff request used page=2
    first_cutoff = cutoff_route.calls[0].request
    assert "page=2" in str(first_cutoff.url)


@pytest.mark.asyncio()
@respx.mock
async def test_cutoff_page_offset_persisted_after_cycle(
    seeded_instances: None,
) -> None:
    """After the cutoff pass, the next page offset is saved to the DB."""
    cutoff_page1 = _sonarr_page([_make_episode(301)])

    # Missing pass: empty
    respx.get(f"{SONARR_URL}/api/v3/wanted/missing").mock(
        return_value=httpx.Response(200, json=_EMPTY_PAGE),
    )
    respx.get(f"{SONARR_URL}/api/v3/wanted/cutoff").mock(
        side_effect=[
            httpx.Response(200, json=cutoff_page1),
            httpx.Response(200, json=_EMPTY_PAGE),
        ],
    )
    respx.post(f"{SONARR_URL}/api/v3/command").mock(
        return_value=httpx.Response(201, json=_COMMAND_RESP),
    )

    inst = _sonarr_instance(
        cutoff_enabled=True,
        cutoff_batch_size=2,
        cutoff_cooldown_days=7,
        cutoff_hourly_cap=0,
        cutoff_page_offset=1,
        batch_size=0,
    )
    await sync_instance_row(inst)
    await run_instance_search(inst, MASTER_KEY)

    updated = await get_instance(1, master_key=MASTER_KEY)
    assert updated is not None
    assert updated.schedule.cutoff_page_offset == 2


# ---------------------------------------------------------------------------
# Partial page consumption: offset should not skip past the current page
# ---------------------------------------------------------------------------


@pytest.mark.asyncio()
@respx.mock
async def test_batch_fills_mid_page_does_not_skip_page(
    seeded_instances: None,
) -> None:
    """When the batch fills partway through a page, the offset stays on that page."""
    # Page 1 has 5 items, but batch_size=1 means only 1 will be searched.
    # The remaining 4 items should not be skipped by the offset advancing.
    big_page = _sonarr_page(
        [
            _make_episode(101),
            _make_episode(102),
            _make_episode(103),
            _make_episode(104),
            _make_episode(105),
        ]
    )

    respx.get(f"{SONARR_URL}/api/v3/wanted/missing").mock(
        return_value=httpx.Response(200, json=big_page),
    )
    respx.post(f"{SONARR_URL}/api/v3/command").mock(
        return_value=httpx.Response(201, json=_COMMAND_RESP),
    )

    inst = _sonarr_instance(missing_page_offset=1, batch_size=1)
    await sync_instance_row(inst)
    count = await run_instance_search(inst, MASTER_KEY)

    assert count == 1
    # Offset should stay at page 1 (not advance to 2) since the page
    # was only partially consumed.
    updated = await get_instance(1, master_key=MASTER_KEY)
    assert updated is not None
    assert updated.schedule.missing_page_offset == 1


# ---------------------------------------------------------------------------
# Start page=1 (default): no wrapping attempted
# ---------------------------------------------------------------------------


@pytest.mark.asyncio()
@respx.mock
async def test_no_wrap_when_start_page_is_one(
    seeded_instances: None,
) -> None:
    """When start_page=1 and page returns empty, pass stops (no wrap)."""
    route = respx.get(f"{SONARR_URL}/api/v3/wanted/missing")
    route.mock(return_value=httpx.Response(200, json=_EMPTY_PAGE))

    inst = _sonarr_instance(missing_page_offset=1, batch_size=2)
    count = await run_instance_search(inst, MASTER_KEY)

    assert count == 0
    # Only one fetch: page 1 empty, no wrap attempted
    assert len(route.calls) == 1


# ---------------------------------------------------------------------------
# Chronological walk across cycles when cooldowns mark nothing (#954)
# ---------------------------------------------------------------------------


def _episodes(count: int, first_id: int = 101) -> list[dict[str, Any]]:
    return [_make_episode(first_id + i) for i in range(count)]


def _serve_pages(
    records: list[dict[str, Any]],
    *,
    fail_pages: frozenset[int] = frozenset(),
    down_pages: frozenset[int] = frozenset(),
) -> Callable[[httpx.Request], httpx.Response]:
    """Answer a wanted-list read with the slice its ``page`` and ``pageSize`` ask for.

    A page in *fail_pages* answers 503 once; a page in *down_pages* always does.
    """
    failing = set(fail_pages)

    def handler(request: httpx.Request) -> httpx.Response:
        page = int(request.url.params["page"])
        size = int(request.url.params["pageSize"])
        if page in down_pages:
            return httpx.Response(503)
        if page in failing:
            failing.discard(page)
            return httpx.Response(503)
        chunk = records[(page - 1) * size : page * size]
        body = {"page": page, "pageSize": size, "totalRecords": len(records), "records": chunk}
        return httpx.Response(200, json=body)

    return handler


def _mock_sonarr(
    records: list[dict[str, Any]],
    *,
    kind: str = "missing",
    base_url: str = SONARR_URL,
    fail_pages: frozenset[int] = frozenset(),
    down_pages: frozenset[int] = frozenset(),
) -> None:
    other = "cutoff" if kind == "missing" else "missing"
    respx.get(f"{base_url}/api/v3/wanted/{kind}").mock(
        side_effect=_serve_pages(records, fail_pages=fail_pages, down_pages=down_pages)
    )
    respx.get(f"{base_url}/api/v3/wanted/{other}").mock(
        return_value=httpx.Response(200, json=_EMPTY_PAGE)
    )
    respx.post(f"{base_url}/api/v3/command").mock(
        return_value=httpx.Response(201, json=_COMMAND_RESP)
    )


async def _searched_ids(kind: str) -> list[int]:
    return [
        row["item_id"]
        for row in await get_log_rows()
        if row["action"] == "searched" and row["search_kind"] == kind
    ]


async def _run(instance: Instance, kind: str = "missing") -> list[int]:
    """Run one cycle as *instance* reads; return the ids it searched."""
    before = await _searched_ids(kind)
    await run_instance_search(instance, MASTER_KEY)
    return (await _searched_ids(kind))[len(before) :]


async def _cycle(instance: Instance, kind: str = "missing") -> tuple[list[int], int]:
    """Run one cycle from the offsets stored now; return its searched ids and the offset after."""
    stored = await stored_offsets(instance.core.id)
    schedule = replace(
        instance.schedule,
        missing_page_offset=stored["missing_page_offset"],
        cutoff_page_offset=stored["cutoff_page_offset"],
    )
    searched = await _run(replace(instance, schedule=schedule), kind)
    return searched, (await stored_offsets(instance.core.id))[f"{kind}_page_offset"]


async def _cycles(instance: Instance, count: int, kind: str = "missing") -> list[list[int]]:
    return [(await _cycle(instance, kind))[0] for _ in range(count)]


async def _walk_instance(**overrides: Any) -> Instance:
    instance = _sonarr_instance(**{"cooldown_days": 0, **overrides})
    await sync_instance_row(instance)
    return instance


def _seasons_over_two_pages() -> list[dict[str, Any]]:
    """Page 1: season A (series 55) nine times, then B (56); page 2: A twice, then C (57)."""
    season_b = [_make_episode(110, series_id=56)]
    season_c = [_make_episode(113 + i, series_id=57) for i in range(3)]
    return _episodes(9) + season_b + _episodes(2, first_id=111) + season_c


def _chunks(ids: list[int], size: int, count: int) -> list[list[int]]:
    """Return *count* consecutive chunks of *ids*, wrapping at the end of the list."""
    return [[ids[(n * size + i) % len(ids)] for i in range(size)] for n in range(count)]


@pytest.mark.asyncio()
@respx.mock
async def test_missing_walk_continues_mid_page_at_cooldown_zero(
    seeded_instances: None,
) -> None:
    """Cooldown 0: each cycle searches the next items, the offset follows, the wrap starts over."""
    records = _episodes(25)
    _mock_sonarr(records)
    instance = await _walk_instance()

    results = [await _cycle(instance) for _ in range(14)]

    ids = [r["id"] for r in records]
    assert [searched for searched, _ in results] == _chunks(ids, 2, 14)
    assert [offset for _, offset in results] == [1, 1, 1, 1, 2, 2, 2, 2, 2, 3, 3, 3, 1, 1]


@pytest.mark.asyncio()
@respx.mock
async def test_cutoff_walk_continues_mid_page_at_cutoff_cooldown_zero(
    seeded_instances: None,
) -> None:
    """Cutoff Cooldown 0 shares the walk rule: no cutoff item twice before the list runs out."""
    records = _episodes(10, first_id=301)
    _mock_sonarr(records, kind="cutoff")
    instance = await _walk_instance(
        missing_enabled=False,
        cutoff_enabled=True,
        cutoff_batch_size=2,
        cutoff_cooldown_days=0,
        cutoff_hourly_cap=0,
    )

    results = [await _cycle(instance, "cutoff") for _ in range(5)]

    assert [searched for searched, _ in results] == _chunks([r["id"] for r in records], 2, 5)
    assert [offset for _, offset in results] == [1, 1, 1, 2, 3]


@pytest.mark.asyncio()
@respx.mock
async def test_walk_moves_on_when_the_cooldown_ends_before_the_page_does(
    seeded_instances: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Cooldown 1 with a cycle every 8 hours: the first items come off cooldown mid-page."""
    records = _episodes(25)
    _mock_sonarr(records)
    instance = await _walk_instance(cooldown_days=1)
    now = [datetime(2026, 1, 1, tzinfo=UTC)]
    monkeypatch.setattr("houndarr.repositories.cooldowns._now_utc", lambda: now[0])

    searched: list[list[int]] = []
    for _ in range(6):
        searched.append((await _cycle(instance))[0])
        now[0] += timedelta(hours=8)

    assert searched == _chunks([r["id"] for r in records], 2, 6)


@pytest.mark.asyncio()
@respx.mock
async def test_walk_leaves_a_long_cooldown_cycle_as_it_was(
    seeded_instances: None,
) -> None:
    """Cooldown 7: the page is re-read from the top and the same cooldown rows are written."""
    _mock_sonarr(_episodes(25))
    instance = await _walk_instance(cooldown_days=7)

    assert await _cycles(instance, 3) == [[101, 102], [103, 104], [105, 106]]

    rows = await get_log_rows()
    skipped = [(r["item_id"], r["reason"]) for r in rows if r["action"] == "skipped"]
    assert skipped == [(i, "on cooldown (7d)") for i in (101, 102, 103, 104)]
    assert (await stored_offsets(1))["missing_page_offset"] == 1


@pytest.mark.asyncio()
@respx.mock
async def test_a_cycle_from_an_old_offset_leaves_the_newer_walk(
    seeded_instances: None,
) -> None:
    """A cycle queued behind another runs from the offset it read before; the walk keeps going."""
    _mock_sonarr(_episodes(25))
    instance = await _walk_instance()
    await _cycles(instance, 6)

    stale = replace(instance, schedule=replace(instance.schedule, missing_page_offset=1))
    assert await _run(stale) == [101, 102]
    assert (await stored_offsets(1))["missing_page_offset"] == 2

    assert await _cycle(instance) == ([113, 114], 2)


@pytest.mark.asyncio()
@respx.mock
async def test_a_cutoff_cycle_from_an_old_offset_leaves_the_newer_walk(
    seeded_instances: None,
) -> None:
    """The cutoff pass puts back its own walk after a refused offset write."""
    _mock_sonarr(_episodes(25, first_id=301), kind="cutoff")
    instance = await _walk_instance(
        missing_enabled=False,
        cutoff_enabled=True,
        cutoff_batch_size=2,
        cutoff_cooldown_days=0,
        cutoff_hourly_cap=0,
    )
    await _cycles(instance, 5, "cutoff")

    stale = replace(instance, schedule=replace(instance.schedule, cutoff_page_offset=1))
    assert await _run(stale, "cutoff") == [301, 302]
    assert (await stored_offsets(1))["cutoff_page_offset"] == 2

    assert await _cycle(instance, "cutoff") == ([311, 312], 2)


@pytest.mark.asyncio()
@respx.mock
async def test_a_failed_page_read_keeps_the_walk(
    seeded_instances: None,
) -> None:
    """A pass that searches 125, then fails, keeps it; the next cycle wraps without repeating it."""
    _mock_sonarr(_episodes(25), fail_pages=frozenset({4}))
    instance = await _walk_instance()
    await _cycles(instance, 12)

    with pytest.raises(EngineError):
        await run_instance_search(
            replace(instance, schedule=replace(instance.schedule, missing_page_offset=3)),
            MASTER_KEY,
        )

    assert await _cycle(instance) == ([101, 102], 1)


@pytest.mark.asyncio()
@respx.mock
async def test_a_page_that_keeps_failing_does_not_repeat_the_page_before_it(
    seeded_instances: None,
) -> None:
    """A pass that searched the rest of its page, then cannot read the next one, keeps that."""
    unreleased = {**_make_episode(110), "airDateUtc": _FUTURE_AIR_DATE}
    _mock_sonarr(
        [*_episodes(9), unreleased, *_episodes(5, first_id=111)], down_pages=frozenset({2})
    )
    instance = await _walk_instance()
    await _cycles(instance, 4)

    searched: list[list[int]] = []
    for _ in range(2):
        before = await _searched_ids("missing")
        with pytest.raises(EngineError):
            await run_instance_search(instance, MASTER_KEY)
        searched.append((await _searched_ids("missing"))[len(before) :])

    assert searched == [[109], []]


@pytest.mark.asyncio()
@respx.mock
async def test_a_refused_offset_write_leaves_no_walk_behind(
    seeded_instances: None,
) -> None:
    """A cycle that ran from an older offset and found no walk leaves none for the row's page."""
    _mock_sonarr(_episodes(25))
    instance = await _walk_instance(missing_page_offset=2)

    stale = replace(instance, schedule=replace(instance.schedule, missing_page_offset=1))
    assert await _run(stale) == [101, 102]

    assert (instance.core.id, "missing") not in search_loop._chronological_walks


@pytest.mark.asyncio()
@respx.mock
async def test_items_skipped_before_a_wrap_count_in_the_new_lap(
    seeded_instances: None,
) -> None:
    """A pass that wraps and reads its start page again searches what it skipped there."""
    records = _episodes(120)
    _mock_sonarr(records)
    instance = await _walk_instance(batch_size=100)
    ids = [r["id"] for r in records]

    searched = await _cycles(instance, 3)

    assert searched[1] == ids[100:] + ids[:80]
    assert searched[2] == ids[80:] + ids[:60]


@pytest.mark.asyncio()
@respx.mock
async def test_walk_carries_a_batch_across_a_page_boundary(
    seeded_instances: None,
) -> None:
    """Batch 13 reads pages of 50, so a cycle runs off the end of a page into the next."""
    records = _episodes(60)
    _mock_sonarr(records)
    instance = await _walk_instance(batch_size=13)

    results = [await _cycle(instance) for _ in range(5)]

    assert [searched for searched, _ in results] == _chunks([r["id"] for r in records], 13, 5)
    assert [offset for _, offset in results] == [1, 1, 1, 2, 1]


@pytest.mark.asyncio()
@respx.mock
async def test_a_new_page_size_starts_the_page_over(
    seeded_instances: None,
) -> None:
    """A batch change moves page boundaries, so the walk held for the old ones is dropped."""
    _mock_sonarr(_episodes(25))
    instance = await _walk_instance()
    await _cycles(instance, 2)

    bigger = replace(instance, missing=replace(instance.missing, batch_size=3))
    assert await _cycles(bigger, 1) == [[101, 102, 103]]


@pytest.mark.asyncio()
@respx.mock
async def test_a_walk_held_for_another_page_is_dropped(
    seeded_instances: None,
) -> None:
    """The row's offset went back to page 1, so a walk held for page 2 no longer applies."""
    _mock_sonarr(_episodes(25))
    instance = await _walk_instance()
    await _cycles(instance, 6)
    await sync_instance_row(instance)

    assert await _cycle(instance) == ([101, 102], 1)


@pytest.mark.asyncio()
@respx.mock
async def test_a_walk_held_for_another_url_is_dropped(
    seeded_instances: None,
) -> None:
    """Pointing the instance at another *arr starts that *arr's list from the top."""
    other_url = "http://sonarr-two:8989"
    _mock_sonarr(_episodes(25))
    _mock_sonarr(_episodes(25), base_url=other_url)
    instance = await _walk_instance()
    await _cycles(instance, 2)

    moved = replace(instance, core=replace(instance.core, url=other_url))
    assert await _cycles(moved, 1) == [[101, 102]]


@pytest.mark.asyncio()
@respx.mock
async def test_season_context_searches_each_season_once_per_lap_at_cooldown_zero(
    seeded_instances: None,
) -> None:
    """Season A, met again on page 2, waits for the next lap; the lap starts over in order."""
    _mock_sonarr(_seasons_over_two_pages())
    instance = await _walk_instance(
        batch_size=1, sonarr_search_mode=SonarrSearchMode.season_context
    )

    results = [await _cycle(instance) for _ in range(5)]

    a, b, c = [-55001], [-56001], [-57001]
    assert results == [(a, 1), (b, 2), (c, 2), (a, 1), (b, 2)]


@pytest.mark.asyncio()
@respx.mock
@pytest.mark.parametrize(
    ("air_date", "reason"),
    [
        (
            (datetime.now(UTC) - timedelta(hours=1)).isoformat().replace("+00:00", "Z"),
            "post-release grace",
        ),
        (_FUTURE_AIR_DATE, "not yet released"),
    ],
    ids=["grace", "held"],
)
async def test_a_page_read_twice_in_one_pass_writes_its_release_rows_once(
    seeded_instances: None, air_date: str, reason: str
) -> None:
    """Season context: the wrap back to page 1 meets the blocked season a second time."""
    blocked = {**_make_episode(201, series_id=60), "airDateUtc": air_date}
    others = [_make_episode(202 + i, series_id=61 + i) for i in range(3)]
    _mock_sonarr([blocked, *others])
    instance = await _walk_instance(
        batch_size=2, sonarr_search_mode=SonarrSearchMode.season_context
    )

    assert await _cycles(instance, 2) == [[-61001, -62001], [-63001, -61001]]

    release_rows = [
        r["cycle_id"]
        for r in await get_log_rows()
        if r["action"] == "skipped" and (r["reason"] or "").startswith(reason)
    ]
    assert len(release_rows) == 2
    assert len(set(release_rows)) == 2


@pytest.mark.asyncio()
@respx.mock
async def test_a_list_on_one_page_starts_its_next_lap_without_a_lost_cycle(
    seeded_instances: None,
) -> None:
    """A pass on page 1 that finds every searchable item already done wraps and starts over."""
    unreleased = [{**_make_episode(109 + i), "airDateUtc": _FUTURE_AIR_DATE} for i in range(2)]
    _mock_sonarr([*_episodes(8), *unreleased])
    instance = await _walk_instance()

    results = [await _cycle(instance) for _ in range(5)]

    assert [searched for searched, _ in results] == _chunks(list(range(101, 109)), 2, 5)
    assert [offset for _, offset in results] == [1, 1, 1, 1, 1]


@pytest.mark.asyncio()
@respx.mock
async def test_a_long_cooldown_still_decides_past_the_page(
    seeded_instances: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Season A, searched on page 1, is searched again on page 2 once its cooldown has ended."""
    _mock_sonarr(_seasons_over_two_pages())
    instance = await _walk_instance(
        batch_size=1, cooldown_days=14, sonarr_search_mode=SonarrSearchMode.season_context
    )
    now = [datetime(2026, 1, 1, tzinfo=UTC)]
    monkeypatch.setattr("houndarr.repositories.cooldowns._now_utc", lambda: now[0])

    searched = await _cycles(instance, 2)
    now[0] += timedelta(days=15)
    searched += await _cycles(instance, 1)

    assert searched == [[-55001], [-56001], [-55001]]


@pytest.mark.asyncio()
@respx.mock
async def test_random_order_holds_no_walk(
    seeded_instances: None,
) -> None:
    _mock_sonarr(_episodes(25))
    instance = await _walk_instance(search_order=SearchOrder.random)

    await _cycles(instance, 3)

    assert search_loop._chronological_walks == {}


_MOCK = "http://mock-arr"
_MOCK_SEED = SeedConfig(
    seed=42, sonarr_series=200, sonarr_episodes_per_series=10, shuffle_dates=True
)


async def _mock_walk_order(instance: Instance, kind: str, page_size: int) -> list[int]:
    """Read the whole list the way a pass does and return its ids in order."""
    adapter = get_adapter(instance.core.type)
    order: list[int] = []
    async with adapter.make_client(instance) as client:
        fetch = client.get_missing if kind == "missing" else client.get_cutoff_unmet
        adapt = adapter.adapt_missing if kind == "missing" else adapter.adapt_cutoff
        page = 1
        while items := await fetch(page=page, page_size=page_size):
            order.extend(adapt(item, instance).item_id for item in items)
            page += 1
    return order


@pytest.mark.integration()
@pytest.mark.asyncio()
@respx.mock
@pytest.mark.parametrize(
    ("instance_id", "itype", "kind", "date_field", "cycles"),
    [
        (1, InstanceType.sonarr, "missing", "airDateUtc", 52),
        (1, InstanceType.sonarr, "cutoff", "airDateUtc", 22),
        (2, InstanceType.radarr, "missing", "inCinemas", 15),
        (6, InstanceType.whisparr_v3, "missing", "releaseDate", 15),
        (6, InstanceType.whisparr_v3, "cutoff", "releaseDate", 7),
    ],
)
async def test_walk_covers_every_mock_item_once_per_lap(
    seeded_instances: None,
    instance_id: int,
    itype: InstanceType,
    kind: str,
    date_field: str,
    cycles: int,
) -> None:
    """Batch 20 at cooldown 0 against the seeded mock: oldest first, then a new lap."""
    respx.route(host="mock-arr").mock(side_effect=respx.ASGIHandler(create_app(_MOCK_SEED)))
    missing = kind == "missing"
    instance = make_instance(
        instance_id=instance_id,
        itype=itype,
        url=f"{_MOCK}/{itype.value}",
        missing_enabled=missing,
        batch_size=20,
        hourly_cap=0,
        cooldown_days=0,
        post_release_grace_hrs=0,
        cutoff_enabled=not missing,
        cutoff_batch_size=20,
        cutoff_cooldown_days=0,
        cutoff_hourly_cap=0,
    )
    await sync_instance_row(instance)
    page_size = search_loop._missing_page_size(20) if missing else search_loop._cutoff_page_size(20)
    order = await _mock_walk_order(instance, kind, page_size)

    results = [await _cycle(instance, kind) for _ in range(cycles)]

    seeded = getattr(build_state(_MOCK_SEED), itype.value)
    date_of = {leaf["id"]: leaf[date_field] for leaf in seeded.leaves}
    dates = [date_of[item_id] for item_id in order]
    assert sorted(order) == sorted(getattr(seeded, f"{kind}_ids"))
    assert dates == sorted(dates)
    assert [searched for searched, _ in results] == _chunks(order, 20, cycles)
    pages = -(-len(order) // page_size)
    expected_offsets = [
        pages + 1 if done % len(order) == 0 else done % len(order) // page_size + 1
        for done in range(20, 20 * cycles + 1, 20)
    ]
    assert [offset for _, offset in results] == expected_offsets
