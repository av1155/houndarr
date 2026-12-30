"""Shared by homepage.py and real-apps.py: check lines, docs examples, Docker and a visitor.

Both import it from their own folder. rv.sh exports the RV_* values it reads. Nothing here prints
a key: secrets live in $RV_TMP/NAME.key at mode 600 and reach a container on stdin.
"""

import argparse
import importlib.util
import json
import os
import subprocess
import sys
import threading
from pathlib import Path
from typing import Any

BIN = Path(os.environ["RV_BIN"])
TMP = Path(os.environ["RV_TMP"])
ART = Path(os.environ["RV_ART"])
DOCS = Path(os.environ["RV_DOCS"])
IMAGE = os.environ["RV_IMAGE"]
PREFIX = os.environ["RV_PREFIX"]

_lock = threading.Lock()
_failed: list[str] = []
_not_run: list[str] = []


def check(ok: bool, name: str, seen: object = "") -> bool:
    """Print one PASS or FAIL line and remember a failure."""
    detail = seen if isinstance(seen, str) else json.dumps(seen, default=str, ensure_ascii=False)
    detail = " ".join(detail.split())  # one line per check
    with _lock:
        if not ok:
            _failed.append(name)
        print(f"{'PASS' if ok else 'FAIL'}  {name}{': ' + detail[:400] if detail else ''}")
        sys.stdout.flush()
    return ok


def not_run(name: str, why: str) -> None:
    with _lock:
        _not_run.append(name)
        print(f"NOT RUN  {name}: {why}", flush=True)


def info(text: str) -> None:
    with _lock:
        print(f"INFO  {text}", flush=True)


def verdict(title: str) -> int:
    """Print the last line and return the exit code."""
    note = f" ({len(_not_run)} not run: {', '.join(_not_run)})" if _not_run else ""
    print(f"{title}: {'FAIL' if _failed else 'PASS'}{note}", flush=True)
    return 1 if _failed else 0


def port(offset: int) -> int:
    return int(os.environ["RV_PORT_BASE"]) + offset


def doc(page: str, heading: str, lang: str, nth: int = 1) -> str:
    """Return one code block of a docs page; a moved example ends the run with exit 2."""
    done = subprocess.run(  # noqa: S603
        [sys.executable, str(BIN / "docblock.py"), str(DOCS / page), heading, lang, str(nth)],
        capture_output=True,
        text=True,
    )
    if done.returncode:
        print(done.stderr.strip(), file=sys.stderr)
        raise SystemExit(2)
    return done.stdout


def swap(text: str, old: str, new: str, shown: str = "") -> str:
    """Replace OLD, which must stand in the docs example exactly once."""
    if text.count(old) != 1:
        print(
            f"the docs example holds {shown or old!r} {text.count(old)} times, not once",
            file=sys.stderr,
        )
        raise SystemExit(2)
    return text.replace(old, new)


def docker(*args: str, stdin: str | None = None, both: bool = False) -> str:
    """Run docker and return its output, with BOTH also what went to stderr; raise on a failure."""
    done = subprocess.run(  # noqa: S603
        ["docker", *args],  # noqa: S607
        input=stdin or "",
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT if both else subprocess.PIPE,
        text=True,
        timeout=90,
    )
    if done.returncode:
        why = done.stdout if both else done.stderr
        raise RuntimeError(f"docker {' '.join(args[:2])}: {why.strip()[-300:]}")
    return done.stdout


def logs(container: str) -> str:
    """A container's log; the app writes to stderr."""
    return docker("logs", container, both=True)


def rows(container: str, sql: str) -> list[dict[str, Any]]:
    """Read a running Houndarr's database (rvdb.py q)."""
    script = (BIN / "rvdb.py").read_text(encoding="utf-8")
    found: list[dict[str, Any]] = json.loads(
        docker("exec", "-i", container, "python", "-", "q", sql, stdin=script)
    )
    return found


def key_of(name: str) -> str:
    return (TMP / f"{name}.key").read_text(encoding="utf-8")


def save_key(name: str, key: str) -> None:
    target = TMP / f"{name}.key"
    target.unlink(missing_ok=True)
    handle = os.open(target, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    os.write(handle, key.encode())
    os.close(handle)


def load(name: str) -> Any:
    """Import a script beside this one whose file name holds a dash."""
    spec = importlib.util.spec_from_file_location(name.replace("-", "_"), BIN / f"{name}.py")
    if spec is None or spec.loader is None:
        raise SystemExit(f"{BIN / name}.py is missing")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


e2e = load("e2e-pass")


def visitor(base: str, published: int, sign_in: bool = True) -> Any:
    """One visitor (e2e-pass.py's Site) of the Houndarr at BASE, signed in unless told not to."""
    site = e2e.Site(
        argparse.Namespace(base=base, connect=f"127.0.0.1:{published}", ca="", header=[])
    )
    if sign_in:
        form = {"username": "admin", "password": os.environ["RV_PASS"]}
        status, _, _ = site.go("POST", "/login", form)
        if status != 303:
            raise RuntimeError(f"sign-in at {base} answered {status}")
    return site


def instances(site: Any) -> list[dict[str, Any]]:
    """The dashboard's own rows, one per instance."""
    status, _, body = site.go("GET", "/api/status")
    found: list[dict[str, Any]] = json.loads(body)["instances"] if status == 200 else []
    return found
