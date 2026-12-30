"""Per row of the bullet matrix: did every test the row cites pass?

    python g0-ledger-rows.py MATRIX.md LOGS_DIR

Reads the node ids in the matrix's tables from "## Rows" to "## Coverage by scenario", and looks
each case up by full name in LOGS_DIR's reports: g0-ledger-junit.xml for the default suite,
browser-ENGINE-junit.xml in chromium, firefox and webkit for the browser suite.
g0-ledger-collect.txt and g0-ledger-browser-collect.txt (absent without browser ids) say which
cases an id stands for.

Prints one line per row with its cases passed of all, and NOT OK when a case did not pass exactly
once, or an id was never collected. A row without a test says so and is not counted.
Exit: 0 every cited test passed, 1 not, 2 bad usage or no row found.
"""

import importlib
import re
import sys
import xml.etree.ElementTree as ET  # noqa: S405
from collections import Counter
from pathlib import Path

ledger = importlib.import_module("ledger-exact")
NODE_ID = re.compile(r"tests/[\w/]+\.py::[^\s,`|\[]+(?:\[[^\]]*\])?")
ENGINES = ("chromium", "firefox", "webkit")


def outcomes(report: Path) -> Counter[tuple[str, bool]]:
    """Count each case of a report as (name, passed)."""
    seen: Counter[tuple[str, bool]] = Counter()
    # Parses pytest's own report on this machine; no untrusted XML reaches it.
    for case in ET.parse(report).getroot().iter("testcase"):  # noqa: S314
        bad = any(case.find(kind) is not None for kind in ledger.NOT_PASSED)
        seen[(f"{case.get('classname')}::{case.get('name')}", not bad)] += 1
    return seen


def collected(path: Path) -> list[str]:
    if not path.is_file():
        return []
    return [line for line in path.read_text(encoding="utf-8").splitlines() if "::" in line]


def main() -> int:
    if len(sys.argv) != 3:
        print("usage: python g0-ledger-rows.py MATRIX.md LOGS_DIR", file=sys.stderr)
        return 2
    matrix, logs = Path(sys.argv[1]).read_text(encoding="utf-8"), Path(sys.argv[2])
    table = matrix.partition("\n## Rows")[2].partition("\n## Coverage by scenario")[0]
    rows = [line for line in table.splitlines() if re.match(r"\| *R?\d", line)]
    if not rows:
        print("g0-ledger-rows: no row under the matrix's '## Rows'", file=sys.stderr)
        return 2
    plain = collected(logs / "g0-ledger-collect.txt")
    browser = collected(logs / "g0-ledger-browser-collect.txt")
    reports = {"suite": outcomes(logs / "g0-ledger-junit.xml")}
    if browser:
        reports |= {engine: outcomes(logs / f"browser-{engine}-junit.xml") for engine in ENGINES}
    failed = 0
    for row in rows:
        number = row.split("|")[1].strip()
        ids = list(dict.fromkeys(found.rstrip(".;)") for found in NODE_ID.findall(row)))
        cases: Counter[str] = Counter()
        passed: Counter[str] = Counter()
        wrong: list[str] = []
        for node in ids:
            in_browser = "/e2e_browser/" in node
            hits = [
                case
                for case in (browser if in_browser else plain)
                if case == node or case.startswith(f"{node}[")
            ]
            if not hits:
                wrong.append(f"never collected: {node}")
            for case in hits:
                for name in ENGINES if in_browser else ("suite",):
                    key = ledger.as_junit(
                        case.replace("[chromium", f"[{name}", 1) if in_browser else case
                    )
                    cases[name] += 1
                    if reports[name][(key, True)] == 1 and not reports[name][(key, False)]:
                        passed[name] += 1
                    else:
                        wrong.append(f"{name}: {key}")
        failed += bool(wrong)
        counts = ", ".join(f"{name} {passed[name]} of {cases[name]}" for name in cases)
        print(f"row {number}: {counts or 'no test cited'}{'  NOT OK' if wrong else ''}")
        for line in wrong[:5]:
            print(f"  {line}")
    print(f"rows {len(rows)}, not fully passed {failed}")
    return int(bool(failed))


if __name__ == "__main__":
    sys.exit(main())
