"""Send a Houndarr container a second Ctrl-C inside uvicorn's shutdown window.

    python docker-ctrlc.py CONTAINER SINCE [api|cli]

SINCE is the UTC time saved right before the container started (rv_since, or the file the
caller wrote before rv_run); earlier boots' lines are skipped. Follows
`docker logs -f --since SINCE CONTAINER`, sends SIGINT, waits for uvicorn's "Shutting down"
(at most 30 s, ending early when the stream ends because the container stopped), then sends
SIGINT again. api (the default) signals through the Docker API socket, which is
faster than the CLI: the socket named by DOCKER_HOST when it is unix://, else
/var/run/docker.sock. cli uses `docker kill -s INT`; api falls back to it when no socket
exists. Prints UTC-stamped events, whether uvicorn started its graceful shutdown anyway
("Waiting for application shutdown." after SIGINT 1 means the second SIGINT came too late:
repeat on a fresh boot), and every line after the first SIGINT, then waits up to 60 s for the
log stream to end.

Exit: 0 when the second SIGINT was delivered in time (API 204 or CLI exit 0) and the stream
ended, 1 otherwise, 2 on bad arguments or a CONTAINER outside RV_PREFIX. Judge the container's
exit code with rv_exit afterwards.
"""

import http.client
import os
import queue
import socket
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import IO
from urllib.parse import quote

SHUTDOWN_MARKERS = ("Waiting for application shutdown.", "Application shutdown complete.")


class _UnixConnection(http.client.HTTPConnection):
    def __init__(self, sock_path: str) -> None:
        super().__init__("localhost", timeout=5)
        self._sock_path = sock_path

    def connect(self) -> None:
        self.sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.sock.settimeout(5)
        self.sock.connect(self._sock_path)


def _stamp(t0: float, event: str) -> None:
    now = time.time()
    clock = time.strftime("%H:%M:%S", time.gmtime(now))
    print(f"{clock}.{int(now % 1 * 1000):03d}Z +{now - t0:.3f}s {event}", flush=True)


def _socket_path() -> str | None:
    host = os.environ.get("DOCKER_HOST", "")
    candidate = host[len("unix://") :] if host.startswith("unix://") else "/var/run/docker.sock"
    return candidate if Path(candidate).exists() else None


def _sigint(container: str, mode: str, sock_path: str | None) -> str:
    if mode == "cli" or sock_path is None:
        # Fixed argv, no shell: the docker CLI with the container name as one argument.
        done = subprocess.run(  # noqa: S603
            ["docker", "kill", "-s", "INT", container],  # noqa: S607
            capture_output=True,
            text=True,
            check=False,
            timeout=15,
        )
        return f"cli rc={done.returncode} {done.stdout.strip()}{done.stderr.strip()}"
    conn = _UnixConnection(sock_path)
    try:
        conn.request("POST", f"/containers/{quote(container, safe='')}/kill?signal=SIGINT")
        resp = conn.getresponse()
        body = resp.read().decode(errors="replace").strip()
    finally:
        conn.close()
    return f"api HTTP {resp.status} {body}"


def _pump(stream: IO[str] | None, lines: queue.Queue[str]) -> None:
    if stream is None:
        return
    for line in stream:
        lines.put(line.rstrip("\n"))


def _drain(lines: queue.Queue[str]) -> list[str]:
    out = []
    while not lines.empty():
        out.append(lines.get_nowait())
    return out


def main() -> int:
    if len(sys.argv) < 3 or (len(sys.argv) > 3 and sys.argv[3] not in ("api", "cli")):
        print("usage: python docker-ctrlc.py CONTAINER SINCE [api|cli]", file=sys.stderr)
        return 2
    container, since = sys.argv[1], sys.argv[2]
    mode = sys.argv[3] if len(sys.argv) > 3 else "api"
    prefix = os.environ.get("RV_PREFIX", "")
    if not prefix or not container.startswith(prefix):
        print(
            f"docker-ctrlc.py: CONTAINER must start with RV_PREFIX ({prefix or 'unset'})",
            file=sys.stderr,
        )
        return 2
    sock_path = _socket_path()
    t0 = time.time()
    if mode == "api" and sock_path is None:
        _stamp(t0, "no Docker API socket found; using the CLI")

    lines: queue.Queue[str] = queue.Queue()
    # Fixed argv, no shell: the docker CLI with the run's own container name and time.
    follower = subprocess.Popen(  # noqa: S603
        ["docker", "logs", "-f", "--since", since, container],  # noqa: S607
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
    )
    reader = threading.Thread(target=_pump, args=(follower.stdout, lines), daemon=True)
    reader.start()
    time.sleep(1.0)
    backlog = _drain(lines)
    _stamp(t0, f"following {container} since {since}; {len(backlog)} earlier lines skipped")
    if not reader.is_alive():
        _stamp(t0, "the log stream ended before the first SIGINT: is the container running?")
        return 1

    _stamp(t0, "SIGINT 1: " + _sigint(container, mode, sock_path))
    seen: list[str] = []
    found = False
    second = ""
    deadline = time.time() + 30
    while time.time() < deadline:
        try:
            line = lines.get(timeout=0.02)
        except queue.Empty:
            # The stream ends when the container stops; nothing more can arrive.
            if not reader.is_alive() and lines.empty():
                break
            continue
        seen.append(line)
        if "Shutting down" in line:
            found = True
            break
    if found:
        _stamp(t0, "'Shutting down' seen in the log stream")
        seen.extend(_drain(lines))
        before = list(seen)
        second = _sigint(container, mode, sock_path)
        _stamp(t0, "SIGINT 2: " + second)
    else:
        before = list(seen)
        if reader.is_alive():
            _stamp(t0, "'Shutting down' not seen within 30 s; no second SIGINT")
        else:
            _stamp(t0, "the log stream ended before 'Shutting down'; no second SIGINT")

    deadline = time.time() + 60
    while time.time() < deadline and (reader.is_alive() or not lines.empty()):
        try:
            seen.append(lines.get(timeout=0.1))
        except queue.Empty:
            continue
    ended = not reader.is_alive()
    _stamp(t0, f"log stream ended: {ended}")
    follower.kill()
    follower.wait(timeout=10)
    for marker in SHUTDOWN_MARKERS:
        print(f"before SIGINT 2 the stream had {marker!r}: {any(marker in x for x in before)}")
    # uvicorn logs this line only when it starts the graceful lifespan shutdown, which it
    # skips once a second signal has set force_exit; seeing it means SIGINT 2 came too late.
    late = found and any("Waiting for application shutdown." in x for x in seen)
    if late:
        print("docker-ctrlc: the graceful shutdown started before SIGINT 2; repeat on a fresh boot")
    delivered = second.startswith(("api HTTP 204", "cli rc=0 "))
    if found and not delivered:
        print("docker-ctrlc: SIGINT 2 was not delivered; repeat on a fresh boot")
    print("lines after the first SIGINT:")
    for line in seen:
        print("  | " + line[:160])
    ok = delivered and ended and not late
    print(f"docker-ctrlc: {'DONE' if ok else 'INCOMPLETE'}")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
