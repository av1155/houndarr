"""A snapshot refresh uses the settings stored when its turn comes (issue #1041).

The refresh works through the instances one by one and waits for a running
cycle, so minutes can pass between listing them and refreshing one.  With the
settings read at the start, a search mode saved in between made the refresh
delete the cooldown the new mode had just written, and the same season was
searched again.
"""

from __future__ import annotations

import asyncio
import sqlite3
from collections.abc import Awaitable, Callable
from typing import Any

import httpx
import pytest
import pytest_asyncio
import respx

from houndarr.crypto import encrypt
from houndarr.database import get_db
from houndarr.engine.adapters.sonarr import _season_item_id
from houndarr.engine.search_loop import run_instance_search
from houndarr.engine.supervisor import Supervisor
from houndarr.services.instances import Instance, delete_instance, get_instance

from .conftest import _COMMAND_RESP, _EPISODE_RECORD, MASTER_KEY, RADARR_URL, SONARR_URL

_SONARR_ID = 2
_SEASON = _season_item_id(_EPISODE_RECORD["seriesId"], _EPISODE_RECORD["seasonNumber"])


@pytest_asyncio.fixture()
async def radarr_then_sonarr(db: None) -> None:
    """Seed two instances; the refresh reads them in id order."""
    key = encrypt("test-api-key", MASTER_KEY)
    async with get_db() as conn:
        await conn.executemany(
            "INSERT INTO instances (id, name, type, url, encrypted_api_key) VALUES (?, ?, ?, ?, ?)",
            [
                (1, "Radarr", "radarr", RADARR_URL, key),
                (_SONARR_ID, "Sonarr", "sonarr", SONARR_URL, key),
            ],
        )
        await conn.commit()


def _list(records: list[dict[str, Any]]) -> httpx.Response:
    return httpx.Response(
        200, json={"page": 1, "pageSize": 10, "totalRecords": len(records), "records": records}
    )


def _serve_sonarr() -> tuple[respx.Route, respx.Route]:
    """Serve one missing episode; return the missing list's route and the command route."""

    def missing(request: httpx.Request) -> httpx.Response:
        return _list([_EPISODE_RECORD] if request.url.params.get("page", "1") == "1" else [])

    wanted = respx.get(url__startswith=f"{SONARR_URL}/api/v3/wanted/missing")
    wanted.mock(side_effect=missing)
    respx.get(url__startswith=f"{SONARR_URL}/api/v3/wanted/cutoff").mock(return_value=_list([]))
    command = respx.post(f"{SONARR_URL}/api/v3/command")
    command.mock(return_value=httpx.Response(201, json=_COMMAND_RESP))
    return wanted, command


async def _sonarr() -> Instance:
    instance = await get_instance(_SONARR_ID, master_key=MASTER_KEY)
    assert instance is not None
    return instance


async def _save(column: str, value: object) -> None:
    async with get_db() as conn:
        await conn.execute(f"UPDATE instances SET {column} = ? WHERE id = ?", (value, _SONARR_ID))
        await conn.commit()


async def _search_by_season() -> None:
    await _save("sonarr_search_mode", "season_context")
    assert await run_instance_search(await _sonarr(), MASTER_KEY) == 1


async def _cooldown_ids() -> set[int]:
    async with get_db() as conn, conn.execute("SELECT item_id FROM cooldowns") as cur:
        return {int(row["item_id"]) for row in await cur.fetchall()}


async def _refresh_all(meanwhile: Callable[[], Awaitable[object]]) -> None:
    """Refresh every instance, awaiting *meanwhile* while Radarr is still being read."""
    reading, release = asyncio.Event(), asyncio.Event()

    async def slow(_request: httpx.Request) -> httpx.Response:
        reading.set()
        await release.wait()
        return _list([])

    respx.get(url__startswith=RADARR_URL).mock(side_effect=slow)
    supervisor = Supervisor(master_key=MASTER_KEY)
    refresh = asyncio.create_task(supervisor._refresh_all_snapshots_once())
    try:
        await asyncio.wait_for(reading.wait(), timeout=10)
        await meanwhile()
    finally:
        release.set()
        await asyncio.wait_for(refresh, timeout=10)


async def _prime(meanwhile: Callable[[], Awaitable[object]]) -> None:
    """Start Sonarr's task, awaiting *meanwhile* while its first refresh waits for the lock."""
    supervisor = Supervisor(master_key=MASTER_KEY)
    lock = supervisor._run_locks[_SONARR_ID] = asyncio.Lock()
    async with lock:
        assert await supervisor.start_instance_task(_SONARR_ID)
        (prime,) = supervisor._prime_tasks
        await asyncio.sleep(0)
        await meanwhile()
    await asyncio.wait_for(prime, timeout=10)
    await supervisor.stop_instance_task(_SONARR_ID)


_every_refresh = pytest.mark.parametrize("refresh", [_refresh_all, _prime], ids=["loop", "start"])


@pytest.mark.asyncio()
@_every_refresh
@respx.mock
async def test_a_mode_saved_before_its_turn_keeps_the_cooldown_it_wrote(
    radarr_then_sonarr: None, refresh: Callable[..., Awaitable[None]]
) -> None:
    _, command = _serve_sonarr()

    await refresh(_search_by_season)

    assert (await _sonarr()).snapshot.snapshot_refreshed_at, "the refresh has to have run"
    assert await _cooldown_ids() == {_SEASON}
    assert await run_instance_search(await _sonarr(), MASTER_KEY) == 0
    assert command.call_count == 1


@pytest.mark.asyncio()
@_every_refresh
@pytest.mark.parametrize(
    "change",
    [
        pytest.param(lambda: _save("enabled", 0), id="disabled"),
        pytest.param(lambda: delete_instance(_SONARR_ID), id="deleted"),
        pytest.param(lambda: _save("encrypted_api_key", "not-a-token"), id="unreadable-key"),
    ],
)
@respx.mock
async def test_an_instance_that_can_no_longer_be_searched_is_not_read(
    radarr_then_sonarr: None,
    refresh: Callable[..., Awaitable[None]],
    change: Callable[[], Awaitable[object]],
) -> None:
    wanted, _ = _serve_sonarr()

    await refresh(change)

    assert not wanted.called


@pytest.mark.asyncio()
@respx.mock
async def test_a_failed_settings_read_leaves_the_next_instance_its_refresh(
    radarr_then_sonarr: None, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    async def fail_for_radarr(instance_id: int, *, master_key: bytes) -> Instance | None:
        if instance_id != _SONARR_ID:
            raise sqlite3.OperationalError("database is locked")
        return await get_instance(instance_id, master_key=master_key)

    monkeypatch.setattr("houndarr.engine.supervisor.get_instance", fail_for_radarr)
    _serve_sonarr()

    await Supervisor(master_key=MASTER_KEY)._refresh_all_snapshots_once()

    assert (await _sonarr()).snapshot.snapshot_refreshed_at
    assert "could not read the settings of instance 1" in caplog.text
