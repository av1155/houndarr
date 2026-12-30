"""The next release's What's-new window on the simulated iPhone: opens, fits, scrolls, closes once.

    python phone-whatsnew.py PROXY_URL LOGFILE UDID SHOTS

phone-whatsnew.sh starts the server, phone-proxy.py and this. The dashboard behind the window has
to be taller than the screen, since the last swipe checks that the page scrolls again.
Prints one PASS or FAIL line per check. Exit: 0 all pass, 3 a step could not be taken, 6 FAIL.
"""

import contextlib
import sys
import time
from pathlib import Path
from typing import Any

from phone import Phone

BUTTONS = {"Close changelog", "Don't show again", "Got it"}


class Window:
    def __init__(self, phone: Phone, url: str) -> None:
        self.phone, self.url = phone, url
        self.bad = 0

    def judge(self, what: str, ok: bool, *facts: object) -> None:
        self.bad += not ok
        print(f"{'PASS' if ok else 'FAIL'}  {what}:", *facts, flush=True)

    def thumb(self, by: int) -> dict[str, Any]:
        """Swipe in the middle: the window is as wide as the phone, whose edge Safari keeps."""
        phone = self.phone
        seen = phone.last()
        top, bottom, left, right = seen["dialog"]
        middle, x = (max(0, top) + min(seen["height"], bottom)) / 2, (left + right) / 2
        start, end = phone.spot(x, middle - by / 2), phone.spot(x, middle + by / 2)
        phone.axe(
            "swipe",
            *("--start-x", str(start[0]), "--start-y", str(start[1])),
            *("--end-x", str(end[0]), "--end-y", str(end[1])),
            *("--duration", "0.6"),
        )
        time.sleep(0.4)
        return phone.settle()

    def run(self) -> None:
        phone = self.phone
        phone.open(f"{self.url}/rv/go?to=/")
        end = time.time() + 15
        while time.time() < end and not phone.last().get("dialog"):
            time.sleep(0.2)
        seen = phone.settle(1)
        phone.shot("whatsnew-open")
        box = seen["dialog"]
        self.judge("opens by itself", box is not None, box)
        if box is None:
            return
        # The empty spot this taps lies in the window; a tap beside the window would close it.
        phone.measure()
        seen = phone.settle()
        width, height = seen["page"][0], seen["height"]
        fits = box[0] >= 0 and box[1] <= height + 1 and box[2] >= 0 and box[3] <= width + 1
        self.judge("fits the screen", fits, box, "in", [width, height])
        plain = (seen["zoom"], seen["wider"])
        self.judge("no zoom, no sideways scroll", plain == (1, 0), plain)
        missing = BUTTONS - set(seen["whole"])
        self.judge("its buttons are whole", not missing, "missing", sorted(missing))
        for swipes in range(1, 61):
            before = phone.last()["scrolled"]
            seen = self.thumb(-240)
            if swipes % 4 == 0:
                phone.shot(f"whatsnew-mid-{swipes:02d}")
            if seen["scrolled"] == before:
                break
        phone.shot("whatsnew-end")
        at_end = seen["cutOff"] - seen["scrolled"] <= 1
        self.judge("scrolls to its end", at_end, seen["scrolled"], "of", seen["cutOff"], swipes)
        phone.tap("Got it")
        time.sleep(1)
        seen = phone.settle(1)
        self.judge("Got it closes it", seen["dialog"] is None, seen["dialog"])
        top = seen["page"][2]
        seen = phone.swipe(-200)
        self.judge("the page scrolls again", seen["page"][2] > top, top, "to", seen["page"][2])
        phone.open(f"{self.url}/rv/go?to=/settings")
        time.sleep(4)
        seen = phone.settle(1)
        phone.shot("whatsnew-not-again")
        closed = seen["dialog"] is None and seen["path"] == "/settings"
        self.judge("stays closed on the next page", closed, seen["path"], seen["dialog"])


def main() -> int:
    if len(sys.argv) != 5:
        print("usage: phone-whatsnew.py PROXY_URL LOGFILE UDID SHOTS", file=sys.stderr)
        return 2
    url, log, udid, shots = sys.argv[1:5]
    window = Window(Phone(udid, Path(log), Path(shots)), url)
    try:
        window.run()
    except Exception as error:  # noqa: BLE001
        print(f"phone-whatsnew: stopped ({type(error).__name__}: {error})")
        with contextlib.suppress(Exception):
            window.phone.shot("whatsnew-stopped")
        return 6 if window.bad else 3
    return 6 if window.bad else 0


if __name__ == "__main__":
    sys.exit(main())
