"""Walk through Houndarr on a simulated iPhone with real taps and the on-screen keyboard.

    python phone-walk.py PROXY_URL LOGFILE UDID SHOTS [--sideways]

phone-walk.sh starts Houndarr, the proxy and this. Prints PASS or FAIL per step with the numbers
the page reported, saves a picture per step, and ends with "phone-walk: PASS|FAIL". The pictures
still need a look: numbers can't tell whether something looks wrong.
"""

import os
import sys
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

from phone import Phone

Seen = dict[str, Any]

# The instance phone-walk.sh adds.
INSTANCE = "Phone"


def inside(box: list[int] | None, seen: Seen, *, under_header: bool = False) -> bool:
    top = max(0, seen["header"][1]) if under_header and seen["header"] else 0
    return bool(box) and box[0] >= top and box[1] <= seen["height"]


class Walk:
    def __init__(self, phone: Phone, url: str) -> None:
        self.phone, self.url = phone, url
        self.bad = 0
        self.count = 0

    def judge(self, what: str, ok: bool, seen: Seen, *facts: str) -> None:
        self.count += 1
        self.bad += not ok
        numbers = ", ".join(f"{fact} {seen[fact]}" for fact in ("height", *facts))
        print(f"{'PASS' if ok else 'FAIL'}  {what}: {numbers}", flush=True)
        self.phone.shot(f"{self.count:02d}-{what.replace(' ', '-')}")

    def step(self, run: Callable[[], None]) -> None:
        try:
            run()
        except RuntimeError as error:
            self.bad += 1
            print(f"FAIL  {run.__name__}: {error}", flush=True)
            self.phone.shot(f"stopped-{run.__name__}")

    def sign_in(self) -> None:
        phone = self.phone
        phone.open(f"{self.url}/rv/go")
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
        chosen = "All instances" not in seen["controls"]
        self.judge("instance filter applied", chosen, seen, "controls")

    def add_instance(self) -> None:
        phone = self.phone
        phone.open(f"{self.url}/rv/go")
        phone.tap("+ Add Instance")
        time.sleep(0.6)
        seen = phone.settle()
        self.judge("instance dialog fits", inside(seen["dialog"], seen), seen, "dialog", "controls")
        phone.tap("Name")
        seen = phone.settle()
        self.judge("name field in use", inside(seen["inUse"], seen), seen, "inUse")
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
        self.judge(f"reset dialog {held} field in use", inside(seen["inUse"], seen), seen, "inUse")
        # The red button takes no touch before both fields are filled in.
        phone.type("RESET")
        phone.tap_field("Current password")
        phone.type(os.environ["RV_PASS"])
        # Safari's address floats over the buttons while the keyboard is up.
        phone.key("Done", "done")
        time.sleep(0.8)
        for _ in range(4):
            seen = phone.settle()
            if both := {"Cancel", "Factory reset"} <= set(seen["controls"]):
                break
            phone.swipe(-90)
        self.judge(f"reset dialog {held} buttons", both, seen, "dialog", "scrolled")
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

    def reset_dialog_sideways(self) -> None:
        self.reset_dialog("sideways")

    def refused_password_sideways(self) -> None:
        self.refused_password("sideways", swipe=60, search=-90)


def main() -> int:
    if len(sys.argv) < 5 or not os.environ.get("RV_PASS"):
        print(f"RV_PASS=... {__doc__.splitlines()[2].strip()}", file=sys.stderr)
        return 2
    url, log, udid, shots = sys.argv[1:5]
    walk = Walk(Phone(udid, Path(log), Path(shots)), url)
    upright = (
        walk.sign_in,
        walk.menu_and_logs,
        walk.add_instance,
        walk.reset_dialog,
        walk.refused_password,
    )
    turned = (walk.sideways, walk.reset_dialog_sideways, walk.refused_password_sideways)
    for run in turned if "--sideways" in sys.argv else upright:
        walk.step(run)
    print(f"phone-walk: {'PASS' if not walk.bad else f'FAIL ({walk.bad})'}")
    return 1 if walk.bad else 0


if __name__ == "__main__":
    sys.exit(main())
