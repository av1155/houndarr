"""Chronological walk probe (#954).

Drives Chronological cycles against the in-process mock and reports, per
cycle, which wanted items were searched, how many were new, and the
stored page offset.  The settings are the ones where the walk used to
stall: Cooldown 0, and a cooldown that ends before the walk leaves a page.
A long cooldown and Random order run as controls.

The walk order comes from the engine's own client and adapter reading the
list at the engine's page size, so a position is where the engine sees the
item.  For an item-level walk the prediction is the list read in order,
``batch`` items a cycle, wrapping at the end of the list; the stored offset
is the page holding the next unsearched position (the page after the last
one when a lap ends exactly on a cycle).

Run:

    .venv/bin/python -m tests.mock_arr.probe_chronological_walk [--json PATH]

``--json`` writes every scenario's per-cycle ids and offsets, so a run on
main and a run on a branch can be compared.
"""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import json
import math
import os
import random
import socket
import tempfile
import threading
import time
from collections.abc import AsyncIterator
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime, timedelta
from typing import Any
from unittest.mock import patch

import httpx
import uvicorn
from cryptography.fernet import Fernet

import houndarr.engine.search_loop as _search_loop
from houndarr.crypto import encrypt
from houndarr.database import close_all_pools, get_db, init_db, set_db_path
from houndarr.engine.adapters import get_adapter
from houndarr.engine.search_loop import run_instance_search
from houndarr.services.instances import (
    CutoffPolicy,
    Instance,
    InstanceCore,
    InstanceTimestamps,
    InstanceType,
    MissingPolicy,
    RuntimeSnapshot,
    SchedulePolicy,
    SearchOrder,
    SonarrSearchMode,
    TagFilterPolicy,
    UpgradePolicy,
)
from tests.mock_arr.server import SeedConfig, create_app

_search_loop._INTER_SEARCH_DELAY_SECONDS = 0.0

_SEED = SeedConfig(seed=42, sonarr_series=200, sonarr_episodes_per_series=10, shuffle_dates=True)


@dataclass(frozen=True, slots=True)
class Scenario:
    name: str
    itype: InstanceType
    kind: str
    batch: int
    cooldown_days: int
    cycles: int
    order: SearchOrder = SearchOrder.chronological
    clock_step: timedelta = timedelta(0)
    season_context: bool = False
    predict: bool = True


SCENARIOS = (
    Scenario("A sonarr missing cd0 b20", InstanceType.sonarr, "missing", 20, 0, 52),
    Scenario("B sonarr cutoff cd0 b20", InstanceType.sonarr, "cutoff", 20, 0, 22),
    Scenario("C sonarr missing cd14 b20", InstanceType.sonarr, "missing", 20, 14, 52),
    Scenario(
        "D sonarr missing cd1 b2 +8h",
        InstanceType.sonarr,
        "missing",
        2,
        1,
        90,
        clock_step=timedelta(hours=8),
    ),
    Scenario(
        "E sonarr season cd0 b20",
        InstanceType.sonarr,
        "missing",
        20,
        0,
        20,
        season_context=True,
        predict=False,
    ),
    Scenario(
        "F sonarr random cd0 b20",
        InstanceType.sonarr,
        "missing",
        20,
        0,
        20,
        order=SearchOrder.random,
        predict=False,
    ),
    Scenario("G radarr missing cd0 b20", InstanceType.radarr, "missing", 20, 0, 15),
    Scenario("H whisparr_v3 missing cd0 b20", InstanceType.whisparr_v3, "missing", 20, 0, 15),
)


@dataclass(slots=True)
class CycleResult:
    ids: list[int]
    new: int
    repeated: int
    offset: int
    pages: list[int]


@dataclass(slots=True)
class ScenarioResult:
    scenario: Scenario
    order_ids: list[int]
    cycles: list[CycleResult] = field(default_factory=list)


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def _start_mock() -> tuple[uvicorn.Server, threading.Thread, str]:
    port = _free_port()
    config = uvicorn.Config(
        app=create_app(_SEED), host="127.0.0.1", port=port, log_level="error", access_log=False
    )
    server = uvicorn.Server(config)
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline and not server.started:
        time.sleep(0.05)
    if not server.started:
        raise RuntimeError("mock failed to start")
    return server, thread, f"http://127.0.0.1:{port}"


def _build_instance(base_url: str, sc: Scenario) -> Instance:
    missing = sc.kind == "missing"
    return Instance(
        core=InstanceCore(
            id=1,
            name=f"Probe {sc.itype.value}",
            type=sc.itype,
            url=f"{base_url}/{sc.itype.value}",
            api_key="probe-key",
            enabled=True,
        ),
        missing=MissingPolicy(
            missing_enabled=missing,
            batch_size=sc.batch if missing else 0,
            hourly_cap=0,
            cooldown_days=sc.cooldown_days,
            post_release_grace_hrs=0,
            queue_limit=0,
            sonarr_search_mode=(
                SonarrSearchMode.season_context if sc.season_context else SonarrSearchMode.episode
            ),
        ),
        cutoff=CutoffPolicy(
            cutoff_enabled=not missing,
            cutoff_batch_size=0 if missing else sc.batch,
            cutoff_cooldown_days=sc.cooldown_days,
            cutoff_hourly_cap=0,
        ),
        upgrade=UpgradePolicy(upgrade_enabled=False),
        schedule=SchedulePolicy(search_order=sc.order),
        tag_filter=TagFilterPolicy(),
        snapshot=RuntimeSnapshot(),
        timestamps=InstanceTimestamps(
            created_at="2026-01-01T00:00:00Z", updated_at="2026-01-01T00:00:00Z"
        ),
    )


@contextlib.asynccontextmanager
async def _temp_db(master_key: bytes, instance: Instance) -> AsyncIterator[None]:
    with tempfile.TemporaryDirectory() as data_dir:
        set_db_path(os.path.join(data_dir, "probe.db"))
        try:
            await init_db()
            async with get_db() as conn:
                # The offset writes land only while the row has the snapshot's modes.
                await conn.execute(
                    "INSERT INTO instances (id, name, type, url, encrypted_api_key,"
                    " missing_enabled, cutoff_enabled, search_order)"
                    " VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                    (
                        instance.core.id,
                        instance.core.name,
                        instance.core.type.value,
                        instance.core.url,
                        encrypt("probe-key", master_key),
                        int(instance.missing.missing_enabled),
                        int(instance.cutoff.cutoff_enabled),
                        instance.schedule.search_order.value,
                    ),
                )
                await conn.commit()
            yield
        finally:
            await close_all_pools()


def _page_size(sc: Scenario) -> int:
    if sc.kind == "missing":
        return _search_loop._missing_page_size(sc.batch)
    return _search_loop._cutoff_page_size(sc.batch)


async def _walk_order(instance: Instance, sc: Scenario) -> list[int]:
    """Return the candidate ids in the order the engine reads the list."""
    adapter = get_adapter(instance.core.type)
    page_size = _page_size(sc)
    order: list[int] = []
    async with adapter.make_client(instance) as client:
        fetch = client.get_missing if sc.kind == "missing" else client.get_cutoff_unmet
        adapt = adapter.adapt_missing if sc.kind == "missing" else adapter.adapt_cutoff
        page = 1
        while True:
            items = await fetch(page=page, page_size=page_size)
            if not items:
                return order
            order.extend(adapt(item, instance).item_id for item in items)
            page += 1


async def _searched_since(last_row: int, kind: str) -> tuple[list[int], int]:
    async with get_db() as conn:
        async with conn.execute(
            "SELECT id, item_id FROM search_log WHERE action = 'searched'"
            " AND search_kind = ? AND id > ? ORDER BY id",
            (kind, last_row),
        ) as cur:
            rows = [(int(r[0]), int(r[1])) for r in await cur.fetchall()]
    return [item for _, item in rows], (rows[-1][0] if rows else last_row)


async def _stored_offsets() -> tuple[int, int]:
    async with get_db() as conn:
        async with conn.execute(
            "SELECT missing_page_offset, cutoff_page_offset FROM instances WHERE id = 1"
        ) as cur:
            row = await cur.fetchone()
    assert row is not None
    return int(row[0]), int(row[1])


async def _run(sc: Scenario, base_url: str, http: httpx.AsyncClient) -> ScenarioResult:
    await http.post(f"{base_url}/__reset__/{sc.itype.value}")
    walks = getattr(_search_loop, "_chronological_walks", None)
    if walks is not None:
        walks.clear()
    _search_loop._random_decks.clear()
    random.seed(1234)
    master_key = Fernet.generate_key()
    instance = _build_instance(base_url, sc)
    fake_now = [datetime(2026, 1, 1, tzinfo=UTC)]
    async with _temp_db(master_key, instance):
        result = ScenarioResult(sc, await _walk_order(instance, sc))
        seen: set[int] = set()
        last_row = 0
        log = (await http.get(f"{base_url}/__page_log__/{sc.itype.value}")).json()
        pages_before = len(log["entries"])
        current = instance
        with patch("houndarr.repositories.cooldowns._now_utc", lambda: fake_now[0]):
            for _ in range(sc.cycles):
                await run_instance_search(current, master_key)
                ids, last_row = await _searched_since(last_row, sc.kind)
                missing_offset, cutoff_offset = await _stored_offsets()
                log = (await http.get(f"{base_url}/__page_log__/{sc.itype.value}")).json()
                entries = log["entries"]
                pages = [int(e[1]) for e in entries[pages_before:] if e[0] == sc.kind]
                pages_before = len(entries)
                new = sum(1 for i in ids if i not in seen)
                seen.update(ids)
                offset = missing_offset if sc.kind == "missing" else cutoff_offset
                result.cycles.append(CycleResult(ids, new, len(ids) - new, offset, pages))
                current = replace(
                    current,
                    schedule=replace(
                        current.schedule,
                        missing_page_offset=missing_offset,
                        cutoff_page_offset=cutoff_offset,
                    ),
                )
                fake_now[0] += sc.clock_step
    return result


def _predicted(res: ScenarioResult) -> list[tuple[list[int], int]]:
    """Return each cycle's predicted positions and stored offset for an item-level walk."""
    sc = res.scenario
    total = len(res.order_ids)
    page_size = _page_size(sc)
    out: list[tuple[list[int], int]] = []
    done = 0
    for _ in range(sc.cycles):
        positions = [(done + i) % total for i in range(sc.batch)]
        done += sc.batch
        nxt = done % total
        offset = math.ceil(total / page_size) + 1 if nxt == 0 else nxt // page_size + 1
        out.append((positions, offset))
    return out


def _report(res: ScenarioResult) -> dict[str, Any]:
    sc = res.scenario
    position = {}
    for pos, item in enumerate(res.order_ids):
        position.setdefault(item, pos)
    distinct_order = len(set(res.order_ids))
    print(f"=== {sc.name}: list {len(res.order_ids)} rows, {distinct_order} distinct ids ===")
    print("  cycle searched new repeat offset pages  positions")
    seen: set[int] = set()
    first_repeat = None
    for n, cyc in enumerate(res.cycles, start=1):
        positions = [position.get(i, -1) for i in cyc.ids]
        span = f"{min(positions)}-{max(positions)}" if positions else "-"
        print(
            f"  {n:5d} {len(cyc.ids):8d} {cyc.new:3d} {cyc.repeated:6d} {cyc.offset:6d}"
            f"  {cyc.pages!s:22s} {span}"
        )
        if first_repeat is None and any(i in seen for i in cyc.ids):
            first_repeat = n
        seen.update(cyc.ids)
    total_searches = sum(len(c.ids) for c in res.cycles)
    print(
        f"  searches={total_searches} distinct={len(seen)} first_repeat_cycle={first_repeat}"
        f" offsets={[c.offset for c in res.cycles]}"
    )
    verdict = None
    if sc.predict:
        predicted = _predicted(res)
        mismatches = [
            n
            for n, (cyc, (pos, offset)) in enumerate(
                zip(res.cycles, predicted, strict=True), start=1
            )
            if [position.get(i, -1) for i in cyc.ids] != pos or cyc.offset != offset
        ]
        verdict = "matches prediction" if not mismatches else f"differs at cycles {mismatches}"
        print(f"  prediction: {verdict}")
    print()
    return {
        "name": sc.name,
        "list_rows": len(res.order_ids),
        "distinct": distinct_order,
        "searches": total_searches,
        "distinct_searched": len(seen),
        "first_repeat_cycle": first_repeat,
        "verdict": verdict,
        "cycles": [{"ids": c.ids, "offset": c.offset, "pages": c.pages} for c in res.cycles],
    }


async def main(json_path: str | None) -> None:
    server, thread, base_url = _start_mock()
    reports = []
    try:
        async with httpx.AsyncClient(timeout=30) as http:
            for sc in SCENARIOS:
                reports.append(_report(await _run(sc, base_url, http)))
    finally:
        server.should_exit = True
        thread.join(timeout=5)
    if json_path:
        with open(json_path, "w", encoding="utf-8") as fh:
            json.dump(reports, fh)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--json", dest="json_path")
    asyncio.run(main(parser.parse_args().json_path))
