"""Send a native Houndarr server a second Ctrl-C inside uvicorn's shutdown window.

    python ctrlc.py LOG PID [PID ...]

LOG is the file the server's stdout and stderr go to; PID is the server process, or for
--dev both the reloader and the worker, since a terminal Ctrl-C reaches the whole process
group. Sends SIGINT to every PID, polls LOG every 1 ms for uvicorn's "Shutting down" (at most
30 s, ending early once every PID has ended), then sends SIGINT again to the PIDs still alive
(the window is about 0.1 s). Prints UTC-stamped events, the log lines written before the
second SIGINT, whether uvicorn started its graceful shutdown anyway ("Waiting for application
shutdown." after SIGINT 1 means the second signal came too late: repeat the run), and waits
up to 60 s for every PID to end. A zombie counts as ended: in --dev the exited worker
stays defunct until the reloader exits.

Exit: 0 when the second SIGINT went out and every PID ended, 1 otherwise, 2 on bad arguments.
Signals only the PIDs given.
"""

import os
import signal
import subprocess
import sys
import time
from pathlib import Path

SHUTDOWN_MARKERS = ("Waiting for application shutdown.", "Application shutdown complete.")


def _stamp(t0: float, event: str) -> None:
    now = time.time()
    clock = time.strftime("%H:%M:%S", time.gmtime(now))
    print(f"{clock}.{int(now % 1 * 1000):03d}Z +{now - t0:.3f}s {event}", flush=True)


def _exists(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    return True


def _alive(pid: int) -> bool:
    if not _exists(pid):
        return False
    # kill -0 succeeds on a zombie, so ask ps for the state; too slow for the 0.1 s window.
    # Fixed argv, no shell: ps from the system PATH with a numeric pid.
    done = subprocess.run(  # noqa: S603
        ["ps", "-o", "stat=", "-p", str(pid)],  # noqa: S607
        capture_output=True,
        text=True,
        check=False,
    )
    state = done.stdout.strip()
    if done.returncode != 0 or not state:
        return _exists(pid)
    return not state.startswith("Z")


def _wait_for_shutdown_line(
    log: Path, offset: int, cap: float, pids: list[int]
) -> tuple[bool, bytes]:
    seen = b""
    deadline = time.time() + cap
    with log.open("rb") as f:
        f.seek(offset)
        while time.time() < deadline:
            chunk = f.read()
            if chunk:
                seen += chunk
                if b"Shutting down" in seen:
                    return True, seen + f.read()
            elif not any(_exists(pid) for pid in pids):
                seen += f.read()
                return b"Shutting down" in seen, seen
            else:
                time.sleep(0.001)
    return False, seen


def main() -> int:
    if len(sys.argv) < 3:
        print("usage: python ctrlc.py LOG PID [PID ...]", file=sys.stderr)
        return 2
    log = Path(sys.argv[1])
    try:
        pids = [int(p) for p in sys.argv[2:]]
    except ValueError:
        print("ctrlc.py: every PID must be a number", file=sys.stderr)
        return 2
    if not log.is_file():
        print(f"ctrlc.py: no log file at {log}", file=sys.stderr)
        return 2
    t0 = time.time()
    offset = log.stat().st_size

    missing = [pid for pid in pids if not _exists(pid)]
    if missing:
        print(f"ctrlc.py: no process {missing}; nothing signalled", file=sys.stderr)
        return 1
    for pid in pids:
        os.kill(pid, signal.SIGINT)
    _stamp(t0, f"SIGINT 1 sent to {pids}")

    found, seen = _wait_for_shutdown_line(log, offset, 30.0, pids)
    sent: list[int] = []
    if found:
        _stamp(t0, "'Shutting down' seen in the log")
        sent = [pid for pid in pids if _exists(pid)]
        for pid in sent:
            os.kill(pid, signal.SIGINT)
        _stamp(t0, f"SIGINT 2 sent to {sent}")
    elif not any(_exists(pid) for pid in pids):
        _stamp(t0, "every PID ended before 'Shutting down' was seen; no second SIGINT")
    else:
        _stamp(t0, "'Shutting down' not seen within 30 s; no second SIGINT")

    text = seen.decode(errors="replace")
    print("log lines written before the second SIGINT:")
    for line in text.splitlines():
        print("  | " + line[:160])
    for marker in SHUTDOWN_MARKERS:
        print(f"before SIGINT 2, log had {marker!r}: {marker in text}")

    end = time.time() + 60
    while time.time() < end and any(_alive(pid) for pid in pids):
        time.sleep(0.05)
    left = [pid for pid in pids if _alive(pid)]
    _stamp(t0, f"ended: {[pid for pid in pids if pid not in left]}; still alive: {left}")
    # uvicorn logs this line only when it starts the graceful lifespan shutdown, which it
    # skips once a second signal has set force_exit; seeing it means SIGINT 2 came too late.
    after = log.read_bytes()[offset:].decode(errors="replace")
    late = found and "Waiting for application shutdown." in after
    if late:
        print("ctrlc: the graceful shutdown started before SIGINT 2; repeat the run")
    ok = found and bool(sent) and not left and not late
    print(f"ctrlc: {'DONE' if ok else 'INCOMPLETE'}")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
