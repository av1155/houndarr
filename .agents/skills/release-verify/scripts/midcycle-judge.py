"""Judge what midcycle.py or stale-cycle.py recorded about a cycle and a change that met it.

    python midcycle-judge.py KIND EVENTS.json [SEARCHED HEAD]

KIND is reset, save, upgrade-off, upgrade-off-radarr, double-run, stale or lap. For lap, SEARCHED
is the JSON list of episode ids the waiting Run now searched and HEAD the first ids of the wanted
list. midcycle.sh calls this after each action.

Every offset write needs the row to hold the value the cycle started from, with that pass still
on, so each action has its own set of refused writes. That set is the check: a build without the
guard refuses nothing, and one that refuses too much shows it in a column that must be 0.

Last line: midcycle KIND: PASS|FAIL|INCONCLUSIVE. Exit: 0 PASS, 1 FAIL, 2 bad usage,
3 INCONCLUSIVE: the action missed the cycle, the cycle started from page 1, or a reset met a cycle
whose cutoff page did not move, so its guard was not reached. Run it again.
"""

import json
import sys
from pathlib import Path
from typing import Any

# Refused writes: missing page, cutoff page, upgrade item, upgrade series. A Sonarr cycle never
# writes the item offset, a Radarr cycle never the series offset. None: the count depends on the
# page the cycle started from and on whether it left that page, so it says nothing.
REFUSED: dict[str, tuple[int | None, ...]] = {
    "reset": (1, None, 0, 1),
    "save": (1, None, 0, 0),
    "upgrade-off": (None, None, 0, 1),
    "upgrade-off-radarr": (None, 0, 1, 0),
    "double-run": (0, 0, 0, 0),
    "stale": (1, None, 0, 1),
    "lap": (1, 0, 0, 1),
}
COLUMNS = ("missing_page", "cutoff_page", "upgrade_item", "upgrade_series")
Checks = dict[str, tuple[bool, Any]]


def named(events: list[dict[str, Any]], name: str) -> dict[str, Any]:
    """Return the last event called NAME, or an empty one."""
    return next((e for e in reversed(events) if e["event"] == name), {})


def offsets(event: dict[str, Any]) -> dict[str, Any]:
    """Return an event's four offsets and its Upgrade switch."""
    held = event.get("offsets") or {}
    return {key: held.get(key) for key in ("m", "c", "i", "s", "upgrade_enabled")}


def judge_action(kind: str, events: list[dict[str, Any]]) -> tuple[Checks, str]:
    """Judge a change made while a Run now cycle ran."""
    before, done, final = (named(events, n) for n in ("before run now", "action done", "final"))
    outcome, end = done.get("outcome") or {}, offsets(final)
    checks: Checks = {}
    inside = bool(done) and done["counts"]["upgrade_end"] == before["counts"]["upgrade_end"]
    unusable = "" if inside else "the action came after the cycle's upgrade pass"
    statuses = {key: value for key, value in outcome.items() if key.endswith("_status")}
    checks["answers"] = (bool(statuses) and set(statuses.values()) == {200}, outcome)
    if kind == "reset":
        want = {"m": 1, "c": 1, "i": 0, "s": 0, "upgrade_enabled": 0}
        checks["offsets stay the reset's"] = (end == want, end)
    elif kind == "save":
        if (offsets(named(events, "offsets at the first searched row"))["m"] or 0) < 2:
            unusable = "the cycle started from page 1; run one more cycle first"
        checks["the save's page 1 stays"] = (end["m"] == 1, end)
    else:
        moved = "i" if kind.endswith("radarr") else "s"
        if not offsets(before)[moved]:
            unusable = f"offset {moved} was 0 before the cycle; run one more cycle first"
        checks["Upgrade was unticked"] = (outcome.get("upgrade_box_checked") is False, outcome)
        checks["upgrade offsets stay 0"] = (
            (end["i"], end["s"], end["upgrade_enabled"]) == (0, 0, 0),
            end,
        )
    return checks, unusable


def judge_double(events: list[dict[str, Any]]) -> tuple[Checks, str]:
    """Judge two Run nows in a row, the second while the first one's cycle runs."""
    clicks = [
        named(events, name).get("status") for name in ("run now clicked", "second run now clicked")
    ]
    again = named(events, "another cycle started within 20 s")
    return {
        "both accepted": (clicks == [202, 202], clicks),
        "one cycle": (bool(again) and again["count"] is None, again.get("counts")),
    }, ""


def judge_waiting(kind: str, events: list[dict[str, Any]], ids: list[Any]) -> tuple[Checks, str]:
    """Judge a Run now that waited behind a scheduled cycle."""
    rows = named(events, "cycles in search_log").get("rows") or []
    order = [row["cycle_trigger"] for row in rows]
    after = len(rows) > 1 and rows[1]["first_id"] > rows[0]["last_id"]
    pages = [
        offsets(named(events, name))["m"]
        for name in ("before the toggles", "scheduled_end", "manual_end")
    ]
    checks: Checks = {
        "scheduled cycle, then Run now's": (order == ["scheduled", "run_now"] and after, order),
    }
    # At Cooldown 1 the waiting cycle walks past all that was searched, so no page could move back.
    if kind == "lap":
        checks["no offset moved back"] = (named(events, "decreases").get("items") == [], pages)
        checks["page 1, then 2, then still 2"] = (pages == [1, 2, 2], pages)
        searched, head = ids
        # That cycle ended on page 1 too: without the guard it would have written 1 over 2.
        checks["Run now searched page 1 again"] = (bool(head) and searched == head, searched)
    return checks, ""


def main() -> int:
    """Print one line per check and the verdict."""
    if len(sys.argv) not in (3, 5) or sys.argv[1] not in REFUSED:
        print(__doc__, file=sys.stderr)
        return 2
    kind = sys.argv[1]
    if (kind == "lap") != (len(sys.argv) == 5):
        print("lap, and only lap, takes SEARCHED and HEAD", file=sys.stderr)
        return 2
    events = json.loads(Path(sys.argv[2]).read_text())
    if kind in ("stale", "lap"):
        checks, unusable = judge_waiting(kind, events, [json.loads(a) for a in sys.argv[3:]])
        counts = named(events, "counts").get("counts") or {}
    else:
        judge = judge_double(events) if kind == "double-run" else judge_action(kind, events)
        checks, unusable = judge
        counts = named(events, "final").get("counts") or {}
    refused = [counts.get(f"refused_{column}") for column in COLUMNS]
    fits = all(want in (None, got) for want, got in zip(REFUSED[kind], refused, strict=True))
    counted = dict(zip(COLUMNS, refused, strict=True))
    checks["refused writes"] = (fits and None not in refused, counted)
    for name, (passed, seen) in checks.items():
        print(f"{'PASS' if passed else 'FAIL'}  {name}: {json.dumps(seen)}")
    if unusable:
        print(f"midcycle {kind}: INCONCLUSIVE ({unusable})")
        return 3
    passed = all(ok for ok, _ in checks.values())
    if passed and kind == "reset" and counted["cutoff_page"] == 0:
        print(f"midcycle {kind}: INCONCLUSIVE (the cutoff search stayed on its page this cycle)")
        return 3
    print(f"midcycle {kind}: {'PASS' if passed else 'FAIL'}")
    return 0 if passed else 1


if __name__ == "__main__":
    sys.exit(main())
