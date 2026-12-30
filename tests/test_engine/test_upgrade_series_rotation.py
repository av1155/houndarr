"""The upgrade pass gives every group of series, and every series in it, its turn.

Sonarr and Whisparr v2 offer the pass a few series per cycle.  A cycle that
the hourly cap stopped moved on to the next few all the same, so at the
default interval and cap every second group was passed over.  In chronological
order a position stored from one group was applied to the next, another set of
episodes, and could settle into a loop that never reached some of them
(issue #1043).

Within a group the never searched episodes tie, and by id alone one series
was searched to its end before the next one got a turn.  A group the tag
filter rules out cost a cycle without a search (issue #1085).
"""

from __future__ import annotations

import json
import math
from collections import Counter
from dataclasses import replace
from typing import Any

import httpx
import pytest
import respx

from houndarr.database import get_db
from houndarr.engine.adapters.sonarr import _season_item_id
from houndarr.enums import ItemType
from houndarr.services.cooldown import record_search
from houndarr.services.instances import (
    Instance,
    InstanceType,
    SearchOrder,
    SonarrSearchMode,
    TagFilterPolicy,
    WhisparrV2SearchMode,
)
from tests.conftest import serve_download_queue
from tests.mock_arr.server import SeedConfig, create_app
from tests.mock_arr.store import AppData

from .conftest import (
    get_log_rows,
    insert_search_log_row,
    make_instance,
    run_upgrade_cycle,
    stored_offsets,
    sync_instance_row,
)

_INSTANCE_IDS = {InstanceType.sonarr: 1, InstanceType.whisparr_v2: 5}
_SEASON_MODES: dict[str, Any] = {
    "upgrade_sonarr_search_mode": SonarrSearchMode.season_context,
    "upgrade_whisparr_v2_search_mode": WhisparrV2SearchMode.season_context,
}

_each_app = pytest.mark.parametrize("itype", list(_INSTANCE_IDS), ids=lambda t: t.value)
_each_order = pytest.mark.parametrize("order", list(SearchOrder), ids=lambda o: o.value)


def _serve(itype: InstanceType, lengths: list[int]) -> AppData:
    """Serve finished series, the first with ``lengths[0]`` episodes and so on."""
    mock = create_app(
        SeedConfig(
            sonarr_series=len(lengths),
            sonarr_episodes_per_series=max(lengths),
            radarr_movies=3,
            lidarr_artists=1,
            readarr_authors=1,
            whisparr_v2_series=len(lengths),
            whisparr_v2_episodes_per_series=max(lengths),
            whisparr_v3_movies=3,
            missing_ratio=0.0,
            cutoff_ratio=0.0,
        )
    )
    respx.route(host="mock-arr").mock(side_effect=respx.ASGIHandler(mock))
    data: AppData = getattr(mock.state.mock_state, itype.value)
    left = dict(zip(sorted({leaf["seriesId"] for leaf in data.leaves}), lengths, strict=True))
    kept = []
    for leaf in data.leaves:
        if left[leaf["seriesId"]]:
            left[leaf["seriesId"]] -= 1
            kept.append(leaf)
    data.leaves[:] = kept
    return data


async def _start(itype: InstanceType, order: SearchOrder, **overrides: Any) -> Instance:
    """Build an upgrade-only instance at the default batch and cap, and store its row."""
    settings: dict[str, Any] = {
        "instance_id": _INSTANCE_IDS[itype],
        "itype": itype,
        "url": f"http://mock-arr/{itype.value}",
        "missing_enabled": False,
        "upgrade_enabled": True,
        "upgrade_batch_size": 1,
        "upgrade_hourly_cap": 1,
        "search_order": order,
    }
    instance = make_instance(**{**settings, **overrides})
    await sync_instance_row(instance)
    return instance


async def _let_pass(minutes: int) -> None:
    """Move every logged search *minutes* into the past, where the hourly cap looks."""
    async with get_db() as conn:
        await conn.execute(
            "UPDATE search_log SET timestamp ="
            f" strftime('%Y-%m-%dT%H:%M:%f', timestamp, '-{minutes} minutes') || 'Z'"
        )
        await conn.commit()


def _split_into_seasons(data: AppData) -> dict[str, Any]:
    """Give each episode a season of its own, and return the settings that search by season."""
    for leaf in data.leaves:
        leaf["seasonNumber"] = leaf["absoluteEpisodeNumber"]
    return _SEASON_MODES


def _series_of(data: AppData) -> dict[int, int]:
    """Map the ids of episodes, and of seasons searched as a whole, to their series."""
    return {
        item_id: leaf["seriesId"]
        for leaf in data.leaves
        for item_id in (leaf["id"], _season_item_id(leaf["seriesId"], leaf["seasonNumber"]))
    }


async def _searched_ids() -> list[int]:
    return [int(r["item_id"]) for r in await get_log_rows() if r["action"] == "searched"]


@pytest.mark.asyncio()
@_each_app
@_each_order
@respx.mock
async def test_every_group_gets_its_turn_at_the_default_interval_and_cap(
    seeded_instances: None, itype: InstanceType, order: SearchOrder
) -> None:
    data = _serve(itype, [3] * 20)
    instance = await _start(itype, order)

    sent = []
    for _ in range(8):
        sent.append(await run_upgrade_cycle(instance))
        await _let_pass(31)

    assert sent == [1, 0] * 4, "every second cycle is stopped by the cap"
    series = sorted({leaf["seriesId"] for leaf in data.leaves})
    groups = [set(series[i : i + 5]) for i in range(0, 20, 5)]
    series_of = _series_of(data)
    searched = {series_of[i] for i in await _searched_ids()}
    assert [len(group & searched) for group in groups] == [1, 1, 1, 1]


@pytest.mark.asyncio()
@_each_order
@pytest.mark.parametrize(
    ("batch", "used", "lengths", "moved"),
    [
        pytest.param(1, 0, [3] * 10, True, id="searched"),
        pytest.param(1, 2, [3] * 10, False, id="capped-from-the-start"),
        pytest.param(3, 1, [3] * 10, True, id="capped-after-a-search"),
        pytest.param(1, 2, [0] * 9 + [1], True, id="capped-with-nothing-to-upgrade"),
    ],
)
@respx.mock
async def test_only_a_cycle_the_cap_stops_before_its_first_search_keeps_its_group(
    seeded_instances: None,
    order: SearchOrder,
    batch: int,
    used: int,
    lengths: list[int],
    moved: bool,
) -> None:
    _serve(InstanceType.sonarr, lengths)
    instance = await _start(
        InstanceType.sonarr, order, upgrade_batch_size=batch, upgrade_hourly_cap=2
    )
    for _ in range(used):
        await insert_search_log_row(
            instance_id=1,
            item_id=1,
            item_type="episode",
            search_kind="upgrade",
            action="searched",
        )

    await run_upgrade_cycle(instance)

    assert (await stored_offsets(1))["upgrade_series_offset"] == (5 if moved else 0)


@pytest.mark.asyncio()
@_each_order
@respx.mock
async def test_a_group_whose_series_cannot_be_read_does_not_stop_the_rotation(
    seeded_instances: None, order: SearchOrder
) -> None:
    refused = respx.get(url__regex=r"/sonarr/api/v3/episode\?seriesId=[1-5](&|$)")
    refused.mock(return_value=httpx.Response(500))
    _serve(InstanceType.sonarr, [2] * 10)
    instance = await _start(InstanceType.sonarr, order)

    assert [await run_upgrade_cycle(instance) for _ in range(2)] == [0, 1]
    assert refused.call_count == 5


@pytest.mark.asyncio()
@_each_app
@respx.mock
async def test_chronological_order_reaches_every_episode_of_an_uneven_library(
    seeded_instances: None, itype: InstanceType
) -> None:
    """The old position looped over this library without ever reaching its eleventh episode."""
    data = _serve(itype, [9, 2, 2, 1])
    instance = await _start(
        itype, SearchOrder.chronological, upgrade_hourly_cap=0, upgrade_series_window_size=2
    )

    # The first two series hold 11 episodes, and every second cycle is theirs.
    for _ in range(2 * 11):
        await run_upgrade_cycle(instance)

    searches = Counter(await _searched_ids())
    assert set(searches) == {leaf["id"] for leaf in data.leaves}
    assert set(searches.values()) == {1}


@pytest.mark.asyncio()
@pytest.mark.parametrize("grouped", [False, True], ids=["episode", "season"])
@_each_app
@respx.mock
async def test_chronological_order_takes_the_never_searched_then_the_oldest(
    seeded_instances: None, itype: InstanceType, grouped: bool
) -> None:
    data = _serve(itype, [1] * 5 if grouped else [5])
    ids = [leaf["id"] for leaf in data.leaves]
    modes: dict[str, Any] = {}
    if grouped:
        ids = [_season_item_id(leaf["seriesId"], leaf["seasonNumber"]) for leaf in data.leaves]
        modes = _SEASON_MODES
    instance = await _start(
        itype,
        SearchOrder.chronological,
        upgrade_hourly_cap=0,
        upgrade_batch_size=5,
        upgrade_item_offset=3,
        **modes,
    )
    item_type = "episode" if itype is InstanceType.sonarr else "whisparr_v2_episode"
    async with get_db() as conn:
        await conn.executemany(
            "INSERT INTO cooldowns (instance_id, item_id, item_type, search_kind, searched_at)"
            " VALUES (?, ?, ?, 'upgrade',"
            " strftime('%Y-%m-%dT%H:%M:%f', 'now', ? || ' days') || 'Z')",
            [
                (instance.core.id, ids[0], item_type, "-100"),
                (instance.core.id, ids[1], item_type, "-120"),
                (instance.core.id, ids[3], item_type, "-30"),
                # Another instance's search of the same id has no say.
                (2, ids[2], item_type, "-110"),
            ],
        )
        await conn.commit()

    assert await run_upgrade_cycle(instance) == 4

    assert await _searched_ids() == [ids[2], ids[4], ids[1], ids[0]]
    assert (await stored_offsets(instance.core.id))["upgrade_item_offset"] == 3


@pytest.mark.asyncio()
@pytest.mark.parametrize("batch", [1, 2, 5])
@pytest.mark.parametrize("grouped", [False, True], ids=["episode", "season"])
@_each_app
@respx.mock
async def test_the_series_of_a_group_take_turns(
    seeded_instances: None, itype: InstanceType, grouped: bool, batch: int
) -> None:
    data = _serve(itype, [3] * 10)
    modes = _split_into_seasons(data) if grouped else {}
    instance = await _start(
        itype,
        SearchOrder.chronological,
        upgrade_batch_size=batch,
        upgrade_hourly_cap=0,
        **modes,
    )
    series_of = _series_of(data)

    # Two groups of five series, visited in turn until all 15 items of each are searched.
    for _ in range(2 * math.ceil(15 / batch)):
        await run_upgrade_cycle(instance)
        turns = Counter(series_of[i] for i in await _searched_ids())
        for group in (range(1, 6), range(6, 11)):
            counts = [turns[series] for series in group]
            assert max(counts) - min(counts) <= 1, f"one series went twice first: {turns}"

    assert turns == Counter(dict.fromkeys(range(1, 11), 3))
    assert set(Counter(await _searched_ids()).values()) == {1}


@pytest.mark.asyncio()
@pytest.mark.parametrize("batch", [1, 3])
@pytest.mark.parametrize("grouped", [False, True], ids=["episode", "season"])
@pytest.mark.parametrize("stuck", ["queued", "refused"])
@_each_app
@respx.mock
async def test_an_item_that_is_not_searched_costs_its_series_no_turn(
    seeded_instances: None, itype: InstanceType, stuck: str, grouped: bool, batch: int
) -> None:
    refused: list[dict[str, Any]] = []
    respx.post(host="mock-arr", path__regex="/command$").mock(
        # None hands the request on to the mock.
        side_effect=lambda r: httpx.Response(500) if json.loads(r.content) in refused else None
    )
    data = _serve(itype, [3] * 5)
    modes = _split_into_seasons(data) if grouped else {}
    first = next(leaf for leaf in data.leaves if leaf["seriesId"] == 2)
    if stuck == "queued":
        serve_download_queue([{"episodeId": first["id"]}])
    else:
        refused += [
            {"name": "EpisodeSearch", "episodeIds": [first["id"]]},
            {"name": "SeasonSearch", "seriesId": 2, "seasonNumber": 1},
        ]
    instance = await _start(
        itype,
        SearchOrder.chronological,
        upgrade_batch_size=batch,
        upgrade_hourly_cap=0,
        **modes,
    )
    series_of = _series_of(data)

    # Two searches for each of the five series.
    searches = 0
    while searches < 10:
        searches += await run_upgrade_cycle(instance)
        turns = Counter(series_of[i] for i in await _searched_ids())
        counts = [turns[series] for series in range(1, 6)]
        assert max(counts) - min(counts) <= 1, f"a series lost its turn: {turns}"


@pytest.mark.asyncio()
@pytest.mark.parametrize("refused_series", [1, 5])
@_each_app
@respx.mock
async def test_a_series_whose_searches_all_fail_does_not_hold_up_its_group(
    seeded_instances: None, itype: InstanceType, refused_series: int
) -> None:
    refused: set[int] = set()
    respx.post(host="mock-arr", path__regex="/command$").mock(
        # None hands the request on to the mock.
        side_effect=lambda r: (
            httpx.Response(500) if refused & set(json.loads(r.content)["episodeIds"]) else None
        )
    )
    data = _serve(itype, [10] * 5)
    refused |= {leaf["id"] for leaf in data.leaves if leaf["seriesId"] == refused_series}
    instance = await _start(itype, SearchOrder.chronological, upgrade_hourly_cap=0)

    for _ in range(40):
        assert await run_upgrade_cycle(instance) == 1

    turns = Counter(_series_of(data)[i] for i in await _searched_ids())
    assert turns == Counter({series: 10 for series in range(1, 6) if series != refused_series})


async def _find_by_missing_search(instance: Instance, episode_id: int) -> None:
    """Leave what a missing search and the import after it leave behind."""
    is_sonarr = instance.core.type == InstanceType.sonarr
    item_type = ItemType.episode if is_sonarr else ItemType.whisparr_v2_episode
    await record_search(instance.core.id, episode_id, item_type, "upgrade")
    await insert_search_log_row(
        instance_id=instance.core.id,
        item_id=episode_id,
        item_type=item_type,
        search_kind="missing",
        action="searched",
    )


@pytest.mark.asyncio()
@_each_app
@respx.mock
async def test_new_episodes_of_a_weekly_show_cost_it_no_turn(
    seeded_instances: None, itype: InstanceType
) -> None:
    data = _serve(itype, [8] * 5)
    instance = await _start(itype, SearchOrder.chronological, upgrade_hourly_cap=0)
    series_of = _series_of(data)
    new_episodes = [leaf["id"] for leaf in reversed(data.leaves) if leaf["seriesId"] == 3]

    for episode_id in new_episodes[:4]:
        for _ in range(3):
            await _find_by_missing_search(instance, episode_id)
            await run_upgrade_cycle(instance)

    upgrades = [
        int(r["item_id"])
        for r in await get_log_rows()
        if r["action"] == "searched" and r["search_kind"] == "upgrade"
    ]
    turns = Counter(series_of[i] for i in upgrades)
    assert turns.total() == 12
    assert set(turns.values()) == {2, 3}, f"every series has its turn: {turns}"


def _tag(data: AppData, series_ids: set[int]) -> None:
    """Give the series in *series_ids* the tag ``keep``."""
    data.tags = [{"id": 7, "label": "keep"}]
    for parent in data.parents:
        parent["tags"] = [7] if parent["id"] in series_ids else []
    for leaf in data.leaves:
        leaf["series"]["tags"] = [7] if leaf["seriesId"] in series_ids else []


@pytest.mark.asyncio()
@pytest.mark.parametrize(
    ("policy", "allowed"),
    [
        pytest.param({"include": ("keep",)}, {8, 19}, id="include"),
        pytest.param({"exclude": ("keep",)}, set(range(1, 21)) - {8, 19}, id="exclude"),
    ],
)
@_each_app
@_each_order
@respx.mock
async def test_a_tag_filter_costs_no_cycle(
    seeded_instances: None,
    itype: InstanceType,
    order: SearchOrder,
    policy: dict[str, tuple[str, ...]],
    allowed: set[int],
) -> None:
    data = _serve(itype, [4] * 20)
    _tag(data, {8, 19})
    instance = await _start(itype, order)
    instance = replace(instance, tag_filter=TagFilterPolicy(**policy))

    sent = []
    for _ in range(12):
        sent.append(await run_upgrade_cycle(instance))
        await _let_pass(31)

    assert sent == [1, 0] * 6, "only the hourly cap stops a cycle"
    series_of = _series_of(data)
    assert {series_of[i] for i in await _searched_ids()} <= allowed


@pytest.mark.asyncio()
@_each_app
@respx.mock
async def test_a_tag_filter_that_rules_out_every_series_searches_nothing(
    seeded_instances: None, itype: InstanceType
) -> None:
    data = _serve(itype, [2] * 6)
    _tag(data, set())
    instance = await _start(itype, SearchOrder.chronological, upgrade_hourly_cap=0)
    instance = replace(instance, tag_filter=TagFilterPolicy(include=("keep",)))

    assert [await run_upgrade_cycle(instance) for _ in range(3)] == [0, 0, 0]
    assert await _searched_ids() == []
