r"""Compare the Python packages installed in an image with the uv.lock of its commit.

    docker run --rm --entrypoint python "$RV_IMAGE" -c \
      'import importlib.metadata as m; [print(d.name, d.version) for d in m.distributions()]' \
      | python g0-lock-compare.py UV_LOCK PYTHON_VERSION

PYTHON_VERSION is the image's, such as 3.14.11: a lock can hold one package twice, split by
Python version, so each entry counts only when its markers hold for it. The control is the previous
tag's lock (git show <tag>:uv.lock), which has to differ when a dependency moved in the range.
Exit: 0 every package equals the lock, 1 one differs or is missing there, 2 bad usage or no input.
"""

import re
import sys
import tomllib
from pathlib import Path

from packaging.markers import Marker


def norm(name: str) -> str:
    return re.sub(r"[-_.]+", "-", name).lower()


def main() -> int:
    if len(sys.argv) != 3:
        print("usage: ... | python g0-lock-compare.py UV_LOCK PYTHON_VERSION", file=sys.stderr)
        return 2
    python = {
        "python_full_version": sys.argv[2],
        "python_version": ".".join(sys.argv[2].split(".")[:2]),
        "platform_python_implementation": "CPython",
    }
    locked: dict[str, set[str]] = {}
    for package in tomllib.loads(Path(sys.argv[1]).read_text(encoding="utf-8"))["package"]:
        markers = package.get("resolution-markers", [])
        if "version" in package and (
            not markers or any(Marker(marker).evaluate(python) for marker in markers)
        ):
            locked.setdefault(package["name"], set()).add(package["version"])
    installed = {
        norm(name): version
        for name, _, version in (line.strip().partition(" ") for line in sys.stdin)
        if version
    }
    if not installed:
        print("g0-lock-compare: no 'name version' line on stdin", file=sys.stderr)
        return 2
    differ = {name: v for name, v in installed.items() if locked.get(name) != {v}}
    print(f"installed {len(installed)}, equal to the lock {len(installed) - len(differ)}")
    for name, version in sorted(differ.items()):
        print(f"  {name} {version}, lock: {', '.join(sorted(locked.get(name, set()))) or 'none'}")
    return int(bool(differ))


if __name__ == "__main__":
    sys.exit(main())
