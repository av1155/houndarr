"""Full tier, proxies: one visitor of a proxied Houndarr, seen from its own address.

Standard library only; proxies-lib.sh runs it inside the image, one container and one address per
visitor (docker run -i --ip ... --entrypoint python IMAGE - ARGS < proxies-visitor.py).

    BASE --connect HOST:PORT [--ca FILE] ACTION

BASE is the address in the visitor's browser, --connect where the proxy listens. An IPv6 address
goes in brackets. The admin password comes from RV_PASS.

    setup                  create the admin account; prints the status (303)
    tries N [--forge HOW]  N wrong sign-ins in a row; prints their statuses on one line
    keys N [--forge HOW]   N widget requests with a wrong key; prints their statuses on one line
    body BYTES             a wrong sign-in in a form of exactly BYTES bytes; prints the status and
                           who answered: "houndarr", "proxy" or "nobody"
    log-line               sign in, then give a wrong current password in Settings, which writes
                           the visitor's address, as Houndarr sees it, to the container log

--forge adds a header a visitor can make up, with another address on every try:
    xff       X-Forwarded-For
    real-ip   X-Real-IP
    IP        X-Forwarded-For with this one address on every try
"""

import argparse
import http.client
import os
import socket
import ssl
import sys
from urllib.parse import urlencode, urlsplit


class Visitor:
    def __init__(self, args: argparse.Namespace) -> None:
        parts = urlsplit(args.base.rstrip("/"))
        self.name = parts.hostname or ""
        self.host = parts.netloc
        self.prefix = parts.path
        self.tls = parts.scheme == "https"
        where, _, port = args.connect.rpartition(":")
        self.address = (where.strip("[]"), int(port))
        self.context = ssl.create_default_context(cafile=args.ca or None) if self.tls else None
        self.cookies: dict[str, str] = {}

    def post(
        self,
        path: str,
        body: bytes = b"",
        headers: dict[str, str] | None = None,
        method: str = "POST",
    ) -> tuple[int, str]:
        """Return the status and the body of the answer; 0 if none came."""
        conn = http.client.HTTPConnection(self.name, timeout=60)
        raw = socket.create_connection(self.address, 20)
        raw.settimeout(60)
        conn.sock = (
            self.context.wrap_socket(raw, server_hostname=self.name) if self.context else raw
        )
        send = {
            "Host": self.host,
            "Content-Type": "application/x-www-form-urlencoded",
            "Content-Length": str(len(body)),
            "Connection": "close",
            **(headers or {}),
        }
        if self.cookies:
            send["Cookie"] = "; ".join(f"{k}={v}" for k, v in self.cookies.items())
            send["X-CSRF-Token"] = self.cookies.get("houndarr_csrf", "")
        conn.putrequest(method, self.prefix + path, skip_host=True, skip_accept_encoding=True)
        for key, value in send.items():
            conn.putheader(key, value)
        conn.endheaders()
        try:
            for start in range(0, len(body), 65536):
                conn.send(body[start : start + 65536])
        except OSError:
            pass  # A proxy may refuse a long body and close before it is all sent.
        try:
            answer = conn.getresponse()
            text = answer.read().decode("utf-8", "replace")
        except (OSError, http.client.HTTPException):
            return 0, ""
        for name, value in answer.getheaders():
            if name.lower() == "set-cookie":
                key, _, rest = value.partition("=")
                self.cookies[key] = rest.split(";", 1)[0]
        conn.close()
        return answer.status, text


def form(**fields: str) -> bytes:
    return urlencode(fields).encode()


def tries(visitor: Visitor, count: int, forge: str, widget: bool = False) -> str:
    wrong = form(username="admin", password="not-the-password")  # noqa: S106
    seen = []
    for number in range(count):
        made_up = f"192.0.2.{10 + number}"
        headers = {
            "": {},
            "xff": {"X-Forwarded-For": made_up},
            "real-ip": {"X-Real-IP": made_up},
        }.get(forge, {"X-Forwarded-For": forge})
        if widget:
            key = {"X-Api-Key": "not-the-key", **headers}
            seen.append(str(visitor.post("/api/v1/widget", b"", key, "GET")[0]))
        else:
            seen.append(str(visitor.post("/login", wrong, headers)[0]))
    return " ".join(seen)


def body(visitor: Visitor, size: int) -> str:
    data = form(username="admin", password="not-the-password")  # noqa: S106
    while len(data) < size:
        # Several fields: Starlette has a limit of its own for the length of one.
        data += (b"&pad=" + b"x" * 500000)[: size - len(data)]
    for _ in range(3):
        # A proxy that refuses while the form is still on its way can cut its own answer off.
        status, text = visitor.post("/login", data)
        if status:
            break
    else:
        return "0 nobody"
    # Houndarr answers with its sign-in page, or with these words when the form is too long.
    ours = "Houndarr" in text or text.strip() == "Content Too Large"
    return f"{status} {'houndarr' if ours else 'proxy'}"


def log_line(visitor: Visitor, password: str) -> str:
    status = visitor.post("/login", form(username="admin", password=password))[0]
    if status != 303:
        return f"sign-in {status}"
    new = "Another-Pass-1"
    answer = visitor.post(
        "/settings/account/password",
        form(current_password="not-the-password", new_password=new, new_password_confirm=new),  # noqa: S106
    )
    return f"sign-in 303, wrong current password {answer[0]}"


def main() -> int:
    parser = argparse.ArgumentParser(add_help=False)
    parser.add_argument("base")
    parser.add_argument("--connect", required=True)
    parser.add_argument("--ca", default="")
    parser.add_argument("action", choices=("setup", "tries", "keys", "body", "log-line"))
    parser.add_argument("number", type=int, nargs="?", default=0)
    parser.add_argument("--forge", default="")
    args = parser.parse_args()
    password = os.environ.get("RV_PASS", "")
    visitor = Visitor(args)
    try:
        if args.action == "setup":
            fields = form(username="admin", password=password, password_confirm=password)
            print(visitor.post("/setup", fields)[0])
        elif args.action == "tries":
            print(tries(visitor, args.number, args.forge))
        elif args.action == "keys":
            print(tries(visitor, args.number, args.forge, widget=True))
        elif args.action == "body":
            print(body(visitor, args.number))
        else:
            print(log_line(visitor, password))
    except OSError as exc:
        print(f"{type(exc).__name__}: {exc}")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
