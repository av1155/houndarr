"""Walk through Houndarr on a simulated iPhone with real taps and the on-screen keyboard.

    python phone-walk.py PROXY_URL LOGFILE UDID SHOTS [--sideways]

phone-walk.sh starts Houndarr, the proxy and this. Prints PASS or FAIL per step with the numbers
the page reported, saves a picture per step, and judges two things over the whole walk: the page
never zooms, though fields were in use with the keyboard up, and is never wider than the screen.
Ends with "phone-walk: PASS|FAIL|INCONCLUSIVE".
The pictures still need a look: numbers can't tell whether something looks wrong.
Exit: 0 PASS, 2 usage, 3 INCONCLUSIVE (the phone shut down, or is held the wrong way), 6 FAIL.
Python itself exits 1 when it can't run this, which says nothing about Houndarr.
"""

import contextlib
import json
import os
import sys
import time
import urllib.request
from collections.abc import Callable
from pathlib import Path
from typing import Any

from phone import Phone

Seen = dict[str, Any]

# The instance phone-walk.sh adds.
INSTANCE = "Phone"


def inside(box: list[int] | None, seen: Seen, *, under_header: bool = False) -> bool:
    top = max(0, seen["header"][1]) if under_header and seen["header"] else 0
    bottom = seen["height"]
    if seen["dialog"]:
        # An open dialog cuts off what does not fit in it, also in the middle of the page.
        top, bottom = max(top, seen["dialog"][0]), min(bottom, seen["dialog"][1])
    return bool(box) and box[0] >= top and box[1] <= bottom


class Walk:
    def __init__(self, phone: Phone, url: str) -> None:
        self.phone, self.url = phone, url
        self.bad = 0
        self.count = 0
        self.widest = 0
        self.lost = ""

    def result(self, what: str, ok: bool, facts: str) -> None:
        self.bad += not ok
        print(f"{'PASS' if ok else 'FAIL'}  {what}: {facts}", flush=True)

    def judge(self, what: str, ok: bool, seen: Seen, *facts: str) -> None:
        self.count += 1
        # First, since it fails on a phone that shut down, whose last report proves nothing.
        self.phone.shot(f"{self.count:02d}-{what.replace(' ', '-')}")
        self.widest = max(self.widest, seen["wider"])
        self.result(what, ok, ", ".join(f"{fact} {seen[fact]}" for fact in ("height", *facts)))

    def step(self, run: Callable[[], None]) -> None:
        if self.lost:
            return
        try:
            run()
        except Exception as error:  # noqa: BLE001
            if not self.phone.is_on():
                self.lost = f"the phone shut down during {run.__name__}"
                return
            self.bad += 1
            print(f"FAIL  {run.__name__}: {type(error).__name__}: {error}", flush=True)
            with contextlib.suppress(Exception):
                self.phone.shot(f"stopped-{run.__name__}")

    def answered(self) -> str:
        """Houndarr's last answer to htmx: the status and the address that was asked for."""
        with urllib.request.urlopen(f"{self.url}/rv/answered", timeout=10) as reply:  # noqa: S310
            last: str = json.load(reply)
        return last

    def sign_in(self) -> None:
        phone = self.phone
        seen = phone.open(f"{self.url}/rv/go")
        if seen["page"][0] > seen["page"][1]:
            self.lost = "the phone is held sideways: phone.sh down, then up"
            return
        phone.measure()
        phone.open(f"{self.url}/rv/out")
        phone.tap("Username")
        phone.type("admin")
        phone.tap_field("Password")
        phone.type(os.environ["RV_PASS"])
        seen = phone.settle()
        self.judge("password in use", inside(seen["inUse"], seen), seen, "inUse")
        phone.key("go", "return")
        time.sleep(2)
        phone.say_no()
        seen = phone.settle()
        self.judge("signed in", seen["path"] == "/", seen, "path")

    def menu_and_logs(self) -> None:
        phone = self.phone
        phone.tap("Toggle navigation menu")
        seen = phone.tap("Logs")
        self.judge("menu leads to Logs", seen["path"] == "/logs", seen, "path")
        phone.tap("All instances")
        time.sleep(0.5)
        seen = phone.settle()
        self.judge("instance filter opens", INSTANCE in seen["controls"], seen, "controls")
        phone.tap(INSTANCE)
        time.sleep(1)
        seen = phone.settle()
        named = INSTANCE in seen["controls"] and "All instances" not in seen["controls"]
        seen["answered"] = self.answered()
        asked = seen["answered"].startswith("200 /api/logs/partial?")
        chosen = named and asked and "instance_id=" in seen["answered"]
        self.judge("instance filter applied", chosen, seen, "path", "answered", "controls")

    def add_instance(self) -> None:
        phone = self.phone
        phone.open(f"{self.url}/rv/go")
        phone.tap("+ Add Instance")
        time.sleep(0.6)
        seen = phone.settle()
        self.judge("instance dialog fits", inside(seen["dialog"], seen), seen, "dialog", "controls")
        phone.tap("Name")
        seen = phone.settle()
        self.judge("name field in use", inside(seen["inUse"], seen), seen, "inUse", "dialog")
        phone.type("rv")
        phone.key("Done", "done")
        time.sleep(0.8)
        seen = phone.tap("Close add instance dialog", search=150)
        self.judge("instance dialog closes", seen["dialog"] is None, seen, "dialog")

    def reset_dialog(self, held: str = "upright") -> None:
        phone = self.phone
        phone.open(f"{self.url}/rv/go")
        phone.tap("Admin")
        phone.tap("Factory reset")
        time.sleep(0.6)
        seen = phone.settle()
        whole = inside(seen["inUse"], seen)
        self.judge(f"reset dialog {held} field in use", whole, seen, "inUse", "dialog")
        # The red button takes no touch before RESET is typed.
        phone.type("RESET")
        phone.tap_field("Current password")
        phone.type(os.environ["RV_PASS"])
        # Safari's address floats over the buttons while the keyboard is up.
        phone.key("Done", "done")
        time.sleep(0.8)
        for _ in range(4):
            seen = phone.settle()
            if both := {"Cancel", "Factory reset"} <= set(seen["whole"]):
                break
            phone.swipe(-90)
        # Upright the whole prompt fits; sideways it has to scroll.
        fits = seen["cutOff"] == 0 or held != "upright"
        self.judge(
            f"reset dialog {held} buttons", both and fits, seen, "dialog", "scrolled", "cutOff"
        )
        phone.tap("Cancel")
        time.sleep(0.5)
        seen = phone.settle()
        self.judge(f"reset dialog {held} closes", seen["dialog"] is None, seen, "dialog")

    def refused_password(self, held: str = "upright", swipe: int = 130, search: int = 100) -> None:
        phone = self.phone
        phone.open(f"{self.url}/rv/go?fill=1")
        time.sleep(1)
        phone.tap_field("Confirm password")
        phone.swipe(-swipe)
        phone.tap("Update Password", search=search)
        time.sleep(1.5)
        seen = phone.settle(1)
        whole = inside(seen["message"], seen, under_header=True)
        self.judge(f"refused password {held}", whole, seen, "message", "header")

    def sideways(self) -> None:
        self.phone.open(f"{self.url}/rv/go")
        self.phone.turn_sideways()

    def zoom_and_width(self) -> None:
        reports = [json.loads(line) for line in self.phone.log.read_text().splitlines()]
        zooms = sorted({report["zoom"] for report in reports})
        # The page is 80 points lower at least while the keyboard is up.
        typing = sum(bool(r["inUse"]) and r["height"] < r["page"][1] - 80 for r in reports)
        self.result(
            "never zoomed", zooms == [1] and typing > 0, f"zooms {zooms}, {typing} reports typing"
        )
        self.result("never wider than the screen", self.widest == 0, f"{self.widest} points")

    def reset_dialog_sideways(self) -> None:
        self.reset_dialog("sideways")

    def refused_password_sideways(self) -> None:
        self.refused_password("sideways", swipe=60, search=-90)


def main() -> int:
    if len(sys.argv) < 5 or not os.environ.get("RV_PASS"):
        print(f"RV_PASS=... {__doc__.splitlines()[2].strip()}", file=sys.stderr)
        return 2
    url, log, udid, shots = sys.argv[1:5]
    try:
        phone = Phone(udid, Path(log), Path(shots))
    except Exception as error:  # noqa: BLE001
        print(f"phone-walk: INCONCLUSIVE ({type(error).__name__}: {error})")
        return 3
    walk = Walk(phone, url)
    upright = (
        walk.sign_in,
        walk.menu_and_logs,
        walk.add_instance,
        walk.reset_dialog,
        walk.refused_password,
        walk.zoom_and_width,
    )
    turned = (
        walk.sideways,
        walk.reset_dialog_sideways,
        walk.refused_password_sideways,
        walk.zoom_and_width,
    )
    for run in turned if "--sideways" in sys.argv else upright:
        walk.step(run)
    if walk.bad:
        print(f"phone-walk: FAIL ({walk.bad})")
        return 6
    if walk.lost:
        print(f"phone-walk: INCONCLUSIVE ({walk.lost})")
        return 3
    print("phone-walk: PASS")
    return 0


if __name__ == "__main__":
    sys.exit(main())
