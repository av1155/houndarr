"""Match collected pytest node ids to a JUnit report by full name, so no case hides behind another.

    python ledger-exact.py COLLECT.txt JUNIT.xml [ENGINE]

COLLECT.txt holds one node id per line (pytest -o addopts= --collect-only -q). ENGINE (chromium,
firefox or webkit) reads the browser suite's ids, which are collected on chromium, as that
browser's; that report may hold more cases than the ids. Prints the counts and up to 10 names per
problem. A case that passed only on a rerun shows as more than once.
Exit: 0 every id passed exactly once, 1 not, 2 bad usage or nothing collected.
"""

import sys
import xml.etree.ElementTree as ET  # noqa: S405
from collections import Counter
from pathlib import Path

NOT_PASSED = ("failure", "error", "skipped")
SHOW = 10


def as_junit(node: str) -> str:
    """Spell a node id the way pytest's JUnit report names its case."""
    path, _, rest = node.partition("::")
    head, bracket, parameters = rest.partition("[")
    *classes, test = head.split("::")
    module = path.removesuffix(".py").replace("/", ".")
    return ".".join([module, *classes]) + f"::{test}{bracket}{parameters}"


def main() -> int:
    if len(sys.argv) not in (3, 4):
        print("usage: python ledger-exact.py COLLECT.txt JUNIT.xml [ENGINE]", file=sys.stderr)
        return 2
    engine = sys.argv[3] if len(sys.argv) == 4 else ""
    want: set[str] = set()
    for line in Path(sys.argv[1]).read_text(encoding="utf-8").splitlines():
        if line.startswith("tests/") and "::" in line:
            want.add(as_junit(line.replace("[chromium", f"[{engine}", 1) if engine else line))
    if not want:
        print(f"ledger-exact: no test id in {sys.argv[1]}", file=sys.stderr)
        return 2
    got: Counter[str] = Counter()
    bad: list[str] = []
    # Parses pytest's own report on this machine; no untrusted XML reaches it.
    for case in ET.parse(sys.argv[2]).getroot().iter("testcase"):  # noqa: S314
        name = f"{case.get('classname')}::{case.get('name')}"
        got[name] += 1
        kinds = [kind for kind in NOT_PASSED if case.find(kind) is not None]
        if kinds and name in want:
            bad.append(f"{name}: {', '.join(kinds)}")
    problems = {
        "missing": sorted(want - got.keys()),
        "extra": [] if engine else sorted(got.keys() - want),
        "not passed": bad,
        "more than once": sorted(name for name in want if got[name] > 1),
    }
    counts = ", ".join(f"{label} {len(names)}" for label, names in problems.items())
    print(f"ids {len(want)}, report {got.total()}, {counts}")
    for label, names in problems.items():
        for name in names[:SHOW]:
            print(f"  {label}: {name}")
    return int(any(problems.values()))


if __name__ == "__main__":
    sys.exit(main())
