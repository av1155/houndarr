"""entrypoint.sh started as root: PUID and PGID decide who runs Houndarr and who owns /data (#1086).

The script's commands are stand-ins on PATH, so no Docker is needed. They know some of
the users and groups the image ships with, and refuse a user number that is taken, the
way usermod does.  The Dockerfile's health check runs with a stand-in curl.
"""

from __future__ import annotations

import re
import subprocess
from pathlib import Path

import pytest

_REPO = Path(__file__).resolve().parents[1]
_ENTRYPOINT = _REPO / "entrypoint.sh"

# The file "appuser" holds the uid and gid of the image's own user.
_COMMANDS = {
    "id": 'read -r uid gid < appuser; if [ "$2" = appuser ]; then echo "$uid"; else echo 0; fi',
    "getent": 'case " 0 33 100 1000 65534 " in *" $2 "*) ;; *) exit 2 ;; esac',
    "groupmod": """
        [ ! -e read-only ] || exit 10
        read -r uid gid < appuser
        echo "$uid $2" > appuser""",
    "usermod": """
        [ ! -e read-only ] || exit 1
        case " 0 33 65534 " in *" $2 "*) exit 4 ;; esac
        echo "$2 $4" > appuser""",
    "mkdir": "",
    "chown": 'echo "$3 belongs to $2"',
    "tr": 'exec /usr/bin/tr "$@"',
    "gosu": """
        case "$1" in *[[:space:]]*) echo "unable to find user $1" >&2; exit 1 ;; esac
        RUNS_AS="$1"
        if [ "$1" = appuser ]; then read -r uid gid < appuser; RUNS_AS="$uid:$gid"; fi
        shift
        export RUNS_AS
        exec "$@\"""",
    "houndarr": 'echo "houndarr runs as ${RUNS_AS:-0:0}"',
}


def _start(tmp_path: Path, **ids: str) -> list[str]:
    commands = tmp_path / "bin"
    commands.mkdir()
    for name, body in _COMMANDS.items():
        command = commands / name
        command.write_text(f"#!/bin/sh\n{body}\n")
        command.chmod(0o755)
    (tmp_path / "appuser").write_text("1000 1000\n")

    result = subprocess.run(
        ["/bin/sh", str(_ENTRYPOINT), "houndarr"],
        env={"PATH": str(commands), **ids},
        cwd=tmp_path,
        capture_output=True,
        text=True,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    return result.stdout.splitlines()


def test_default_ids(tmp_path: Path) -> None:
    assert _start(tmp_path) == ["/data belongs to 1000:1000", "houndarr runs as 1000:1000"]


@pytest.mark.parametrize("read_only", [False, True], ids=["writable", "read-only"])
@pytest.mark.parametrize(
    ("puid", "pgid"),
    [
        ("1000", "1000"),
        ("1000", "100"),
        ("1000", "1001"),
        ("99", "100"),
        ("1001", "1001"),
        ("33", "33"),
        ("65534", "65534"),
    ],
)
def test_houndarr_runs_with_the_ids_that_own_the_data(
    tmp_path: Path, puid: str, pgid: str, read_only: bool
) -> None:
    if read_only:
        (tmp_path / "read-only").touch()
    assert _start(tmp_path, PUID=puid, PGID=pgid) == [
        f"/data belongs to {puid}:{pgid}",
        f"houndarr runs as {puid}:{pgid}",
    ]


@pytest.mark.parametrize(
    ("puid", "pgid", "runs_as"),
    [
        (" 1000", " 1000", "1000:1000"),
        ("99", " 100", "99:100"),
        ("1001 ", "1001", "1001:1001"),
        (" ", "", "1000:1000"),
    ],
    ids=["before-both", "before-one", "after", "only-a-space"],
)
def test_a_space_beside_an_id_is_ignored(
    tmp_path: Path, puid: str, pgid: str, runs_as: str
) -> None:
    """``PUID= 1000`` in a Compose list keeps its space."""
    assert _start(tmp_path, PUID=puid, PGID=pgid) == [
        f"/data belongs to {runs_as}",
        f"houndarr runs as {runs_as}",
    ]


def test_puid_zero_stays_root(tmp_path: Path) -> None:
    warning, started = _start(tmp_path, PUID="0", PGID="0")
    assert warning.startswith("WARNING: Running as root (PUID=0).")
    assert started == "houndarr runs as 0:0"


@pytest.mark.parametrize(
    ("env", "port"),
    [
        ({}, 8877),
        ({"HOUNDARR_PORT": "9000"}, 9000),
        ({"HOUNDARR_PORT": " 9000 "}, 9000),
        ({"HOUNDARR_PORT": ""}, 8877),
    ],
    ids=["default", "own-port", "spaces", "empty"],
)
def test_the_health_check_asks_the_port_houndarr_listens_on(
    tmp_path: Path, env: dict[str, str], port: int
) -> None:
    dockerfile = (_REPO / "Dockerfile").read_text(encoding="utf-8")
    check = re.search(r"^HEALTHCHECK .*\\\n\s+CMD (.+)$", dockerfile, re.M)
    assert check
    curl = tmp_path / "curl"
    curl.write_text('#!/bin/sh\nfor last; do :; done; echo "$last"\n')
    curl.chmod(0o755)

    result = subprocess.run(
        ["/bin/sh", "-c", check[1]],
        env={"PATH": str(tmp_path), **env},
        capture_output=True,
        text=True,
    )
    assert result.stdout == f"http://localhost:{port}/api/health\n"
