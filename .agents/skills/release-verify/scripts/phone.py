"""Touch a simulated iPhone the way a finger does, by the names of the controls on the page.

A module for phone-walk.py, phone-edit.py, phone-whatsnew.py and one-off checks: import Phone. It
needs a phone from phone.sh and Houndarr opened through phone-proxy.py, whose log says where each
control is. AXe sends the taps (`axe type` would count as a hardware keyboard, and iOS then hides
its own).
"""

import contextlib
import json
import subprocess
import time
from pathlib import Path
from typing import Any

# Safari keeps a strip along the screen's edges for its own swipe back, and a page there stays put.
EDGE = 30


class Phone:
    def __init__(self, udid: str, log: Path, shots: Path) -> None:
        self.udid, self.log, self.shots = udid, log, shots
        shots.mkdir(parents=True, exist_ok=True)
        self.origin = (0.0, 20.0)
        self.turned = False
        self.opened = 0.0
        screen = json.loads(self.axe("describe-ui"))[0]["frame"]
        self.screen = (screen["width"], screen["height"])

    def axe(self, *args: str) -> str:
        done = subprocess.run(  # noqa: S603
            ["axe", *args, "--udid", self.udid],  # noqa: S607
            capture_output=True,
            text=True,
            timeout=60,
        )
        if done.returncode:
            raise RuntimeError(f"axe {args[0]}: {(done.stderr or done.stdout).strip()[:200]}")
        return done.stdout

    def is_on(self) -> bool:
        """False only when the simulator says so, not when it can't be asked."""
        try:
            booted = subprocess.run(
                ["xcrun", "simctl", "list", "devices", "booted"],  # noqa: S607
                capture_output=True,
                text=True,
                timeout=60,
            )
        except subprocess.TimeoutExpired:
            return True
        return booted.returncode != 0 or self.udid in booted.stdout

    def last(self) -> dict[str, Any]:
        """The last report by a page opened since open(): a tab in the back can report too."""
        for line in reversed(self.log.read_text().splitlines()):
            report: dict[str, Any] = json.loads(line)
            if report["born"] >= self.opened:
                return report
        return {}

    def settle(self, quiet: float = 0.6, cap: float = 12) -> dict[str, Any]:
        """The last report once none came for `quiet` seconds."""
        end = time.time() + cap
        while time.time() < end:
            if (seen := self.last()) and time.time() - seen["t"] > quiet:
                return seen
            time.sleep(0.1)
        if not (seen := self.last()):
            raise RuntimeError("the page has reported nothing: was it opened through the proxy?")
        return seen

    def open(self, url: str) -> dict[str, Any]:
        self.opened = time.time() * 1000
        subprocess.run(  # noqa: S603
            ["xcrun", "simctl", "openurl", self.udid, url],  # noqa: S607
            check=True,
            timeout=60,
        )
        end = time.time() + 40
        while not self.last() and time.time() < end:
            time.sleep(0.2)
        return self.settle()

    def spot(self, x: float, y: float) -> tuple[int, int]:
        """Where a point of the page's visible part is for AXe.

        On some iOS versions AXe goes on counting from the upright phone's corner after a turn.
        """
        seen, (left, top) = self.last(), self.origin
        if seen["page"][0] > seen["page"][1]:
            # Sideways, Safari's address bar, 64 points at most, comes and goes. A bigger gap is the
            # keyboard's: the page reports less height then, and starts at the top.
            bar = min(self.screen) - seen["page"][1] * seen["zoom"]
            top = bar if bar < 70 else 0
        x, y = x + left, y + top
        if self.turned:
            x, y = self.upright(x, y)
        return round(x), round(y)

    def upright(self, x: float, y: float) -> tuple[float, float]:
        """A point of the turned screen, counted from the upright phone's corner."""
        return y, max(self.screen) - x

    def touch(self, x: float, y: float) -> tuple[int, int] | None:
        """Tap that point and return where the page felt it."""
        before = self.last()["taps"]
        self.tap_at(x, y)
        end = time.time() + 4
        while time.time() < end:
            if (seen := self.last())["touch"] and seen["taps"] != before:
                return seen["touch"][0], seen["touch"][1]
            time.sleep(0.1)
        return None

    def measure(self) -> None:
        """Tap an empty spot and compare: that is where the page starts on the screen.

        Do it on a page without a field in use, or the tap can land on the keyboard. A busy Mac
        can lose a tap: hence the tries.
        """
        for _ in range(3):
            seen = self.settle()
            if not seen["blank"]:
                raise RuntimeError("the page shows no empty spot to measure with")
            x, y = seen["blank"]
            # Sideways, the upright count first: if it is wrong, that tap lands off the screen.
            wide = seen["page"][0] > seen["page"][1]
            self.origin = (0.0, 20.0)
            for self.turned in (True, False) if wide else (False,):
                felt = self.touch(x, y)
                if felt and abs(felt[0] - x) < 60 and abs(felt[1] - y) < 60:
                    self.origin = (self.origin[0] + x - felt[0], self.origin[1] + y - felt[1])
                    return
        raise RuntimeError("the measuring tap did not reach the page")

    def tap_at(self, x: float, y: float) -> None:
        at = self.spot(x, y)
        self.axe("tap", "-x", str(at[0]), "-y", str(at[1]))

    def turn_sideways(self) -> None:
        """Hold the phone sideways. Only a restart turns it back: AXe loses track of it."""
        page = self.settle()["page"]
        if page[0] < page[1]:
            # AXe can call a turn failed that the page did follow.
            with contextlib.suppress(RuntimeError):
                self.axe("rotate", "left", "--timeout", "3")
            time.sleep(1)
            page = self.settle()["page"]
        if page[0] < page[1]:
            raise RuntimeError("the page did not follow the turn")
        self.measure()

    def tap(self, name: str, search: int = -220) -> dict[str, Any]:
        """Tap a control by its name; until it shows, swipe the page by `search` points.

        Inside a dialog by 100 at most: on iOS 18 a longer swipe runs on, past a low window.
        """
        for _ in range(20):
            seen = self.settle()
            if spots := [at for n, at in seen["controls"].items() if n.startswith(name)]:
                self.tap_at(*spots[0])
                time.sleep(0.4)
                return self.settle()
            self.swipe(max(-100, min(100, search)) if seen["dialog"] else search)
        raise RuntimeError(f"no control named {name!r}; the page shows {list(seen['controls'])}")

    def say_no(self) -> bool:
        """Turn down iOS's offer to save a password, which covers the page or the keyboard."""
        try:
            self.axe("tap", "--label", "Not Now")
        except RuntimeError:
            return False
        time.sleep(1)
        return True

    def tap_field(self, name: str) -> dict[str, Any]:
        """Tap a field, again if iOS answered the first tap with an offer to save passwords."""
        seen = self.tap(name)
        return self.tap(name) if self.say_no() else seen

    def swipe(self, by: int) -> dict[str, Any]:
        """Move the page by a thumb's swipe; negative moves it up."""
        seen = self.last()
        zoom, width = seen["zoom"], seen["page"][0] * seen["zoom"]
        top, bottom, x = 0.0, seen["height"] * zoom, width - EDGE
        if seen["dialog"]:
            # An open dialog moves only under a finger on it, and on a text field a finger moves
            # the cursor instead, so swipe along the dialog's edge.
            top, bottom = max(top, seen["dialog"][0] * zoom), min(bottom, seen["dialog"][1] * zoom)
            x = max(EDGE, seen["dialog"][2] * zoom + 8)
        room = round((bottom - top) * 0.7)
        by = max(min(by, room), -room)
        middle = (top + bottom) / 2
        start, end = self.spot(x, middle - by / 2), self.spot(x, middle + by / 2)
        self.axe(
            "swipe",
            *("--start-x", str(start[0]), "--start-y", str(start[1])),
            *("--end-x", str(end[0]), "--end-y", str(end[1])),
            *("--duration", "0.6"),
        )
        time.sleep(0.4)
        return self.settle()

    def keys(self) -> dict[str, tuple[int, int]]:
        """The keys of the on-screen keyboard as it is now, by name."""
        found: dict[str, tuple[int, int]] = {}

        def walk(nodes: list[Any]) -> None:
            for node in nodes:
                box, label = node.get("frame"), node.get("AXLabel")
                if box and label:
                    x, y = box["x"] + box["width"] / 2, box["y"] + box["height"] / 2
                    if self.turned and label in ("Previous", "Next", "Done"):
                        # Sideways, the bar above the keys counts from another corner than they do.
                        x, y = self.upright(x, y)
                    found.setdefault(label, (round(x), round(y)))
                walk(node.get("children") or [])

        walk(json.loads(self.axe("describe-ui")))
        return found

    def type(self, text: str) -> None:
        """Type on the on-screen keyboard, one key after the other."""
        keys = self.keys()
        if "go" not in keys and "return" not in keys:
            raise RuntimeError("the on-screen keyboard is not up")
        for sign in text:
            # From the signs, letters come back small, so shift is the second key to a capital.
            for switch in ("letters", "shift") if sign.isalpha() else ("numbers", "symbols"):
                if sign not in keys and switch in keys:
                    self.press(keys[switch])
                    keys = self.keys()
            if sign not in keys:
                raise RuntimeError(f"no key for {sign!r}")
            self.press(keys[sign])
            if "Q" in keys:
                # Capitals last for one letter.
                keys = self.keys()

    def press(self, at: tuple[int, int]) -> None:
        self.axe("tap", "-x", str(at[0]), "-y", str(at[1]), "--post-delay", "0.05")

    def key(self, *names: str) -> None:
        """Tap a key of the on-screen keyboard, or of the bar above it, by one of its names."""
        keys = self.keys()
        for name in names:
            if name in keys:
                self.press(keys[name])
                return
        raise RuntimeError(f"no key named {' or '.join(names)}")

    def shot(self, name: str) -> str:
        path = self.shots / f"{name}.png"
        self.axe("screenshot", "--output", str(path))
        return str(path)
