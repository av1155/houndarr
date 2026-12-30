"""Change one setting of an instance on the simulated iPhone, with real taps and iOS's own picker.

    python phone-edit.py PROXY_URL LOGFILE UDID SHOTS

phone-fit.sh starts the server, whose only instance is an enabled Sonarr, and phone-proxy.py, and
compares what is stored afterwards. Opens Edit, finds Sonarr Missing Search Mode, picks the season
choice in the picker, reads its help bubble, tests the connection and saves.
Prints one PASS or FAIL line per check. Exit: 0 all pass, 3 a step could not be taken, 6 FAIL.
"""

import contextlib
import json
import sys
import time
from pathlib import Path
from typing import Any

from phone import Phone

FIELD = "Sonarr Missing Search Mode"
HELP = "Help: Sonarr missing search mode"
CHOICE = "Season-context search (advanced)"


class Edit:
    def __init__(self, phone: Phone, url: str) -> None:
        self.phone, self.url = phone, url
        self.bad = 0

    def judge(self, what: str, ok: bool, *facts: object) -> None:
        self.bad += not ok
        print(f"{'PASS' if ok else 'FAIL'}  {what}:", *facts, flush=True)

    def reach(self, name: str) -> dict[str, Any]:
        """Swipe the dialog until the control shows. On iOS 18 a longer swipe runs on past it."""
        for _ in range(60):
            seen = self.phone.settle()
            if spots := [at for n, at in seen["controls"].items() if n.startswith(name)]:
                if spots[0][1] <= seen["height"] * 0.75:
                    return seen
                return self.phone.swipe(-60)
            self.phone.swipe(-100)
        return seen

    def picker_choices(self) -> list[tuple[float, float]]:
        """Where the choice stands in iOS's own picker, which is no part of the page."""
        found: list[tuple[float, float]] = []

        def walk(nodes: list[Any]) -> None:
            for node in nodes:
                box = node.get("frame")
                if box and CHOICE in (node.get("AXLabel"), node.get("AXValue"), node.get("title")):
                    found.append((box["x"] + box["width"] / 2, box["y"] + box["height"] / 2))
                walk(node.get("children") or [])

        walk(json.loads(self.phone.axe("describe-ui")))
        return found

    def run(self) -> None:
        phone = self.phone
        # Not on the sign-in page: iOS 18 can raise the keyboard there, and the tap hits a key.
        phone.open(f"{self.url}/rv/go")
        phone.measure()
        phone.tap("Edit")
        time.sleep(1)
        seen = phone.settle()
        self.judge("Edit opens the dialog", seen["dialog"] is not None, seen["dialog"])
        seen = self.reach(FIELD)
        names = [n for n in seen["controls"] if "search mode" in n.lower()]
        self.judge("the setting can be reached", any(n.startswith(FIELD) for n in names), names)
        phone.tap(FIELD, search=-100)
        time.sleep(1)
        phone.shot("edit-picker")
        zoom = phone.last()["zoom"]
        self.judge("no zoom with the picker open", zoom == 1, zoom)
        spots = self.picker_choices()
        self.judge("the picker offers the other choice", bool(spots), CHOICE)
        x, y = spots[-1]
        phone.axe("tap", "-x", str(round(x)), "-y", str(round(y)))
        time.sleep(1.2)
        phone.settle()
        phone.shot("edit-chosen")
        phone.tap(HELP, search=90)
        time.sleep(0.8)
        phone.shot("edit-help")
        phone.tap("Test Connection")
        time.sleep(3)
        phone.settle()
        phone.shot("edit-tested")
        phone.tap("Save Changes")
        time.sleep(2)
        seen = phone.settle(1)
        phone.shot("edit-saved")
        self.judge("Save closes the dialog", seen["dialog"] is None, seen["dialog"])


def main() -> int:
    if len(sys.argv) != 5:
        print("usage: phone-edit.py PROXY_URL LOGFILE UDID SHOTS", file=sys.stderr)
        return 2
    url, log, udid, shots = sys.argv[1:5]
    edit = Edit(Phone(udid, Path(log), Path(shots)), url)
    try:
        edit.run()
    except Exception as error:  # noqa: BLE001
        print(f"phone-edit: stopped ({type(error).__name__}: {error})")
        with contextlib.suppress(Exception):
            edit.phone.shot("edit-stopped")
        return 6 if edit.bad else 3
    return 6 if edit.bad else 0


if __name__ == "__main__":
    sys.exit(main())
