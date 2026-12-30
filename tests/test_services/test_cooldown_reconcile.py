"""Cooldown reconciliation service tests.

Targets :func:`houndarr.services.cooldown_reconcile.reconcile_cooldowns`
and the invariant it is meant to enforce downstream: on every /api/status
envelope after the supervisor's snapshot refresh has run,
``eligible + gated + unreleased <= monitored_total`` per instance.
Stale cooldown rows are the only accumulator that can break the
inequality, so reconcile's job is to keep the cooldowns table a
projection of the *arr's live wanted / upgrade-pool state.
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncGenerator
from datetime import UTC, datetime

import pytest
import pytest_asyncio

from houndarr.clients.base import ReconcileSets
from houndarr.database import get_db
from houndarr.services.cooldown_reconcile import reconcile_cooldowns

_ENC_KEY = "gAAAAABlX_fake_fernet_value_long_enough_to_pass_validation=="


@pytest_asyncio.fixture()
async def seeded_instance(db: None) -> AsyncGenerator[None]:
    """Seed one instance row so cooldowns FKs resolve."""
    async with get_db() as conn:
        await conn.execute(
            "INSERT INTO instances (id, name, type, url, encrypted_api_key) VALUES (?, ?, ?, ?, ?)",
            (1, "Sonarr Test", "sonarr", "http://sonarr:8989", _ENC_KEY),
        )
        await conn.commit()
    yield


async def _seed_cooldown(
    instance_id: int,
    item_id: int,
    item_type: str,
    search_kind: str = "missing",
) -> None:
    now = datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%S.000000Z")
    async with get_db() as conn:
        await conn.execute(
            "INSERT INTO cooldowns"
            " (instance_id, item_id, item_type, search_kind, searched_at)"
            " VALUES (?, ?, ?, ?, ?)",
            (instance_id, item_id, item_type, search_kind, now),
        )
        await conn.commit()


async def _count_cooldowns(instance_id: int) -> int:
    async with get_db() as conn:
        async with conn.execute(
            "SELECT COUNT(*) FROM cooldowns WHERE instance_id = ?",
            (instance_id,),
        ) as cur:
            row = await cur.fetchone()
    return int(row[0]) if row else 0


@pytest.mark.asyncio()
async def test_empty_sets_skip_delete(seeded_instance: None) -> None:
    """An empty ReconcileSets is a hard skip: never wipe the table."""
    await _seed_cooldown(1, 100, "episode", "missing")
    await _seed_cooldown(1, 200, "episode", "cutoff")
    removed = await reconcile_cooldowns(1, ReconcileSets.empty())
    assert removed == 0
    assert await _count_cooldowns(1) == 2


@pytest.mark.asyncio()
async def test_a_pass_not_read_in_full_keeps_its_rows(seeded_instance: None) -> None:
    """A ``None`` pass keeps every row; the other passes still reconcile."""
    await _seed_cooldown(1, 100, "episode", "missing")
    await _seed_cooldown(1, 200, "episode", "cutoff")
    await _seed_cooldown(1, 300, "episode", "cutoff")
    sets = ReconcileSets(missing=None, cutoff=frozenset({("episode", 200)}), upgrade=frozenset())
    assert sets.incomplete() == ("missing",)
    removed = await reconcile_cooldowns(1, sets)
    assert removed == 1
    async with get_db() as conn:
        async with conn.execute("SELECT item_id FROM cooldowns ORDER BY item_id") as cur:
            assert [row["item_id"] for row in await cur.fetchall()] == [100, 200]


@pytest.mark.asyncio()
async def test_passes_read_in_full_still_reconcile_beside_a_missing_one(
    seeded_instance: None,
) -> None:
    """An empty pass read in full is authoritative even when another pass is ``None``."""
    await _seed_cooldown(1, 100, "episode", "missing")
    await _seed_cooldown(1, 200, "episode", "cutoff")
    sets = ReconcileSets(missing=None, cutoff=frozenset(), upgrade=frozenset())
    assert not sets.is_empty()
    assert ReconcileSets(missing=None, cutoff=None, upgrade=None).is_empty() is False
    assert ReconcileSets.empty().is_empty()
    assert await reconcile_cooldowns(1, sets) == 1
    async with get_db() as conn:
        async with conn.execute("SELECT item_id FROM cooldowns") as cur:
            assert [row["item_id"] for row in await cur.fetchall()] == [100]


@pytest.mark.asyncio()
async def test_keeps_matching_rows(seeded_instance: None) -> None:
    """Rows whose (item_type, item_id) is in the matching set stay."""
    await _seed_cooldown(1, 100, "episode", "missing")
    await _seed_cooldown(1, 200, "episode", "cutoff")
    sets = ReconcileSets(
        missing=frozenset({("episode", 100)}),
        cutoff=frozenset({("episode", 200)}),
        upgrade=frozenset(),
    )
    removed = await reconcile_cooldowns(1, sets)
    assert removed == 0
    assert await _count_cooldowns(1) == 2


@pytest.mark.asyncio()
async def test_deletes_orphan_rows(seeded_instance: None) -> None:
    """Rows not in the matching set get deleted."""
    await _seed_cooldown(1, 100, "episode", "missing")  # orphan
    await _seed_cooldown(1, 101, "episode", "missing")  # keeper
    await _seed_cooldown(1, 200, "episode", "cutoff")  # orphan
    sets = ReconcileSets(
        missing=frozenset({("episode", 101)}),
        cutoff=frozenset(),
        upgrade=frozenset(),
    )
    removed = await reconcile_cooldowns(1, sets)
    assert removed == 2
    assert await _count_cooldowns(1) == 1


@pytest.mark.asyncio()
async def test_search_kind_scoped_to_pass(seeded_instance: None) -> None:
    """A row tagged 'missing' matches the missing set even if the cutoff
    set contains the same (item_type, item_id)."""
    await _seed_cooldown(1, 100, "episode", "missing")
    sets = ReconcileSets(
        missing=frozenset(),  # empty: 100 is orphaned from missing
        cutoff=frozenset({("episode", 100)}),  # present here but wrong kind
        upgrade=frozenset(),
    )
    removed = await reconcile_cooldowns(1, sets)
    assert removed == 1
    assert await _count_cooldowns(1) == 0


@pytest.mark.asyncio()
async def test_context_synth_id_kept(seeded_instance: None) -> None:
    """Season-context synthetic negative id survives reconcile when the
    adapter unions it into the pass set."""
    synth = -1234  # -(series_id * 1000 + season_number) for (1, 234)
    await _seed_cooldown(1, synth, "episode", "missing")
    sets = ReconcileSets(
        missing=frozenset({("episode", synth)}),
        cutoff=frozenset(),
        upgrade=frozenset(),
    )
    removed = await reconcile_cooldowns(1, sets)
    assert removed == 0
    assert await _count_cooldowns(1) == 1


@pytest.mark.asyncio()
@pytest.mark.parametrize(
    ("item_id", "search_kind", "wanted_parents", "kept"),
    [
        pytest.param(-1001, "missing", {("episode", -1001)}, True, id="missing-row"),
        pytest.param(-1001, "cutoff", {("episode", -1001)}, True, id="cutoff-row"),
        pytest.param(-1001, "missing", {("episode", -1002)}, False, id="another-parent"),
        pytest.param(-1001, "missing", {("album", -1001)}, False, id="another-type"),
        pytest.param(-1001, "upgrade", {("episode", -1001)}, False, id="upgrade-row"),
        pytest.param(-1001, "missing", None, True, id="parents-not-known"),
        pytest.param(100, "missing", None, False, id="an-item-is-never-shared"),
        pytest.param(-1001, "upgrade", None, False, id="upgrade-row-parents-not-known"),
    ],
)
async def test_a_wanted_pass_keeps_the_row_of_a_parent_the_other_one_still_lists(
    seeded_instance: None,
    item_id: int,
    search_kind: str,
    wanted_parents: set[tuple[str, int]] | None,
    kept: bool,
) -> None:
    """Passes that group share one row per parent; items and the upgrade pass do not."""
    await _seed_cooldown(1, item_id, "episode", search_kind)
    sets = ReconcileSets(
        missing=frozenset({("episode", 1)}),
        cutoff=frozenset({("episode", 2)}),
        upgrade=frozenset({("episode", 3)}),
        wanted_parents=None if wanted_parents is None else frozenset(wanted_parents),
    )
    assert await reconcile_cooldowns(1, sets) == (0 if kept else 1)
    assert await _count_cooldowns(1) == (1 if kept else 0)


@pytest.mark.asyncio()
@pytest.mark.parametrize("search_kind", ["missing", "cutoff"])
@pytest.mark.parametrize(
    ("item_id", "upgrade", "upgrade_enabled", "kind_after"),
    [
        pytest.param(100, {("episode", 100)}, True, "upgrade", id="item-in-the-pool"),
        pytest.param(-1001, {("episode", -1001)}, True, "upgrade", id="parent-in-the-pool"),
        pytest.param(100, None, True, "upgrade", id="pool-not-read-in-full"),
        pytest.param(100, {("episode", 101)}, True, None, id="another-item"),
        pytest.param(100, {("movie", 100)}, True, None, id="another-type"),
        pytest.param(100, {("episode", 100)}, False, None, id="upgrade-search-off"),
    ],
)
async def test_a_finished_item_moves_to_the_upgrade_cooldown_with_its_date(
    seeded_instance: None,
    search_kind: str,
    item_id: int,
    upgrade: set[tuple[str, int]] | None,
    upgrade_enabled: bool,
    kind_after: str | None,
) -> None:
    await _seed_cooldown(1, item_id, "episode", search_kind)
    query = "SELECT search_kind, searched_at FROM cooldowns"
    async with get_db() as conn, conn.execute(query) as cur:
        before = await cur.fetchone()
    sets = ReconcileSets(
        missing=frozenset({("episode", 1)}),
        cutoff=frozenset({("episode", 2)}),
        upgrade=None if upgrade is None else frozenset(upgrade),
    )

    removed = await reconcile_cooldowns(1, sets, upgrade_enabled=upgrade_enabled)

    assert removed == (0 if kind_after else 1)
    async with get_db() as conn, conn.execute(query) as cur:
        after = await cur.fetchone()
    assert before is not None
    expected = (kind_after, before["searched_at"]) if kind_after else None
    assert (tuple(after) if after else None) == expected


@pytest.mark.asyncio()
async def test_an_item_still_on_its_list_keeps_its_kind_while_in_the_upgrade_pool(
    seeded_instance: None,
) -> None:
    """A season can hold missing episodes and finished ones at once."""
    await _seed_cooldown(1, -1001, "episode", "missing")
    await _seed_cooldown(1, -1002, "episode", "missing")
    season_1, season_2 = ("episode", -1001), ("episode", -1002)
    sets = ReconcileSets(
        missing=frozenset({season_1}),
        cutoff=frozenset(),
        upgrade=frozenset({season_1, season_2}),
        wanted_parents=frozenset({season_1, season_2}),
    )
    assert await reconcile_cooldowns(1, sets) == 0
    async with get_db() as conn, conn.execute("SELECT search_kind FROM cooldowns") as cur:
        assert {row["search_kind"] for row in await cur.fetchall()} == {"missing"}


@pytest.mark.asyncio()
async def test_upgrade_cooldowns_wait_for_the_pass_to_be_switched_on_again(
    seeded_instance: None,
) -> None:
    """Off, no upgrade list is read, so only an item that is wanted again loses its row."""
    for item_id in (300, 301, 302):
        await _seed_cooldown(1, item_id, "episode", "upgrade")
    await _seed_cooldown(1, 303, "episode", "missing")
    sets = ReconcileSets(
        missing=frozenset({("episode", 301)}),
        cutoff=frozenset({("episode", 302)}),
        upgrade=frozenset(),
    )

    removed = await reconcile_cooldowns(1, sets, upgrade_enabled=False)

    assert removed == 3
    async with get_db() as conn, conn.execute("SELECT item_id FROM cooldowns") as cur:
        assert [int(r["item_id"]) for r in await cur.fetchall()] == [300]


@pytest.mark.asyncio()
async def test_batched_move_and_delete_log_one_line(
    seeded_instance: None, caplog: pytest.LogCaptureFixture
) -> None:
    async with get_db() as conn:
        await conn.executemany(
            "INSERT INTO cooldowns (instance_id, item_id, item_type, search_kind, searched_at)"
            " VALUES (1, ?, 'episode', 'missing', '2026-01-01T00:00:00.000000Z')",
            [(i,) for i in range(1, 1202)],
        )
        await conn.commit()
    sets = ReconcileSets(
        missing=frozenset(),
        cutoff=frozenset(),
        upgrade=frozenset(("episode", i) for i in range(1, 601)),
    )

    with caplog.at_level("INFO", logger="houndarr.services.cooldown_reconcile"):
        assert await reconcile_cooldowns(1, sets) == 601

    async with get_db() as conn:
        async with conn.execute(
            "SELECT search_kind, COUNT(*), MIN(item_id), MAX(item_id) FROM cooldowns"
            " GROUP BY search_kind"
        ) as cur:
            assert [tuple(row) for row in await cur.fetchall()] == [("upgrade", 600, 1, 600)]
    assert [record.getMessage() for record in caplog.records] == [
        "reconciled cooldowns for instance 1: removed 601 stale row(s) and moved 600 to the"
        " upgrade cooldown out of 1201 total"
    ]


@pytest.mark.asyncio()
async def test_batched_delete_many_rows(seeded_instance: None) -> None:
    """Deleting more than the batch size (500) still succeeds."""
    # Seed 600 orphan rows.
    tasks = [_seed_cooldown(1, i, "episode", "missing") for i in range(1, 601)]
    await asyncio.gather(*tasks)
    sets = ReconcileSets(
        missing=frozenset(),
        cutoff=frozenset(),
        upgrade=frozenset(),
    )
    # Empty sets skip delete entirely, so use a keeper to bypass the
    # is_empty sentinel path while still orphaning all seeded rows.
    sets = ReconcileSets(
        missing=frozenset({("episode", 10_000)}),
        cutoff=frozenset(),
        upgrade=frozenset(),
    )
    removed = await reconcile_cooldowns(1, sets)
    assert removed == 600
    assert await _count_cooldowns(1) == 0
