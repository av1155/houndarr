"""entrypoint.sh started as root: PUID and PGID decide who runs Houndarr and who owns /data (#1086).

The script's commands are stand-ins on PATH, so no Docker is needed. They know some of
the users and groups the image ships with, and refuse a user number that is taken, the
way usermod does.
"""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

_ENTRYPOINT = Path(__file__).resolve().parents[1] / "entrypoint.sh"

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
    "gosu": """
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


def test_puid_zero_stays_root(tmp_path: Path) -> None:
    warning, started = _start(tmp_path, PUID="0", PGID="0")
    assert warning.startswith("WARNING: Running as root (PUID=0).")
    assert started == "houndarr runs as 0:0"
