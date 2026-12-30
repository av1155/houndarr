"""Hold requests open against Houndarr from inside its own container.

    docker exec -i -e RV_PASS CONTAINER python -u - MODE [MODE ...] < open-request.py

Modes, all held at once:
    test=URL   a connection test of a Sonarr at URL
    save=URL   an Add Instance save of a Sonarr named 'Cut Off' at URL
    form       half of a /login form, never completed
    pages      no request to hold: ask /api/health and /login every 0.5 s and print how long
               each took, until the others have ended or one gets no answer
Signs in as admin with RV_PASS for test and save. Prints "holding ..." when a request is sent and
its status, seconds and text when it is answered or cut off; it prints no password. It ends when
every held request has ended, or with the container. PORT in the environment asks that port
instead of 8877, for a try outside a container.
"""

import http.client
import os
import socket
import sys
import threading
import time
from urllib.parse import urlencode

PORT = int(os.environ.get("PORT", "8877"))
FORM = "application/x-www-form-urlencoded"
START = time.monotonic()


def say(text: str) -> None:
    # One write, so two threads never share a line.
    sys.stdout.write(f"{time.monotonic() - START:6.2f}s {text}\n")
    sys.stdout.flush()


def sign_in() -> dict[str, str]:
    conn = http.client.HTTPConnection("127.0.0.1", PORT, timeout=30)
    body = urlencode({"username": "admin", "password": os.environ["RV_PASS"]})
    conn.request("POST", "/login", body, {"Content-Type": FORM})
    answer = conn.getresponse()
    answer.read()
    cookies = dict(
        line.split(";")[0].split("=", 1) for line in answer.headers.get_all("set-cookie") or []
    )
    say(f"sign-in answered {answer.status}")
    return {
        "Cookie": "; ".join(f"{name}={value}" for name, value in cookies.items()),
        "X-CSRF-Token": cookies.get("houndarr_csrf", ""),
        "HX-Request": "true",
        "Content-Type": FORM,
    }


def post(name: str, path: str, fields: dict[str, str], headers: dict[str, str]) -> None:
    conn = http.client.HTTPConnection("127.0.0.1", PORT, timeout=120)
    conn.request("POST", path, urlencode(fields), headers)
    say(f"holding {name}")
    sent = time.monotonic()
    try:
        answer = conn.getresponse()
        text = answer.read().decode(errors="replace")
        say(f"{name}: {answer.status} after {time.monotonic() - sent:.1f} s: {text[:300]}")
    except (OSError, http.client.HTTPException) as exc:
        say(f"{name}: cut off after {time.monotonic() - sent:.1f} s ({type(exc).__name__})")


def half_form() -> None:
    client = socket.create_connection(("127.0.0.1", PORT))
    client.sendall(
        b"POST /login HTTP/1.1\r\nHost: x\r\nContent-Type: application/x-www-form-urlencoded\r\n"
        b"Content-Length: 1000\r\n\r\nusername=a"
    )
    say("holding form")
    sent = time.monotonic()
    try:
        first = client.recv(200).split(b"\r\n")[0].decode(errors="replace")
        say(f"form: ended after {time.monotonic() - sent:.1f} s with {first!r}")
    except OSError as exc:
        say(f"form: cut off after {time.monotonic() - sent:.1f} s ({type(exc).__name__})")


def pages(stop: threading.Event) -> None:
    while not stop.wait(0.5):
        for path in ("/api/health", "/login"):
            sent = time.monotonic()
            try:
                conn = http.client.HTTPConnection("127.0.0.1", PORT, timeout=60)
                conn.request("GET", path)
                answer = conn.getresponse()
                answer.read()
            except (OSError, http.client.HTTPException) as exc:
                say(f"page {path}: no answer ({type(exc).__name__}); no more asked")
                return
            say(f"page {path}: {answer.status} in {time.monotonic() - sent:.2f} s")


def main(modes: list[str]) -> int:
    headers = sign_in() if any(m.startswith(("test=", "save=")) for m in modes) else {}
    threads = []
    for mode in modes:
        kind, _, url = mode.partition("=")
        fields = {"type": "sonarr", "url": url, "api_key": "rv-sonarr-key"}
        if kind == "test":
            args = ("test", "/settings/instances/test-connection", fields, headers)
            threads.append(threading.Thread(target=post, args=args))
        elif kind == "save":
            fields |= {"name": "Cut Off", "connection_verified": "true"}
            threads.append(
                threading.Thread(target=post, args=("save", "/settings/instances", fields, headers))
            )
        elif kind == "form":
            threads.append(threading.Thread(target=half_form))
        elif kind != "pages":
            print(f"unknown mode {mode!r}", file=sys.stderr)
            return 2
    stop = threading.Event()
    watcher = threading.Thread(target=pages, args=(stop,))
    for thread in threads:
        thread.start()
    if "pages" in modes:
        watcher.start()
    for thread in threads:
        thread.join()
    stop.set()
    if "pages" in modes:
        watcher.join()
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
