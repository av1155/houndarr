"""A chronological upgrade pass over a whole library resumes after the last item it looked at.

Radarr, Lidarr, Readarr and Whisparr v3 keep a position in the library (issue
#1042).  It used to count only the items charged to the scan budget.  Items
skipped by a tag filter, by the download queue or as part of an artist already
handled did not move it, so with most of a library filtered out the pass kept
starting over far behind the next item it could search, and spent whole cycles
re-reading items on cooldown.
"""

from __future__ import annotations

import json
import math
import random
from dataclasses import replace
from typing import Any

import httpx
import pytest
import respx

from houndarr.services.cooldown import record_search
from houndarr.services.instances import Instance, InstanceType, LidarrSearchMode, SearchOrder
from tests.conftest import serve_download_queue
from tests.mock_arr.server import SeedConfig, create_app

from .conftest import (
    _COMMAND_RESP,
    RADARR_URL,
    get_log_rows,
    insert_search_log_row,
    make_instance,
    run_upgrade_cycle,
    stored_offsets,
    sync_instance_row,
)

_RADARR_ID = 2
_LIDARR_ID = 3
_TAG = {"id": 7, "label": "keep"}


def _serve_radarr(count: int, tagged: set[int]) -> respx.Route:
    """Serve finished movies 1 to *count*, some tagged; return the command route."""
    library = [
        {
            "id": movie_id,
            "title": f"Movie {movie_id}",
            "year": 2023,
            "monitored": True,
            "hasFile": True,
            "movieFile": {"qualityCutoffNotMet": False},
            "tags": [_TAG["id"]] if movie_id in tagged else [],
        }
        for movie_id in range(1, count + 1)
    ]
    respx.get(f"{RADARR_URL}/api/v3/movie").mock(return_value=httpx.Response(200, json=library))
    respx.get(f"{RADARR_URL}/api/v3/tag").mock(return_value=httpx.Response(200, json=[_TAG]))
    return respx.post(f"{RADARR_URL}/api/v3/command").mock(
        return_value=httpx.Response(201, json=_COMMAND_RESP)
    )


async def _instance(
    *, offset: int = 0, include_tag: bool = True, batch: int = 1, cap: int = 0, **overrides: Any
) -> Instance:
    """Build an upgrade-only instance and store its switches and offset."""
    settings: dict[str, Any] = {
        "instance_id": _RADARR_ID,
        "itype": InstanceType.radarr,
        "missing_enabled": False,
        "upgrade_enabled": True,
        "upgrade_batch_size": batch,
        "upgrade_hourly_cap": cap,
        "upgrade_item_offset": offset,
    }
    instance = make_instance(**{**settings, **overrides})
    if include_tag:
        tag_filter = replace(instance.tag_filter, include=(_TAG["label"],))
        instance = replace(instance, tag_filter=tag_filter)
    await sync_instance_row(instance)
    return instance


def _searched(command: respx.Route) -> list[int]:
    return [json.loads(call.request.content)["movieIds"][0] for call in command.calls]


@pytest.mark.asyncio()
@pytest.mark.parametrize(
    ("tagged", "queued", "on_cooldown", "start", "searched", "offset_after"),
    [
        pytest.param({4}, set(), set(), 0, [4], 4, id="tag-filter"),
        pytest.param({2}, set(), set(), 4, [2], 2, id="tag-filter-across-the-wrap"),
        pytest.param({3, 4, 5, 6}, {3, 4}, set(), 0, [5], 5, id="download-queue"),
        pytest.param({1, 2, 3}, set(), {1, 2}, 0, [3], 3, id="cooldown"),
        pytest.param({2, 3, 4, 5}, {3}, {2}, 0, [4], 4, id="every-skip"),
        pytest.param(set(), set(), set(), 2, [], 2, id="nothing-to-search"),
    ],
)
@respx.mock
async def test_the_next_cycle_starts_after_the_last_item_looked_at(
    seeded_instances: None,
    tagged: set[int],
    queued: set[int],
    on_cooldown: set[int],
    start: int,
    searched: list[int],
    offset_after: int,
) -> None:
    command = _serve_radarr(6, tagged)
    serve_download_queue([{"id": i, "movieId": i} for i in queued])
    for movie_id in on_cooldown:
        await record_search(_RADARR_ID, movie_id, "movie", "upgrade")

    await run_upgrade_cycle(await _instance(offset=start))

    assert _searched(command) == searched
    assert (await stored_offsets(_RADARR_ID))["upgrade_item_offset"] == offset_after


@pytest.mark.asyncio()
@pytest.mark.parametrize(
    ("used", "searched", "offset_after"),
    [pytest.param(2, [], 1, id="first-item"), pytest.param(1, [2], 4, id="a-later-item")],
)
@respx.mock
async def test_the_item_that_meets_the_hourly_cap_comes_first_next_time(
    seeded_instances: None, used: int, searched: list[int], offset_after: int
) -> None:
    command = _serve_radarr(6, {2, 5})
    for _ in range(used):
        await insert_search_log_row(
            instance_id=_RADARR_ID,
            item_id=99,
            item_type="movie",
            search_kind="upgrade",
            action="searched",
        )

    await run_upgrade_cycle(await _instance(batch=3, cap=2))

    assert _searched(command) == searched
    assert (await stored_offsets(_RADARR_ID))["upgrade_item_offset"] == offset_after


@pytest.mark.asyncio()
@respx.mock
async def test_tagged_items_at_the_end_of_a_library_are_searched_one_cycle_after_another(
    seeded_instances: None,
) -> None:
    command = _serve_radarr(60, set(range(46, 61)))
    instance = await _instance()

    assert [await run_upgrade_cycle(instance) for _ in range(15)] == [1] * 15

    assert _searched(command) == list(range(46, 61))


@pytest.mark.asyncio()
@pytest.mark.parametrize("seed", range(8))
@respx.mock
async def test_every_allowed_item_is_searched_once_with_no_idle_cycle(
    seeded_instances: None, seed: int
) -> None:
    rng = random.Random(seed)
    count = rng.randint(30, 300)
    tagged = set(rng.sample(range(1, count + 1), rng.randint(9, 25)))
    batch = rng.randint(1, 5)
    command = _serve_radarr(count, tagged)
    instance = await _instance(batch=batch, offset=rng.randrange(count))

    sent = [await run_upgrade_cycle(instance) for _ in range(math.ceil(len(tagged) / batch))]

    assert 0 not in sent
    assert sorted(_searched(command)) == sorted(tagged)


@pytest.mark.asyncio()
@respx.mock
async def test_the_rest_of_an_artist_already_handled_is_passed_over(
    seeded_instances: None,
) -> None:
    mock = create_app(
        SeedConfig(
            sonarr_series=2,
            radarr_movies=6,
            lidarr_artists=12,
            lidarr_albums_per_artist=40,
            readarr_authors=2,
            whisparr_v2_series=2,
            whisparr_v3_movies=6,
            missing_ratio=0.0,
            cutoff_ratio=0.0,
        )
    )
    respx.route(host="mock-arr").mock(side_effect=respx.ASGIHandler(mock))
    instance = await _instance(
        include_tag=False,
        instance_id=_LIDARR_ID,
        itype=InstanceType.lidarr,
        url="http://mock-arr/lidarr",
        upgrade_lidarr_search_mode=LidarrSearchMode.artist_context,
    )

    sent = [await run_upgrade_cycle(instance) for _ in range(12)]

    assert sent == [1] * 12
    rows = [r["item_id"] for r in await get_log_rows() if r["action"] == "searched"]
    assert len(set(rows)) == 12


@pytest.mark.asyncio()
@respx.mock
async def test_random_order_leaves_the_offset_alone(seeded_instances: None) -> None:
    _serve_radarr(6, set(range(1, 7)))

    instance = await _instance(offset=3, search_order=SearchOrder.random)
    assert await run_upgrade_cycle(instance) == 1

    assert (await stored_offsets(_RADARR_ID))["upgrade_item_offset"] == 3
