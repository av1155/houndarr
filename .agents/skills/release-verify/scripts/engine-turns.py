"""Measure how long each Sonarr or Whisparr v2 series waits for its first upgrade search.

Full tier (engine); engine-turns.sh runs it for a set of libraries in both images. By hand:

    python engine-turns.py run --library 105x30 [options] > NEW.json
    python engine-turns.py judge NEW.json [PREVIOUS.json]

run needs Houndarr and the mock on PYTHONPATH: src:. in a checkout, <folder>/src:. for a release
unpacked there with git archive, and /mock:/app/src in an image, with the checkout's tests/ mounted
at /mock/tests. It drives the real engine of that Houndarr in one process against
the mock, with the engine's clock moved by 30 minutes and 5 seconds a cycle, and stops once every
series had a search or --hours are over. It prints one JSON object.

    --library    SERIESxEPISODES (105x30), uneven:SERIES:SEED (1 to 120 episodes a series) or
                 items:N:MISSING:CUTOFF (what the mock serves with --items N and those ratios)
    --app        sonarr (default) or whisparr_v2
    --order      chronological (default) or random
    --batch      Upgrade Batch Size, 1 to 5 (default 1)
    --limit      Upgrade Hourly Cap (default: the batch size)
    --season-length  episodes per season, searched by season; 0 (default) searches by episode
    --allow-last     a tag filter that lets only the last N series through; 0 (default) is no filter
    --airing     the id of a series whose episodes the missing pass finds, one a day; 0 is none
    --hours      simulated hours at most (default: 4 times judge's limit)
    --full       run all of --hours, also after every series had a search
    --state DIR  keep the database in DIR; a later run with the same DIR goes on from there, also
                 on another version, and counts the waits from its own start
    --label, --seed

judge's limit for the wait is 1.5 x series / searches per hour, in Chronological order: a turn for
every series, plus half for a library whose size the group size does not divide. A batch above 1
must also reach as many series in the first cycle as it has searches. Random order has no such
limit: there the median wait may be at most 1.5 times PREVIOUS's, which judge then needs.
Exit of judge: 0 PASS, 1 FAIL, 2 bad input.
"""

from __future__ import annotations

import argparse
import asyncio
import base64
import datetime as dt
import json
import random
import statistics
import sys
import tempfile
from pathlib import Path
from typing import Any

import httpx

WINDOW = 5
CYCLE = dt.timedelta(minutes=30, seconds=5)
START = dt.datetime(2026, 1, 1, tzinfo=dt.UTC)
# Encrypts one made-up API key in a throwaway database, and lets --state read it back.
KEY = base64.urlsafe_b64encode(b"release-verify".ljust(32, b"."))


def wait_limit(series: int, per_hour: int) -> float:
    """Return the longest wait for a first search that judge accepts, in hours."""
    return 1.5 * series / per_hour


def library_sizes(library: str) -> tuple[list[int], float, float]:
    """Return the episodes per series and the mock's missing and cutoff ratios."""
    if library.startswith("items:"):
        _, items, missing, cutoff = library.split(":")
        parents = max(10, int(items) // 10)
        return [max(1, int(items) // parents)] * parents, float(missing), float(cutoff)
    if library.startswith("uneven:"):
        _, series, seed = library.split(":")
        rng = random.Random(int(seed))  # noqa: S311
        sizes = [max(1, min(120, int(rng.lognormvariate(3.0, 0.9)))) for _ in range(int(series))]
        return sizes, 0.0, 0.0
    series, episodes = library.split("x")
    return [int(episodes)] * int(series), 0.0, 0.0


def build_mock(args: argparse.Namespace) -> tuple[Any, dict[int, int]]:
    """Return the mock app with the wanted library and the series of each upgradeable episode."""
    from tests.mock_arr.server import SeedConfig, create_app

    sizes, missing, cutoff = library_sizes(args.library)
    counts = {
        "radarr_movies": 3,
        "whisparr_v3_movies": 3,
        "lidarr_artists": 1,
        "readarr_authors": 1,
        "sonarr_series": 1,
        "whisparr_v2_series": 1,
        f"{args.app}_series": len(sizes),
        f"{args.app}_episodes_per_series": max(sizes),
    }
    mock = create_app(SeedConfig(missing_ratio=missing, cutoff_ratio=cutoff, **counts))
    data = getattr(mock.state.mock_state, args.app)
    place: dict[int, int] = {}
    kept = []
    for leaf in sorted(data.leaves, key=lambda item: item["id"]):
        series = leaf["seriesId"]
        place[series] = place.get(series, 0) + 1
        if place[series] > sizes[series - 1]:
            continue
        if args.season_length:
            leaf["seasonNumber"] = 1 + (place[series] - 1) // args.season_length
        kept.append(leaf)
    data.leaves[:] = kept
    return mock, {leaf["id"]: leaf["seriesId"] for leaf in kept if leaf["id"] in data.upgrade_ids}


class CachedMock(httpx.AsyncBaseTransport):
    """The mock over ASGI, its series and episode answers kept: the library never changes."""

    def __init__(self, mock: Any) -> None:
        self.inner = httpx.ASGITransport(app=mock)
        self.answers: dict[str, bytes] = {}

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        """Answer from the kept reads where there is one."""
        url = str(request.url)
        if request.method != "GET" or not ("/episode?" in url or url.endswith("/series")):
            return await self.inner.handle_async_request(request)
        if url not in self.answers:
            response = await self.inner.handle_async_request(request)
            if response.status_code != 200:
                raise SystemExit(f"engine-turns: the mock answered {response.status_code} on {url}")
            self.answers[url] = await response.aread()
        headers = {"content-type": "application/json"}
        return httpx.Response(200, headers=headers, content=self.answers[url], request=request)


async def add_instance(args: argparse.Namespace) -> int:
    """Add the instance, upgrade search alone, and return its id."""
    from houndarr.services import instances

    options: dict[str, Any] = {}
    if args.season_length and args.app == "sonarr":
        options["upgrade_sonarr_search_mode"] = instances.SonarrSearchMode("season_context")
    elif args.season_length:
        mode = instances.WhisparrV2SearchMode("season_context")
        options["upgrade_whisparr_v2_search_mode"] = mode
    if args.allow_last:
        options["tag_filter_include"] = "rv-only"
    created = await instances.create_instance(
        master_key=KEY,
        name="Turns",
        type=instances.InstanceType(args.app),
        url=f"http://mock-arr/{args.app}",
        api_key="rv-turns-key",
        missing_enabled=False,
        cutoff_enabled=False,
        upgrade_enabled=True,
        upgrade_batch_size=args.batch,
        upgrade_hourly_cap=args.limit,
        upgrade_series_window_size=WINDOW,
        search_order=instances.SearchOrder(args.order),
        **options,
    )
    return created.core.id


async def find_as_missing(instance_id: int, item: int, app: str, when: dt.datetime) -> None:
    """Leave what the missing pass and the refresh after the import leave for one episode."""
    from houndarr.database import get_db

    kind = "episode" if app == "sonarr" else "whisparr_v2_episode"
    stamp = when.strftime("%Y-%m-%dT%H:%M:%S.%f") + "Z"
    async with get_db() as db:
        await db.execute(
            "INSERT OR IGNORE INTO cooldowns"
            " (instance_id, item_id, item_type, search_kind, searched_at)"
            " VALUES (?, ?, ?, 'upgrade', ?)",
            (instance_id, item, kind, stamp),
        )
        await db.execute(
            "INSERT INTO search_log"
            " (instance_id, item_id, item_type, search_kind, action, cycle_trigger, timestamp)"
            " VALUES (?, ?, ?, 'missing', 'searched', 'scheduled', ?)",
            (instance_id, item, kind, stamp),
        )
        await db.commit()


async def simulate(args: argparse.Namespace) -> dict[str, Any]:
    """Run the cycles and return what each of them searched."""
    import houndarr.engine.search_loop as search_loop
    import houndarr.repositories.cooldowns as cooldown_rows
    import houndarr.repositories.search_log as log_rows
    import houndarr.services.cooldown as cooldown
    from houndarr.database import close_all_pools, get_db, init_db, set_db_path
    from houndarr.services.instances import get_instance

    random.seed(args.seed)
    mock, series_of = build_mock(args)
    transport = CachedMock(mock)
    real_client = httpx.AsyncClient

    def mock_client(*positional: Any, **options: Any) -> httpx.AsyncClient:
        options["transport"] = transport
        return real_client(*positional, **options)

    httpx.AsyncClient = mock_client

    state = Path(args.state or tempfile.mkdtemp(prefix="engine-turns-"))
    state.mkdir(parents=True, exist_ok=True)
    clock_file = state / "cycles"
    before = int(clock_file.read_text()) if clock_file.exists() else 0
    clock = {"now": START}

    class Clock(dt.datetime):
        """datetime with this run's idea of now."""

        @classmethod
        def now(cls, tz: dt.tzinfo | None = None) -> dt.datetime:
            return clock["now"].astimezone(tz) if tz else clock["now"].replace(tzinfo=None)

    for module in (search_loop, cooldown_rows, log_rows, cooldown):
        if not hasattr(module, "datetime"):
            raise SystemExit(f"engine-turns: {module.__name__} no longer reads its own datetime")
        module.datetime = Clock
    search_loop._INTER_SEARCH_DELAY_SECONDS = 0.0

    everyone = sorted(set(series_of.values()))
    allowed = everyone[-args.allow_last :] if args.allow_last else everyone
    set_db_path(str(state / "turns.db"))
    await init_db()
    instance_id = 1 if before else await add_instance(args)
    if args.allow_last:
        tagged = {str(item): [9] for item, series in series_of.items() if series in allowed}
        body = {"tags": [{"id": 9, "label": "rv-only"}], "items": tagged}
        async with real_client(transport=transport.inner, base_url="http://mock-arr") as client:
            (await client.put(f"/__tags__/{args.app}", json=body)).raise_for_status()

    async with (
        get_db() as db,
        db.execute("SELECT COALESCE(MAX(id), 0) AS n FROM search_log") as cursor,
    ):
        last_row = (await cursor.fetchone())["n"]
    first: dict[int, float] = {}
    first_cycle: list[int] = []
    searches = idle = done = 0
    airing = [item for item, series in series_of.items() if series == args.airing]
    for done in range(1, round(args.hours * 2) + 1):
        clock["now"] = START + (before + done) * CYCLE
        if done % 48 == 1 and airing:
            await find_as_missing(instance_id, airing.pop(0), args.app, clock["now"])
        stored = await get_instance(instance_id, master_key=KEY)
        await search_loop.run_instance_search(stored, KEY)
        stamp = clock["now"].strftime("%Y-%m-%dT%H:%M:%S.%f")[:23] + "Z"
        async with get_db() as db:
            query = (
                "SELECT id, item_id, search_kind, action, reason"
                " FROM search_log WHERE id > ? ORDER BY id"
            )
            async with db.execute(query, (last_row,)) as cursor:
                rows = list(await cursor.fetchall())
            # The table's default is the real clock, which the hourly limit would then count by.
            await db.execute("UPDATE search_log SET timestamp = ? WHERE id > ?", (stamp, last_row))
            await db.commit()
        if rows:
            last_row = rows[-1]["id"]
        found = [
            series_of[r["item_id"]] if r["item_id"] > 0 else -r["item_id"] // 1000
            for r in rows
            if r["action"] == "searched" and r["search_kind"] == "upgrade"
        ]
        searches += len(found)
        idle += not found and not any("hourly limit" in (r["reason"] or "") for r in rows)
        first_cycle = first_cycle or found
        for series in found:
            first.setdefault(series, done / 2)
        if len(first) == len(allowed) and not args.full:
            break
    clock_file.write_text(str(before + done))
    await close_all_pools()
    return {
        "label": args.label,
        "app": args.app,
        "library": args.library,
        "order": args.order,
        "batch": args.batch,
        "limit": args.limit,
        "season_length": args.season_length,
        "allow_last": args.allow_last,
        "airing": args.airing,
        "seed": args.seed,
        "after_cycles": before,
        "hours": done / 2,
        "searches": searches,
        "idle_cycles": idle,
        "first_cycle": first_cycle,
        "first": {str(series): first.get(series) for series in allowed},
        "outside_filter": sorted(set(first) - set(allowed)),
    }


def describe(result: dict[str, Any]) -> str:
    """Return the waits of one run in words."""
    waits = [w for w in result["first"].values() if w is not None]
    never = len(result["first"]) - len(waits)
    text = f"{result['label']}: "
    text += f"median {statistics.median(waits)} h, last {max(waits)} h" if waits else "no search"
    if never:
        text += f", {never} of {len(result['first'])} series none in {result['hours']} h"
    return text


def problems(result: dict[str, Any], previous: dict[str, Any]) -> list[str]:
    """Return what judge holds against a run; only Random order reads the previous one."""
    waits = result["first"].values()
    found = []
    if result["outside_filter"]:
        found.append(f"searched series outside the tag filter: {result['outside_filter']}")
    if result["order"] == "random":
        medians = [
            statistics.median(r["hours"] if w is None else w for w in r["first"].values())
            for r in (result, previous)
        ]
        if medians[0] > 1.5 * medians[1]:
            found.append(f"the median wait is {medians[0]} h, on the previous release {medians[1]}")
        return found
    limit = wait_limit(len(waits), result["limit"])
    late = [s for s, w in result["first"].items() if w is None or w > limit]
    if late:
        found.append(f"{len(late)} of {len(waits)} series wait longer than {limit} h")
    share = min(result["batch"], WINDOW, len(waits))
    if len(set(result["first_cycle"])) < share:
        found.append(f"the first cycle searched series {result['first_cycle']}, not {share} series")
    return found


def judge(files: list[str]) -> int:
    """Print the verdict on NEW.json beside PREVIOUS.json and return the exit code."""
    try:
        runs = [json.loads(Path(name).read_text()) for name in files]
    except (OSError, ValueError) as exc:
        print(f"engine-turns: {exc}", file=sys.stderr)
        return 2
    new, previous = runs[0], runs[1] if len(runs) > 1 else None
    if new["order"] == "random" and previous is None:
        print("engine-turns: Random order needs PREVIOUS.json", file=sys.stderr)
        return 2
    what = f"{new['app']} {new['library']} {new['order']}, batch {new['batch']}"
    what += f", seasons of {new['season_length']}" if new["season_length"] else ""
    what += f", only the last {new['allow_last']} allowed" if new["allow_last"] else ""
    what += f", series {new['airing']} airing" if new["airing"] else ""
    what += f", after {new['after_cycles']} cycles" if new["after_cycles"] else ""
    found = problems(new, previous or new)
    print(f"{what}\n  {describe(new)}; {new['idle_cycles']} idle cycles")
    for problem in found:
        print(f"  {problem}")
    if previous is not None:
        pairs = [(new["first"][s], previous["first"].get(s)) for s in new["first"]]
        later = sum(a is None or (b is not None and a > b) for a, b in pairs)
        verdict = "FAIL" if problems(previous, previous) else "PASS"
        print(f"  {describe(previous)}; by the same rule {verdict}")
        print(f"  later than there: {later} of {len(pairs)} series")
    print(f"engine-turns: {'FAIL' if found else 'PASS'}")
    return 1 if found else 0


def main() -> int:
    """Parse the command line and run it."""
    parser = argparse.ArgumentParser(prog="engine-turns.py")
    commands = parser.add_subparsers(dest="command", required=True)
    run = commands.add_parser("run")
    run.add_argument("--library", required=True)
    run.add_argument("--app", choices=("sonarr", "whisparr_v2"), default="sonarr")
    run.add_argument("--order", choices=("chronological", "random"), default="chronological")
    run.add_argument("--batch", type=int, choices=range(1, 6), default=1)
    run.add_argument("--limit", type=int, choices=range(1, 6))
    run.add_argument("--season-length", type=int, default=0)
    run.add_argument("--allow-last", type=int, default=0)
    run.add_argument("--airing", type=int, default=0)
    run.add_argument("--hours", type=float)
    run.add_argument("--full", action="store_true")
    run.add_argument("--state")
    run.add_argument("--label", default="run")
    run.add_argument("--seed", type=int, default=1)
    verdict = commands.add_parser("judge")
    verdict.add_argument("files", nargs="+")
    args = parser.parse_args()
    if args.command == "judge":
        return judge(args.files)
    args.limit = args.limit or args.batch
    if args.hours is None:
        series = args.allow_last or len(library_sizes(args.library)[0])
        args.hours = 4 * wait_limit(series, args.limit)
    print(json.dumps(asyncio.run(simulate(args))))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
