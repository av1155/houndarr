"""Summarize a pytest JUnit XML file.

    python junit.py FILE [TEST_NAME ...]

Prints "tests=<n> failures=<n> errors=<n> skipped=<n>" summed over every testsuite, then one
line per named test case: its outcome (passed, failed, error, skipped or missing). A name without
its [parameters] stands for every case of that test. To judge a whole list of tests, use
ledger-exact.py: here a case that is missing can hide behind another one of the same name.
"""

import sys
import xml.etree.ElementTree as ET  # noqa: S405


def main() -> int:
    if len(sys.argv) < 2:
        print("usage: python junit.py FILE [TEST_NAME ...]", file=sys.stderr)
        return 2
    # Parses pytest's own report on this machine; no untrusted XML reaches it.
    root = ET.parse(sys.argv[1]).getroot()  # noqa: S314
    suites = [root] if root.tag == "testsuite" else list(root.iter("testsuite"))
    totals = {
        k: sum(int(s.get(k, 0)) for s in suites) for k in ("tests", "failures", "errors", "skipped")
    }
    print(" ".join(f"{k}={v}" for k, v in totals.items()))
    cases = list(root.iter("testcase"))
    for name in sys.argv[2:]:
        hits = [
            c for c in cases if (full := c.get("name", "")) == name or full.startswith(name + "[")
        ]
        if not hits:
            print(f"{name}: missing")
            continue
        for case in hits:
            outcome = "passed"
            for tag in ("failure", "error", "skipped"):
                if case.find(tag) is not None:
                    outcome = {"failure": "failed"}.get(tag, tag)
            print(f"{case.get('classname')}::{case.get('name')}: {outcome}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
