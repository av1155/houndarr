"""The upgrade pass waits after a missing or cutoff search too (issue #1040).

A search that works moves its item off the wanted list and into the upgrade
pool.  The snapshot refresh used to delete the item's cooldown with it, so the
upgrade pass sent the same search again right after the import.  The refresh
now moves the cooldown to the upgrade pass and keeps its date.  Only that pass
waits on a moved cooldown: a season, artist or author stays in the upgrade pool
while a new item under it is missing, and that item must not wait.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

import pytest
import respx

from houndarr.database import get_db
from houndarr.engine.adapters.lidarr import _artist_item_id
from houndarr.engine.adapters.readarr import _author_item_id
from houndarr.engine.adapters.sonarr import _season_item_id
from houndarr.engine.search_loop import run_instance_search
from houndarr.engine.supervisor import Supervisor
from houndarr.repositories.search_log import delete_all_logs
from houndarr.services.instances import (
    Instance,
    InstanceType,
    LidarrSearchMode,
    ReadarrSearchMode,
    SonarrSearchMode,
    WhisparrV2SearchMode,
)
from houndarr.services.metrics import gather_cooldown_data
from tests.mock_arr.server import SeedConfig, create_app
from tests.mock_arr.store import AppData

from .conftest import MASTER_KEY, get_log_rows, make_instance

_MOCK = "http://mock-arr"

# Two parents of three items each, or six movies.
_TINY = SeedConfig(
    sonarr_series=2,
    sonarr_episodes_per_series=3,
    radarr_movies=6,
    lidarr_artists=2,
    lidarr_albums_per_artist=3,
    readarr_authors=2,
    readarr_books_per_author=3,
    whisparr_v2_series=2,
    whisparr_v2_episodes_per_series=3,
    whisparr_v3_movies=6,
)


def _leaf_id(leaf: dict[str, Any]) -> int:
    return int(leaf["id"])


def _season_id(leaf: dict[str, Any]) -> int:
    return _season_item_id(leaf["seriesId"], leaf["seasonNumber"])


@dataclass(frozen=True, slots=True)
class _Case:
    """One app and search mode, with the id its cooldowns are stored under."""

    itype: InstanceType
    instance_id: int
    modes: dict[str, Any] = field(default_factory=dict)
    cooldown_id: Callable[[dict[str, Any]], int] = _leaf_id

    def serve(self) -> AppData:
        """Serve the mock with every item finished."""
        mock = create_app(_TINY)
        respx.route(host="mock-arr").mock(side_effect=respx.ASGIHandler(mock))
        data: AppData = getattr(mock.state.mock_state, self.itype.value)
        data.missing_ids.clear()
        data.cutoff_ids.clear()
        return data

    def instance(self, *passes: str) -> Instance:
        return make_instance(
            instance_id=self.instance_id,
            itype=self.itype,
            url=f"{_MOCK}/{self.itype.value}",
            missing_enabled="missing" in passes,
            batch_size=100,
            hourly_cap=0,
            cutoff_enabled="cutoff" in passes,
            cutoff_batch_size=100,
            cutoff_hourly_cap=0,
            upgrade_enabled="upgrade" in passes,
            upgrade_batch_size=5,
            upgrade_hourly_cap=0,
            **self.modes,
        )

    def cooldown_ids(self, leaves: list[dict[str, Any]]) -> set[int]:
        return {self.cooldown_id(leaf) for leaf in leaves}


_SONARR_SEASON = _Case(
    InstanceType.sonarr,
    1,
    modes={
        "sonarr_search_mode": SonarrSearchMode.season_context,
        "cutoff_sonarr_search_mode": SonarrSearchMode.season_context,
        "upgrade_sonarr_search_mode": SonarrSearchMode.season_context,
    },
    cooldown_id=_season_id,
)
_RADARR = _Case(InstanceType.radarr, 2)

_PER_ITEM = {
    "sonarr": _Case(InstanceType.sonarr, 1),
    "radarr": _RADARR,
    "lidarr": _Case(InstanceType.lidarr, 3),
    "readarr": _Case(InstanceType.readarr, 4),
    "whisparr-v2": _Case(InstanceType.whisparr_v2, 5),
    "whisparr-v3": _Case(InstanceType.whisparr_v3, 6),
}
_GROUPED_IN_EVERY_PASS = {
    "sonarr-season": _SONARR_SEASON,
    "lidarr-artist": _Case(
        InstanceType.lidarr,
        3,
        modes={
            "lidarr_search_mode": LidarrSearchMode.artist_context,
            "cutoff_lidarr_search_mode": LidarrSearchMode.artist_context,
            "upgrade_lidarr_search_mode": LidarrSearchMode.artist_context,
        },
        cooldown_id=lambda leaf: _artist_item_id(leaf["artistId"]),
    ),
    "readarr-author": _Case(
        InstanceType.readarr,
        4,
        modes={
            "readarr_search_mode": ReadarrSearchMode.author_context,
            "cutoff_readarr_search_mode": ReadarrSearchMode.author_context,
            "upgrade_readarr_search_mode": ReadarrSearchMode.author_context,
        },
        cooldown_id=lambda leaf: _author_item_id(leaf["authorId"]),
    ),
}
_GROUPED = {
    **_GROUPED_IN_EVERY_PASS,
    # Whisparr v2 has no cutoff search mode, so its cutoff pass never groups.
    "whisparr-v2-season": _Case(
        InstanceType.whisparr_v2,
        5,
        modes={
            "whisparr_v2_search_mode": WhisparrV2SearchMode.season_context,
            "upgrade_whisparr_v2_search_mode": WhisparrV2SearchMode.season_context,
        },
        cooldown_id=_season_id,
    ),
}


def _params(cases: dict[str, _Case]) -> list[Any]:
    return [pytest.param(case, id=name) for name, case in cases.items()]


async def _cooldowns() -> dict[int, tuple[str, str]]:
    """Return ``{item_id: (search_kind, searched_at)}``."""
    async with (
        get_db() as conn,
        conn.execute("SELECT item_id, search_kind, searched_at FROM cooldowns") as cur,
    ):
        return {
            int(row["item_id"]): (str(row["search_kind"]), str(row["searched_at"]))
            for row in await cur.fetchall()
        }


async def _refresh(instance: Instance) -> None:
    await Supervisor(master_key=MASTER_KEY)._refresh_one_snapshot(instance)


async def _searched(instance: Instance) -> list[tuple[str, int]]:
    """Run one cycle and return the ``(pass, item_id)`` of each search it sent."""
    before = len(await get_log_rows())
    await run_instance_search(instance, MASTER_KEY)
    return [
        (str(row["search_kind"]), int(row["item_id"]))
        for row in (await get_log_rows())[before:]
        if row["action"] == "searched"
    ]


async def _finish(case: _Case, data: AppData, leaf: dict[str, Any], *passes: str) -> Instance:
    """Search *leaf* as missing, import it and refresh, leaving its cooldown moved.

    Returns the instance with *passes* on.
    """
    data.missing_ids.add(leaf["id"])
    assert await _searched(case.instance("missing")) == [("missing", case.cooldown_id(leaf))]
    data.missing_ids.clear()
    instance = case.instance(*passes)
    await _refresh(instance)
    assert (await _cooldowns())[case.cooldown_id(leaf)][0] == "upgrade"
    return instance


@pytest.mark.asyncio()
@pytest.mark.parametrize(
    ("kind", "case"),
    [
        *(pytest.param("missing", c, id=f"missing-{n}") for n, c in (_PER_ITEM | _GROUPED).items()),
        *(
            pytest.param("cutoff", c, id=f"cutoff-{n}")
            for n, c in (_PER_ITEM | _GROUPED_IN_EVERY_PASS).items()
        ),
    ],
)
@respx.mock
async def test_the_upgrade_pass_waits_after_the_search_that_finished_an_item(
    seeded_instances: None, kind: str, case: _Case
) -> None:
    data = case.serve()
    done, untouched = data.leaves[:3], data.leaves[3:]
    wanted = data.missing_ids if kind == "missing" else data.cutoff_ids
    wanted |= {leaf["id"] for leaf in done}
    ids = case.cooldown_ids(done)
    assert set(await _searched(case.instance(kind))) == {(kind, i) for i in ids}
    searched = await _cooldowns()

    wanted.clear()
    instance = case.instance("missing", "cutoff", "upgrade")
    await _refresh(instance)

    assert await _cooldowns() == {i: ("upgrade", searched[i][1]) for i in ids}
    assert set(await _searched(instance)) == {
        ("upgrade", i) for i in case.cooldown_ids(untouched)
    }, "an item that was never searched gets its first upgrade search"
    skipped = [r for r in await get_log_rows() if r["action"] == "skipped"]
    assert {(r["item_id"], r["reason"]) for r in skipped} == {
        (i, "on upgrade cooldown (90d)") for i in ids
    }


@pytest.mark.asyncio()
@pytest.mark.parametrize("case", _params(_GROUPED))
@respx.mock
async def test_a_new_missing_item_under_a_finished_parent_does_not_wait(
    seeded_instances: None, case: _Case
) -> None:
    data = case.serve()
    first, second = data.leaves[:2]
    parent = case.cooldown_id(first)
    instance = await _finish(case, data, first, "missing", "upgrade")

    data.missing_ids.add(second["id"])
    await _refresh(instance)

    assert ("missing", parent) in await _searched(instance)
    assert (await _cooldowns())[parent][0] == "missing"
    assert await _searched(instance) == [], "its own search holds it back again"


@pytest.mark.asyncio()
@pytest.mark.parametrize("case", _params(_GROUPED_IN_EVERY_PASS))
@respx.mock
async def test_an_item_that_falls_below_cutoff_under_a_finished_parent_does_not_wait(
    seeded_instances: None, case: _Case
) -> None:
    data = case.serve()
    first, second = data.leaves[:2]
    instance = await _finish(case, data, first, "cutoff", "upgrade")

    data.cutoff_ids.add(second["id"])

    assert ("cutoff", case.cooldown_id(first)) in await _searched(instance)


@pytest.mark.asyncio()
@pytest.mark.parametrize("case", _params(_GROUPED))
@respx.mock
async def test_a_real_upgrade_search_still_holds_back_the_missing_pass(
    seeded_instances: None, case: _Case
) -> None:
    data = case.serve()
    parent = case.cooldown_id(data.leaves[0])
    instance = case.instance("missing", "upgrade")
    assert ("upgrade", parent) in await _searched(instance)

    data.missing_ids.add(data.leaves[0]["id"])
    await _refresh(instance)

    assert await _searched(instance) == []
    rows = await get_log_rows()
    assert (parent, "missing", "on cooldown (7d)") in {
        (r["item_id"], r["search_kind"], r["reason"]) for r in rows
    }


@pytest.mark.asyncio()
@respx.mock
async def test_a_new_missing_item_does_not_wait_once_the_log_rows_are_gone(
    seeded_instances: None,
) -> None:
    """With the 14-day default cooldown and a log kept for seven, a weekly episode would be late."""
    data = _SONARR_SEASON.serve()
    first, second = data.leaves[:2]
    instance = await _finish(_SONARR_SEASON, data, first, "missing", "upgrade")
    await delete_all_logs()

    data.missing_ids.add(second["id"])

    assert ("missing", _season_id(first)) in await _searched(instance)


@pytest.mark.asyncio()
@pytest.mark.parametrize("case", _params(_PER_ITEM))
@respx.mock
async def test_an_item_that_loses_its_file_is_searched_at_once(
    seeded_instances: None, case: _Case
) -> None:
    data = case.serve()
    item = data.leaves[0]
    instance = await _finish(case, data, item, "missing", "upgrade")

    data.missing_ids.add(item["id"])

    assert ("missing", item["id"]) in await _searched(instance)


@pytest.mark.asyncio()
@pytest.mark.parametrize("case", _params(_PER_ITEM | _GROUPED))
@respx.mock
async def test_a_finished_item_loses_its_cooldown_with_upgrade_search_off(
    seeded_instances: None, case: _Case
) -> None:
    data = case.serve()
    done, other = data.leaves[0], data.leaves[3]
    data.missing_ids |= {done["id"], other["id"]}
    instance = case.instance("missing", "cutoff")
    await _searched(instance)

    data.missing_ids.discard(done["id"])
    await _refresh(instance)

    assert set(await _cooldowns()) == {case.cooldown_id(other)}


@pytest.mark.asyncio()
@respx.mock
async def test_the_last_finished_item_loses_its_cooldown_too_on_whisparr_v3(
    seeded_instances: None,
) -> None:
    """Its library read fills the upgrade set with the pass off, so the refresh is not empty.

    For the other apps nothing wanted and no upgrade pass reads like a failed
    fetch, which keeps every cooldown.
    """
    case = _PER_ITEM["whisparr-v3"]
    data = case.serve()
    data.missing_ids.add(data.leaves[0]["id"])
    instance = case.instance("missing", "cutoff")
    await _searched(instance)
    assert await _cooldowns()

    data.missing_ids.clear()
    await _refresh(instance)

    assert await _cooldowns() == {}


@pytest.mark.asyncio()
@respx.mock
async def test_the_dashboard_counts_a_finished_item_as_an_upgrade_cooldown(
    seeded_instances: None,
) -> None:
    data = _RADARR.serve()
    await _finish(_RADARR, data, data.leaves[0], "missing", "upgrade")

    async with get_db() as conn:
        await conn.execute("UPDATE instances SET upgrade_enabled = 1 WHERE id = 2")
        async with conn.execute("SELECT * FROM instances WHERE id = 2") as cur:
            rows = list(await cur.fetchall())
        counts = (await gather_cooldown_data(conn, rows))[2]

    assert counts["cooldown_breakdown"] == {"missing": 0, "cutoff": 0, "upgrade": 1}
    assert [row["last_search_kind"] for row in counts["unlocking_next"]] == ["upgrade"]
