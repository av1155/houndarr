"""Full tier: one install, used the way its owner would, over HTTP. Standard library only, so it
also runs inside the image. Shared by every setup scenario.

    python e2e-pass.py BASE --mock URL [options]

BASE is the address a visitor types, URL base included, such as https://houndarr.example.com or
http://127.0.0.1:19662/houndarr. The admin password comes from RV_PASS.

    --phase first      a fresh install: setup page, admin, sign-in, connection test, an instance
                       (default), a search, the pages, the widget, sign out
    --phase again      after a restart, update or restore: the same password signs in, the instance
                       is there, its stored key still works (a search), the old log rows are there
    --mock URL         the *arr's address as Houndarr reaches it, such as http://mock:9100/sonarr
    --type TYPE        the instance type (sonarr), --key KEY its API key (rv-<type>-key), and
    --name NAME        its name in Houndarr (E2E <type>)
    --connect H:P      connect here whatever host BASE names (like curl --connect-to)
    --ca FILE          trust this certificate authority, the one the check made for itself
    --header 'N: V'    send this header with every request (repeatable)
    --proxy-auth USER  the proxy signs people in: no setup and no sign-in, USER shows in Admin
    --secure-cookies   the session cookie must carry Secure
    --no-search        stop after the connection test and the instance

One PASS or FAIL line per step, then "e2e-pass: PASS|FAIL". The connection test passes only when
the page says "Connected to" and an app's name; its refusal, "Connection failed", is a FAIL. Keys
and cookies are never printed. Exit: 0 PASS, 1 FAIL, 2 bad usage.
"""

import argparse
import http.client
import json
import os
import re
import socket
import ssl
import sys
import time
from urllib.parse import urlencode, urlsplit

FAILS: list[str] = []


def say(ok: bool, step: str, detail: str = "") -> bool:
    print(f"{'PASS' if ok else 'FAIL'}  {step}{': ' + detail if detail else ''}", flush=True)
    if not ok:
        FAILS.append(step)
    return ok


class Site:
    """One visitor: keeps cookies, sends the CSRF header, never follows a redirect by itself."""

    def __init__(self, args: argparse.Namespace) -> None:
        parts = urlsplit(args.base.rstrip("/"))
        self.https = parts.scheme == "https"
        self.host = parts.netloc
        self.prefix = parts.path.rstrip("/")
        port = parts.port or (443 if self.https else 80)
        self.addr = (parts.hostname or "", port)
        if args.connect:
            name, _, number = args.connect.rpartition(":")
            self.addr = (name, int(number))
        self.sni = parts.hostname or ""
        self.ca = args.ca or None
        self.extra = dict(h.split(": ", 1) for h in args.header)
        self.cookies: dict[str, str] = {}
        self.raw_cookies: list[str] = []

    def call(
        self,
        method: str,
        path: str,
        form: dict[str, str] | None = None,
        headers: dict[str, str] | None = None,
        anonymous: bool = False,
    ) -> tuple[int, dict[str, str], str]:
        if self.https:
            context = ssl.create_default_context(cafile=self.ca)
            context.minimum_version = ssl.TLSVersion.TLSv1_2
            conn: http.client.HTTPConnection = http.client.HTTPSConnection(
                *self.addr, timeout=30, context=context
            )
            # The certificate name follows BASE, not the address connected to.
            if self.sni != self.addr[0]:
                conn.sock = context.wrap_socket(
                    socket.create_connection(self.addr, 30), server_hostname=self.sni
                )
        else:
            conn = http.client.HTTPConnection(*self.addr, timeout=30)
        send = {"Host": self.host, "Accept": "text/html,application/json", **self.extra}
        if not anonymous and self.cookies:
            send["Cookie"] = "; ".join(f"{k}={v}" for k, v in self.cookies.items())
        if method != "GET" and "houndarr_csrf" in self.cookies:
            send["X-CSRF-Token"] = self.cookies["houndarr_csrf"]
        body = None
        if form is not None:
            body = urlencode(form)
            send["Content-Type"] = "application/x-www-form-urlencoded"
        send.update(headers or {})
        conn.request(method, path, body=body, headers=send)
        answer = conn.getresponse()
        text = answer.read().decode("utf-8", "replace")
        for name, value in answer.getheaders():
            if name.lower() == "set-cookie" and not anonymous:
                self.raw_cookies.append(value)
                key, _, rest = value.partition("=")
                if re.search(r"max-age=0|expires=Thu, 01 Jan 1970", value, re.I):
                    self.cookies.pop(key, None)
                else:
                    self.cookies[key] = rest.split(";", 1)[0]
        conn.close()
        return answer.status, {k.lower(): v for k, v in answer.getheaders()}, text

    def go(
        self, method: str, path: str, *rest: object, **kw: object
    ) -> tuple[int, dict[str, str], str]:
        return self.call(method, self.prefix + path, *rest, **kw)  # type: ignore[arg-type]


def reachable(site: Site) -> bool:
    end, last = time.monotonic() + 60, ""
    while time.monotonic() < end:
        try:
            status, _, body = site.go("GET", "/api/health")
            last = f"{status} {body[:60]}"
            if status == 200 and json.loads(body) == {"status": "ok"}:
                return say(True, "health", "answers ok")
        except (OSError, ValueError, http.client.HTTPException) as exc:
            last = f"{type(exc).__name__}: {exc}"
        time.sleep(1)
    return say(False, "health", last)


def rows(site: Site) -> list[dict[str, object]]:
    status, _, body = site.go("GET", "/api/logs?limit=500")
    return json.loads(body) if status == 200 else []


def search(site: Site, instance: int, before: int) -> None:
    status, _, body = site.go("POST", f"/api/instances/{instance}/run-now")
    say(status == 202, "run now", f"{status} {body[:80]}")
    end, hit = time.monotonic() + 100, None
    while time.monotonic() < end and hit is None:
        hit = next(
            (
                r
                for r in rows(site)
                if r.get("instance_id") == instance
                and r.get("action") == "searched"
                and int(str(r.get("id", 0))) > before
            ),
            None,
        )
        time.sleep(2)
    say(hit is not None, "a search reaches the app", str(hit and hit.get("item_label")))


def main() -> int:
    p = argparse.ArgumentParser(add_help=False)
    p.add_argument("base")
    p.add_argument("--mock", required=True)
    p.add_argument("--phase", choices=("first", "again"), default="first")
    p.add_argument("--type", default="sonarr")
    p.add_argument("--key", default="")
    p.add_argument("--name", default="")
    p.add_argument("--connect", default="")
    p.add_argument("--ca", default="")
    p.add_argument("--header", action="append", default=[])
    p.add_argument("--proxy-auth", default="")
    p.add_argument("--secure-cookies", action="store_true")
    p.add_argument("--no-search", action="store_true")
    args = p.parse_args()
    password = os.environ.get("RV_PASS", "")
    if not password:
        print("e2e-pass: RV_PASS is not set", file=sys.stderr)
        return 2
    name = args.name or f"E2E {args.type}"
    key = args.key or f"rv-{args.type}-key"
    site = Site(args)
    if not reachable(site):
        print("e2e-pass: FAIL")
        return 1

    if not args.proxy_auth:
        status, head, _ = site.go("GET", "/")
        where = urlsplit(head.get("location", "")).path
        want = site.prefix + ("/setup" if args.phase == "first" else "/login")
        say(
            status in (302, 303, 307) and where == want, "a visitor is sent to", f"{status} {where}"
        )
        if args.phase == "first":
            status, _, page = site.go("GET", "/setup")
            say(status == 200 and "password_confirm" in page, "setup page", str(status))
            form = {"username": "admin", "password": password, "password_confirm": password}
            status, head, _ = site.go("POST", "/setup", form)
            say(status == 303, "admin account created", f"{status} {head.get('location', '')}")
        site.cookies.clear()
        status, _, _ = site.go("POST", "/login", {"username": "admin", "password": password + "x"})
        say(
            status == 401 and "houndarr_session" not in site.cookies,
            "wrong password refused",
            str(status),
        )
        status, _, _ = site.go("POST", "/login", {"username": "admin", "password": password})
        say(status == 303 and "houndarr_session" in site.cookies, "sign-in", str(status))
        cookie = next((c for c in site.raw_cookies if c.startswith("houndarr_session=")), "")
        flags = cookie.split(";", 1)[-1].lower()
        say("httponly" in flags, "session cookie is HttpOnly")
        say(
            ("secure" in flags) == args.secure_cookies,
            "Secure flag",
            "set" if "secure" in flags else "not set",
        )

    status, _, page = site.go("GET", "/")
    say(status == 200, "dashboard", str(status))
    assets = [
        a for a in re.findall(r'(?:href|src)="([^"]+\.(?:css|js)[^"]*)"', page) if "://" not in a
    ]
    broken = []
    for asset in assets:
        path = asset if asset.startswith("/") else f"{site.prefix}/{asset}"
        code, head, text = site.call("GET", path.replace("&amp;", "&"))
        kind = head.get("content-type", "")
        if code != 200 or not re.search(r"css|javascript", kind) or not text:
            broken.append(f"{path} {code} {kind}")
    say(
        bool(assets) and not broken,
        "styles and scripts load",
        f"{len(assets)} files" if not broken else "; ".join(broken),
    )
    outside = [a for a in assets if site.prefix and not a.startswith(site.prefix + "/")]
    say(
        not outside,
        "links stay under the URL base",
        ", ".join(outside[:3]) or (site.prefix or "none set"),
    )

    if args.phase == "first":
        test = {"type": args.type, "url": args.mock, "api_key": key}
        status, _, body = site.go("POST", "/settings/instances/test-connection", test)
        text = re.sub(r"<[^>]+>", " ", body)
        say(
            status == 200 and re.search(r"\bConnected to \w", text) is not None,
            "connection test",
            " ".join(text.split())[:140],
        )
        form = {
            "name": name,
            "type": args.type,
            "url": args.mock,
            "api_key": key,
            "connection_verified": "true",
            "sonarr_search_mode": "episode",
            "search_order": "random",
            "missing_enabled": "on",
            "batch_size": "2",
            "sleep_interval_mins": "1",
            "hourly_cap": "0",
            "cooldown_days": "14",
            "cutoff_batch_size": "1",
            "cutoff_hourly_cap": "1",
            "cutoff_cooldown_days": "21",
            "upgrade_batch_size": "1",
            "upgrade_hourly_cap": "1",
            "upgrade_cooldown_days": "90",
            "post_release_grace_hrs": "0",
            "queue_limit": "0",
        }
        status, _, body = site.go("POST", "/settings/instances", form)
        note = "" if status == 200 else " ".join(re.sub(r"<[^>]+>", " ", body).split())[:200]
        say(status == 200, "instance added", f"{status} {note}")

    status, _, body = site.go("GET", "/api/status")
    known = json.loads(body).get("instances", []) if status == 200 else []
    mine = next((i for i in known if i.get("name") == name), None)
    say(mine is not None, "instance shows on the dashboard", name)
    old = rows(site)
    if args.phase == "again":
        had = [r for r in old if r.get("action") == "searched"]
        say(bool(had), "earlier searches are still in the logs", str(len(had)))
    if mine is not None and not args.no_search:
        search(
            site,
            int(str(mine["id"])),
            max([int(str(r["id"])) for r in old] or [0]) if args.phase == "again" else 0,
        )

    for path in ("/logs", "/settings", "/settings/help"):
        status, _, page = site.go("GET", path)
        say(status == 200, f"page {path}", str(status))
        if path == "/settings" and args.proxy_auth:
            say(args.proxy_auth in page, "Admin shows the signed-in name", args.proxy_auth)

    if args.phase == "first":
        status, _, body = site.go("POST", "/settings/api-key/generate")
        found = re.search(r"hndarr_[A-Za-z0-9_-]+", body)
        if say(status == 200 and found is not None, "widget key generated", str(status)):
            token = found.group(0) if found else ""
            status, _, body = site.go("GET", "/api/v1/widget", None, {"X-Api-Key": token}, True)
            totals = json.loads(body).get("totals", {}) if status == 200 else {}
            say(
                status == 200 and "eligible" in totals,
                "widget answers with its key",
                f"{status} {json.dumps(totals)[:160]}",
            )
        status, _, _ = site.go("GET", "/api/v1/widget", None, None, True)
        say(status == 401, "widget refuses without a key", str(status))

    if not args.proxy_auth:
        status, _, _ = site.go("POST", "/logout")
        code, head, _ = site.go("GET", "/")
        say(
            status in (200, 302, 303) and code in (302, 303, 307),
            "sign out",
            f"{status}, then {code}",
        )
    print(f"e2e-pass: {'FAIL (' + ', '.join(FAILS) + ')' if FAILS else 'PASS'}")
    return 1 if FAILS else 0


if __name__ == "__main__":
    sys.exit(main())
