"""Upgrade search on app versions whose episode list names no files (issue #1085).

Sonarr before 4.0.9.2421 and Whisparr v2 before 2.1.0.105 ignore
``includeEpisodeFile`` and ``includeSeries``.  Every file then read as below
its cutoff, so the pass never found anything, and the same answers name no
series tags, so an excluded series must not slip through as untagged.
"""

from __future__ import annotations

from collections.abc import Collection
from dataclasses import dataclass, replace
from typing import Any

import httpx
import pytest
import respx

from houndarr.database import get_db
from houndarr.engine.adapters import get_adapter
from houndarr.services.instances import Instance, InstanceType, SearchOrder, TagFilterPolicy

from .conftest import get_log_rows, make_instance, run_upgrade_cycle, sync_instance_row

_INSTANCE_IDS = {InstanceType.sonarr: 1, InstanceType.whisparr_v2: 5}

_each_app = pytest.mark.parametrize("itype", list(_INSTANCE_IDS), ids=lambda t: t.value)

_KEEP = 7


@dataclass(frozen=True, slots=True)
class _Routes:
    episodes: respx.Route
    files: respx.Route


def _serve(
    series_ids: Collection[int], *, tagged: Collection[int] = (), below_cutoff: Collection[int] = ()
) -> _Routes:
    """Answer like an older build: series *n* has the one episode ``n * 10`` in file ``n * 100``."""
    base = "http://older/api/v3"
    respx.get(f"{base}/tag").respond(json=[{"id": _KEEP, "label": "keep"}])
    respx.get(f"{base}/series").respond(
        json=[
            {
                "id": n,
                "title": f"Show {n}",
                "monitored": True,
                "tags": [_KEEP] if n in tagged else [],
            }
            for n in series_ids
        ]
    )

    def _episodes(request: httpx.Request) -> httpx.Response:
        n = int(request.url.params["seriesId"])
        episode: dict[str, Any] = {
            "id": n * 10,
            "seriesId": n,
            "title": "Pilot",
            "seasonNumber": 1,
            "episodeNumber": 1,
            "monitored": True,
            "hasFile": True,
            "episodeFileId": n * 100,
        }
        absent = {**episode, "id": n * 10 + 1, "hasFile": False, "episodeFileId": 0}
        return httpx.Response(200, json=[episode, absent])

    def _files(request: httpx.Request) -> httpx.Response:
        n = int(request.url.params["seriesId"])
        file = {"id": n * 100, "seriesId": n, "qualityCutoffNotMet": n in below_cutoff}
        return httpx.Response(200, json=[file])

    respx.post(f"{base}/command").respond(json={"id": 1})
    return _Routes(
        episodes=respx.get(f"{base}/episode").mock(side_effect=_episodes),
        files=respx.get(f"{base}/episodefile").mock(side_effect=_files),
    )


async def _start(itype: InstanceType, **overrides: Any) -> Instance:
    settings: dict[str, Any] = {
        "instance_id": _INSTANCE_IDS[itype],
        "itype": itype,
        "url": "http://older",
        "missing_enabled": False,
        "upgrade_enabled": True,
        "upgrade_batch_size": 5,
        "upgrade_hourly_cap": 0,
        "search_order": SearchOrder.chronological,
    }
    instance = make_instance(**{**settings, **overrides})
    await sync_instance_row(instance)
    return instance


async def _searched() -> list[tuple[int, str]]:
    rows = [r for r in await get_log_rows() if r["action"] == "searched"]
    return [(int(r["item_id"]), str(r["item_label"])) for r in rows]


@pytest.mark.asyncio()
@_each_app
@respx.mock
async def test_files_come_from_the_file_list(seeded_instances: None, itype: InstanceType) -> None:
    routes = _serve([1, 2, 3], below_cutoff={2})
    instance = await _start(itype)

    assert await run_upgrade_cycle(instance) == 2

    searched = await _searched()
    assert [item_id for item_id, _ in searched] == [10, 30]
    assert all(label.startswith("Show ") for _, label in searched)
    assert routes.files.call_count == 3


@pytest.mark.asyncio()
@pytest.mark.parametrize(
    ("policy", "searched"),
    [
        pytest.param(TagFilterPolicy(exclude=("keep",)), [10, 30], id="exclude"),
        pytest.param(TagFilterPolicy(upgrade_exclude=("keep",)), [10, 30], id="upgrade-exclude"),
        pytest.param(TagFilterPolicy(include=("keep",)), [20], id="include"),
    ],
)
@_each_app
@respx.mock
async def test_tag_filters_hold(
    seeded_instances: None, itype: InstanceType, policy: TagFilterPolicy, searched: list[int]
) -> None:
    _serve([1, 2, 3], tagged={2})
    instance = replace(await _start(itype), tag_filter=policy)

    await run_upgrade_cycle(instance)

    assert [item_id for item_id, _ in await _searched()] == searched


@pytest.mark.asyncio()
@_each_app
@respx.mock
async def test_an_unread_file_list_skips_the_series_and_keeps_its_cooldown(
    seeded_instances: None, itype: InstanceType, caplog: pytest.LogCaptureFixture
) -> None:
    routes = _serve([1, 2])
    routes.files.mock(
        side_effect=lambda request: (
            httpx.Response(500)
            if request.url.params["seriesId"] == "1"
            else httpx.Response(200, json=[{"id": 200, "qualityCutoffNotMet": False}])
        )
    )
    instance = await _start(itype)

    assert await run_upgrade_cycle(instance) == 1
    assert [item_id for item_id, _ in await _searched()] == [20]
    assert "failed to fetch episodes for series 1" in caplog.text

    for kind in ("missing", "cutoff"):
        respx.get(f"http://older/api/v3/wanted/{kind}").respond(
            json={"page": 1, "pageSize": 1, "totalRecords": 0, "records": []}
        )
    adapter = get_adapter(itype)
    async with adapter.make_client(instance) as client:
        sets = await adapter.fetch_reconcile_sets(client, instance)
    assert sets.upgrade is None


@pytest.mark.asyncio()
@_each_app
@respx.mock
async def test_no_file_list_is_read_when_the_episodes_name_their_files(
    seeded_instances: None, itype: InstanceType
) -> None:
    routes = _serve([1])
    routes.episodes.respond(
        json=[
            {
                "id": 10,
                "seriesId": 1,
                "seasonNumber": 1,
                "monitored": True,
                "hasFile": True,
                "episodeFileId": 100,
                "episodeFile": {"id": 100, "qualityCutoffNotMet": False},
            },
            {"id": 11, "seriesId": 1, "seasonNumber": 1, "monitored": True, "hasFile": False},
            # Not searched, so its file is not worth a request.
            {"id": 12, "seriesId": 1, "seasonNumber": 1, "monitored": False, "hasFile": True},
        ]
    )
    instance = await _start(itype)

    assert await run_upgrade_cycle(instance) == 1
    assert routes.files.call_count == 0


@pytest.mark.asyncio()
@respx.mock
async def test_a_season_numbered_by_year_has_a_cooldown_of_its_own(seeded_instances: None) -> None:
    """Season 2003 of series 1 and season 3 of series 3 used to share an id."""
    seasons = {1: 2003, 3: 3}

    def _episodes(request: httpx.Request) -> httpx.Response:
        n = int(request.url.params["seriesId"])
        file = {"id": n * 100, "qualityCutoffNotMet": False}
        episode = {"id": n * 10, "seriesId": n, "seasonNumber": seasons[n], "episodeNumber": 1}
        return httpx.Response(
            200, json=[{**episode, "monitored": True, "hasFile": True, "episodeFile": file}]
        )

    routes = _serve([1, 3])
    routes.episodes.mock(side_effect=_episodes)
    instance = await _start(InstanceType.sonarr, upgrade_sonarr_search_mode="season_context")

    assert await run_upgrade_cycle(instance) == 2

    async with get_db() as conn, conn.execute("SELECT item_id FROM cooldowns") as cur:
        stored = {int(row["item_id"]) for row in await cur.fetchall()}
    assert len(stored) == 2
    assert -3003 in stored, "ids of ordinary seasons stay as they were"
    assert await run_upgrade_cycle(instance) == 0
