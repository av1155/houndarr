"""The cutoff pass can search a whole season, artist or author (issue #1002).

Sonarr, Lidarr and Readarr each have a cutoff search mode of their own,
separate from the missing and upgrade modes.  A grouped search stamps its
cooldown on the parent's synthetic id, and the snapshot refresh deletes
every cooldown whose id is not on the *arr's list, so the adapters also
have to put the parents of the cutoff list in their reconcile sets.
Without that the same search would go out again after every refresh.
"""

from __future__ import annotations

import json
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any
from unittest.mock import AsyncMock

import httpx
import pytest
import respx

from houndarr.clients.base import WantedWalk, WantedWalks
from houndarr.clients.lidarr import MissingAlbum
from houndarr.clients.readarr import MissingBook
from houndarr.clients.sonarr import MissingEpisode
from houndarr.engine.adapters import lidarr as lidarr_adapter
from houndarr.engine.adapters import readarr as readarr_adapter
from houndarr.engine.adapters import sonarr as sonarr_adapter
from houndarr.engine.search_loop import _QUEUED_REASON, run_instance_search
from houndarr.repositories.search_log import fetch_latest_missing_reason
from houndarr.services.cooldown_reconcile import reconcile_cooldowns
from houndarr.services.instances import (
    InstanceType,
    LidarrSearchMode,
    ReadarrSearchMode,
    SonarrSearchMode,
)
from tests.conftest import serve_download_queue
from tests.mock_arr.server import SeedConfig, create_app

from .conftest import MASTER_KEY, get_log_rows, make_instance

_MOCK = "http://mock-arr"
_OLD = "2020-01-01T00:00:00Z"

# Three parents of ten items each, half of them below cutoff, so every
# parent holds several cutoff-unmet items.
_SMALL = SeedConfig(
    sonarr_series=3,
    radarr_movies=3,
    lidarr_artists=3,
    readarr_authors=3,
    whisparr_v2_series=3,
    whisparr_v3_movies=3,
    missing_ratio=0.3,
    cutoff_ratio=0.5,
)


@dataclass(frozen=True, slots=True)
class _App:
    module: Any
    instance_id: int
    itype: InstanceType
    item_type: str
    parent_id: Callable[[dict[str, Any]], int]
    cutoff_grouped: dict[str, Any]
    missing_grouped: dict[str, Any]
    grouped_command: str
    item_command: str

    def serve(self) -> Any:
        mock = create_app(_SMALL)
        respx.route(host="mock-arr").mock(side_effect=respx.ASGIHandler(mock))
        return getattr(mock.state.mock_state, self.itype.value)

    def instance(self, **overrides: Any) -> Any:
        settings: dict[str, Any] = {
            "missing_enabled": False,
            "batch_size": 100,
            "hourly_cap": 0,
            "cutoff_enabled": True,
            "cutoff_batch_size": 100,
            "cutoff_hourly_cap": 0,
            **overrides,
        }
        return make_instance(
            instance_id=self.instance_id,
            itype=self.itype,
            url=f"{_MOCK}/{self.itype.value}",
            **settings,
        )

    def parents(self, data: Any, ids: set[int]) -> set[int]:
        return {self.parent_id(leaf) for leaf in data.leaves if leaf["id"] in ids}

    async def reconcile_sets(self, instance: Any) -> Any:
        async with self.module.make_client(instance) as client:
            return await self.module.fetch_reconcile_sets(client, instance)


_SONARR = _App(
    module=sonarr_adapter,
    instance_id=1,
    itype=InstanceType.sonarr,
    item_type="episode",
    parent_id=lambda leaf: -(leaf["seriesId"] * 1000 + leaf["seasonNumber"]),
    cutoff_grouped={"cutoff_sonarr_search_mode": SonarrSearchMode.season_context},
    missing_grouped={"sonarr_search_mode": SonarrSearchMode.season_context},
    grouped_command="SeasonSearch",
    item_command="EpisodeSearch",
)
_LIDARR = _App(
    module=lidarr_adapter,
    instance_id=3,
    itype=InstanceType.lidarr,
    item_type="album",
    parent_id=lambda leaf: -(leaf["artistId"] * 1000),
    cutoff_grouped={"cutoff_lidarr_search_mode": LidarrSearchMode.artist_context},
    missing_grouped={"lidarr_search_mode": LidarrSearchMode.artist_context},
    grouped_command="ArtistSearch",
    item_command="AlbumSearch",
)
_READARR = _App(
    module=readarr_adapter,
    instance_id=4,
    itype=InstanceType.readarr,
    item_type="book",
    parent_id=lambda leaf: -(leaf["authorId"] * 1000),
    cutoff_grouped={"cutoff_readarr_search_mode": ReadarrSearchMode.author_context},
    missing_grouped={"readarr_search_mode": ReadarrSearchMode.author_context},
    grouped_command="AuthorSearch",
    item_command="BookSearch",
)
_each_app = pytest.mark.parametrize(
    "app", [_SONARR, _LIDARR, _READARR], ids=["sonarr", "lidarr", "readarr"]
)


@pytest.mark.asyncio()
@_each_app
@respx.mock
async def test_a_grouped_cutoff_search_is_not_repeated_after_a_snapshot_refresh(
    seeded_instances: None, app: _App
) -> None:
    data = app.serve()
    parents = app.parents(data, data.cutoff_ids)
    assert len(parents) < len(data.cutoff_ids), "a parent must hold several cutoff items"
    instance = app.instance(**app.cutoff_grouped)

    assert await run_instance_search(instance, MASTER_KEY) == len(parents)

    assert [c["name"] for c in data.command_log.entries] == [app.grouped_command] * len(parents)
    first = await get_log_rows()
    assert {r["item_id"] for r in first if r["action"] == "searched"} == parents
    assert {r["search_kind"] for r in first} == {"cutoff"}

    sets = await app.reconcile_sets(instance)
    assert await reconcile_cooldowns(app.instance_id, sets) == 0
    assert await run_instance_search(instance, MASTER_KEY) == 0

    assert len(data.command_log.entries) == len(parents)
    second = (await get_log_rows())[len(first) :]
    assert {(r["item_id"], r["action"], r["reason"]) for r in second} == {
        (parent, "skipped", "on cutoff cooldown (21d)") for parent in parents
    }


@pytest.mark.asyncio()
@_each_app
@respx.mock
async def test_the_cutoff_set_holds_parents_only_when_the_cutoff_pass_groups(app: _App) -> None:
    data = app.serve()
    leaves = {(app.item_type, i) for i in data.cutoff_ids}
    parents = {(app.item_type, i) for i in app.parents(data, data.cutoff_ids)}

    cutoff_grouped = await app.reconcile_sets(app.instance(**app.cutoff_grouped))
    missing_grouped = await app.reconcile_sets(app.instance(**app.missing_grouped))

    assert cutoff_grouped.cutoff == leaves | parents
    assert cutoff_grouped.missing == {(app.item_type, i) for i in data.missing_ids}
    assert missing_grouped.cutoff == leaves


@pytest.mark.asyncio()
@_each_app
async def test_a_cutoff_list_not_read_in_full_keeps_every_cutoff_cooldown(app: _App) -> None:
    walks: WantedWalks = {
        "missing": WantedWalk([], complete=True),
        "cutoff": WantedWalk([], complete=False, churned=True),
    }

    sets = await app.module.fetch_reconcile_sets(
        AsyncMock(), app.instance(**app.cutoff_grouped), walks=walks
    )

    assert sets.cutoff is None


@pytest.mark.asyncio()
@_each_app
@pytest.mark.parametrize("grouped", ["missing", "cutoff"])
@respx.mock
async def test_each_pass_searches_in_its_own_mode(
    seeded_instances: None, app: _App, grouped: str
) -> None:
    data = app.serve()
    mode = app.missing_grouped if grouped == "missing" else app.cutoff_grouped

    await run_instance_search(app.instance(missing_enabled=True, **mode), MASTER_KEY)

    searched = [r["search_kind"] for r in await get_log_rows() if r["action"] == "searched"]
    commands = [c["name"] for c in data.command_log.entries]
    per_item = "cutoff" if grouped == "missing" else "missing"
    assert set(zip(searched, commands, strict=True)) == {
        (grouped, app.grouped_command),
        (per_item, app.item_command),
    }


@pytest.mark.asyncio()
@_each_app
@respx.mock
async def test_a_parent_on_both_lists_is_searched_once_when_both_passes_group(
    seeded_instances: None, app: _App
) -> None:
    data = app.serve()
    missing = app.parents(data, data.missing_ids)
    cutoff = app.parents(data, data.cutoff_ids)
    assert missing & cutoff, "a parent must be on both lists"
    instance = app.instance(missing_enabled=True, **app.missing_grouped, **app.cutoff_grouped)

    await run_instance_search(instance, MASTER_KEY)

    searched = [r["item_id"] for r in await get_log_rows() if r["action"] == "searched"]
    assert sorted(searched) == sorted(missing | cutoff)


@pytest.mark.asyncio()
@_each_app
@respx.mock
async def test_a_parent_that_leaves_the_missing_list_stays_on_cutoff_cooldown(
    seeded_instances: None, app: _App
) -> None:
    """The missing pass stamps the shared row, so the cutoff list has to keep it too."""
    data = app.serve()
    missing = app.parents(data, data.missing_ids)
    cutoff = app.parents(data, data.cutoff_ids)
    assert missing & cutoff, "a parent must be on both lists"
    instance = app.instance(missing_enabled=True, **app.missing_grouped, **app.cutoff_grouped)
    assert await run_instance_search(instance, MASTER_KEY) == len(missing | cutoff)

    data.missing_ids.clear()
    await reconcile_cooldowns(app.instance_id, await app.reconcile_sets(instance))

    assert await run_instance_search(instance, MASTER_KEY) == 0
    assert len(data.command_log.entries) == len(missing | cutoff)

    done = min(cutoff)
    data.cutoff_ids -= {leaf["id"] for leaf in data.leaves if app.parent_id(leaf) == done}
    removed = await reconcile_cooldowns(app.instance_id, await app.reconcile_sets(instance))
    assert removed == 1, "a cooldown ends once neither list holds the parent"


@pytest.mark.asyncio()
@_each_app
@respx.mock
async def test_a_cutoff_cooldown_outlives_the_grouped_mode_while_the_missing_pass_groups(
    seeded_instances: None, app: _App
) -> None:
    data = app.serve()
    missing = app.parents(data, data.missing_ids)
    cutoff = app.parents(data, data.cutoff_ids)
    assert missing & cutoff, "a parent must be on both lists"
    await run_instance_search(app.instance(**app.cutoff_grouped), MASTER_KEY)
    first = await get_log_rows()

    switched = app.instance(missing_enabled=True, cutoff_enabled=False, **app.missing_grouped)
    await reconcile_cooldowns(app.instance_id, await app.reconcile_sets(switched))
    await run_instance_search(switched, MASTER_KEY)

    second = (await get_log_rows())[len(first) :]
    assert {r["item_id"] for r in second if r["action"] == "searched"} == missing - cutoff


@pytest.mark.asyncio()
@_each_app
@pytest.mark.parametrize("off", ["missing", "cutoff"])
@respx.mock
async def test_a_pass_that_is_switched_off_holds_back_no_parent(
    seeded_instances: None, app: _App, off: str
) -> None:
    """The form keeps a pass's mode when the pass is switched off, as in an airing season
    whose new episode must not wait because older ones are below cutoff."""
    data = app.serve()
    wanted = data.missing_ids if off == "cutoff" else data.cutoff_ids
    parents = app.parents(data, wanted)
    assert app.parents(data, data.missing_ids) & app.parents(data, data.cutoff_ids)
    instance = app.instance(
        missing_enabled=off != "missing",
        cutoff_enabled=off != "cutoff",
        **app.missing_grouped,
        **app.cutoff_grouped,
    )
    assert await run_instance_search(instance, MASTER_KEY) == len(parents)

    found = set(wanted)
    wanted.clear()
    await reconcile_cooldowns(app.instance_id, await app.reconcile_sets(instance))
    wanted |= found

    assert await run_instance_search(instance, MASTER_KEY) == len(parents)


@pytest.mark.asyncio()
@_each_app
@pytest.mark.parametrize(
    ("missing_groups", "cutoff_groups", "known"),
    [(True, False, True), (False, True, False), (True, True, False), (False, False, True)],
)
@respx.mock
async def test_an_unread_cutoff_list_hides_parents_only_when_the_cutoff_pass_groups(
    app: _App, missing_groups: bool, cutoff_groups: bool, known: bool
) -> None:
    """Otherwise an instance that never groups its cutoff pass would keep parent rows for good."""
    data = app.serve()
    modes = {
        **(app.missing_grouped if missing_groups else {}),
        **(app.cutoff_grouped if cutoff_groups else {}),
    }
    instance = app.instance(missing_enabled=True, **modes)
    async with app.module.make_client(instance) as client:
        walks: WantedWalks = {"cutoff": WantedWalk([], complete=False, capped=True)}
        sets = await app.module.fetch_reconcile_sets(client, instance, walks=walks)

    parents = {(app.item_type, i) for i in app.parents(data, data.missing_ids)}
    expected = (parents if missing_groups else set()) if known else None
    assert sets.wanted_parents == expected


@pytest.mark.parametrize(
    ("app", "item", "item_id"),
    [
        pytest.param(
            _SONARR,
            MissingEpisode(
                episode_id=101,
                series_id=55,
                series_title="Show",
                episode_title="Special",
                season=0,
                episode=1,
                air_date_utc=_OLD,
            ),
            101,
            id="sonarr-specials",
        ),
        pytest.param(
            _SONARR,
            MissingEpisode(
                episode_id=102,
                series_id=None,
                series_title="Show",
                episode_title="Pilot",
                season=1,
                episode=1,
                air_date_utc=_OLD,
            ),
            102,
            id="sonarr-no-series",
        ),
        pytest.param(
            _LIDARR,
            MissingAlbum(
                album_id=301, artist_id=0, artist_name="Artist", title="First", release_date=_OLD
            ),
            301,
            id="lidarr-no-artist",
        ),
        pytest.param(
            _READARR,
            MissingBook(
                book_id=401, author_id=0, author_name="Author", title="First", release_date=_OLD
            ),
            401,
            id="readarr-no-author",
        ),
    ],
)
def test_an_item_with_no_parent_to_search_stays_per_item(
    app: _App, item: Any, item_id: int
) -> None:
    candidate = app.module.adapt_cutoff(item, app.instance(**app.cutoff_grouped))

    assert candidate.item_id == item_id
    assert candidate.group_key is None
    assert candidate.leaf_id is None
    assert candidate.search_payload["command"] == app.item_command


def _serve_cutoff_season(*air_dates: str) -> None:
    """Serve one Sonarr season as the cutoff list, with episode ids from 201."""
    records = [
        {
            "id": 200 + number,
            "seriesId": 55,
            "title": f"Episode {number}",
            "seasonNumber": 2,
            "episodeNumber": number,
            "airDateUtc": air_date,
            "series": {"id": 55, "title": "My Show"},
        }
        for number, air_date in enumerate(air_dates, start=1)
    ]
    respx.get(f"{_MOCK}/sonarr/api/v3/wanted/cutoff").mock(
        return_value=httpx.Response(
            200,
            json={"page": 1, "pageSize": 100, "totalRecords": len(records), "records": records},
        )
    )


@pytest.mark.asyncio()
@pytest.mark.parametrize(
    ("queued", "commands", "expected_rows"),
    [
        (
            [201],
            [{"name": "SeasonSearch", "seriesId": 55, "seasonNumber": 2}],
            [("searched", None)],
        ),
        ([201, 202], [], [("skipped", _QUEUED_REASON)]),
    ],
    ids=["one-queued", "all-queued"],
)
@respx.mock
async def test_a_season_is_skipped_only_when_every_episode_seen_is_queued(
    seeded_instances: None,
    queued: list[int],
    commands: list[dict[str, Any]],
    expected_rows: list[tuple[str, str | None]],
) -> None:
    _serve_cutoff_season(_OLD, _OLD)
    command = respx.post(f"{_MOCK}/sonarr/api/v3/command").mock(
        return_value=httpx.Response(201, json={"id": 1})
    )
    serve_download_queue([{"episodeId": episode_id} for episode_id in queued])

    await run_instance_search(_SONARR.instance(**_SONARR.cutoff_grouped), MASTER_KEY)

    assert [json.loads(call.request.content) for call in command.calls] == commands
    rows = await get_log_rows()
    assert [(r["action"], r["reason"]) for r in rows] == expected_rows
    assert {(r["item_id"], r["item_label"]) for r in rows} == {
        (-55002, "My Show - S02 (season-context)")
    }


@pytest.mark.asyncio()
@respx.mock
async def test_a_season_in_its_grace_window_starts_no_missing_retry(
    seeded_instances: None,
) -> None:
    _serve_cutoff_season((datetime.now(UTC) - timedelta(hours=1)).isoformat())

    assert await run_instance_search(_SONARR.instance(**_SONARR.cutoff_grouped), MASTER_KEY) == 0

    rows = await get_log_rows()
    assert [(r["item_id"], r["search_kind"], r["reason"]) for r in rows] == [
        (-55002, "cutoff", "post-release grace (24h)")
    ]
    assert await fetch_latest_missing_reason(1, -55002, "episode") is None
