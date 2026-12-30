"""Full tier, sso: one visitor of a Houndarr behind a real sign-in provider, over HTTPS.

Standard library only. sso-provider.sh and sso-config.sh call it; each PART prints one line per
check and exits 0 when none failed:

    PASS  what was checked: what was seen
    FAIL  the same

    python sso-visit.py PART --provider NAME --port PORT --ca FILE --jar FILE [options]

PARTS
    authentik-setup  what the docs page asks for in authentik's admin panel, through its API: a
                     proxy provider in forward auth mode, an application, an outpost, test users.
                     Writes the outpost's token to --out (mode 600)
    route            wait until the proxy passes requests on to Houndarr (with --jar, signed in)
    signin           a visitor without a session is sent to the provider, a wrong password gets
                     nowhere, the right one opens the page first asked for with the user's name
    astray           the same sign-in while oauth2-proxy runs without the page's --whitelist-domain:
                     the visitor lands on the dashboard, whatever page was asked for
    pass             e2e-pass.py with this visitor's cookies, --phase first or again; --builtin
                     when Houndarr has its own sign-in again
    mode             every row of the page's table "What changes in proxy mode", the widget, and
                     headers a visitor or another container makes up
    open             the page's lines that let the widget's path by: it answers its key at the
                     public address, and nothing else opens with it
    names            user names with accents and in another alphabet: Admin shows them, a factory
                     reset asks for them
    signout          the provider's own sign-out closes Houndarr too
    back             built-in sign-in again: the setup page, the kept instance
    forge            control characters in addresses and names never start a log line

Every name under example.com is reached at 127.0.0.1:PORT, so the addresses in the docs are used
as they are. Requests "straight to port 8877" run inside a container next to Houndarr (--inside,
on the proxy's network) or on another network (--outside). The test users' password is RV_PASS;
--shows says whether Houndarr's header holds their name or their email address.
Cookies, tokens and keys are never printed; addresses are printed without their query.
"""

import argparse
import html
import http.client
import http.cookiejar
import importlib.util
import json
import os
import re
import socket
import ssl
import subprocess
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, quote, urlencode, urljoin, urlsplit
from urllib.request import Request

DOMAIN = ".example.com"
HOME = "houndarr.example.com"
AUTHENTIK = "authentik.example.com"
AUTHELIA = "auth.example.com"
DEX = "dex.example.com"
LOGIN_HOST = {
    "authentik": AUTHENTIK,
    "authelia": AUTHELIA,
    "oauth2-proxy": DEX,
    "nginx": AUTHELIA,
    "caddy": AUTHELIA,
    "nginx-authentik": AUTHENTIK,
    "nginx-oauth2-proxy": DEX,
}
# Behind Nginx these two send a visitor to an address of their own on Houndarr's name first.
DOOR = {
    "nginx-authentik": "/outpost.goauthentik.io/start",
    "nginx-oauth2-proxy": "/oauth2/sign_in",
}
# Dex asks for the email address; the others for the user name.
MAIL = {
    "rvalice": "rvalice@example.com",
    "andré": "andre@example.com",
    "niccolà": "niccola@example.com",
    "用户": "yonghu@example.com",
}
FOREIGN = [name for name in MAIL if not name.isascii()]
ROWS = {
    "Login and setup",
    "Logout",
    "Admin > Security",
    "Admin > Updates",
    "Admin > Maintenance",
    "Admin > Danger zone",
    "Factory reset redirect",
    "`/api/health`",
    "`/api/v1/widget`",
    "CSRF",
    "Startup",
}
WIDGET = "/api/v1/widget"
GUIDES = Path(os.environ["RV_DOCS"])
MOVED = (301, 302, 303, 307, 308)
FAILS: list[str] = []


class SiteError(Exception):
    """The visitor ended up somewhere no check expects."""


def say(ok: bool, what: str, seen: object = "") -> bool:
    print(f"{'PASS' if ok else 'FAIL'}  {what}{f': {seen}' if seen != '' else ''}", flush=True)
    if not ok:
        FAILS.append(what)
    return ok


def words(page: str) -> str:
    return " ".join(html.unescape(re.sub(r"<[^>]+>", " ", page)).split())


@dataclass
class Answer:
    status: int
    headers: list[tuple[str, str]]
    body: str
    url: str = ""
    trail: list[str] = field(default_factory=list)

    def head(self, name: str) -> str:
        return next((v for k, v in self.headers if k.lower() == name.lower()), "")

    def json(self) -> Any:
        try:
            return json.loads(self.body)
        except ValueError as exc:
            raise SiteError(f"{plain(self.url)} answered {self.status} without JSON") from exc


def plain(url: str) -> str:
    """The address without its query, which can hold sign-in codes."""
    parts = urlsplit(url)
    return f"{parts.hostname}{parts.path}" if parts.hostname else parts.path


class Browser:
    """One browser: keeps cookies as a browser does and checks the certificate."""

    def __init__(self, args: argparse.Namespace, jar: str = "") -> None:
        self.port = args.port
        self.tls = ssl.create_default_context(cafile=args.ca)
        self.jar = http.cookiejar.LWPCookieJar(jar or None)
        if jar and Path(jar).exists():
            self.jar.load(ignore_discard=True, ignore_expires=True)

    def save(self, jar: str) -> None:
        Path(jar).touch(mode=0o600)
        self.jar.save(jar, ignore_discard=True, ignore_expires=True)

    def cookies(self, host: str = HOME) -> dict[str, str]:
        asked = Request(f"https://{host}/")
        self.jar.add_cookie_header(asked)
        pairs = (asked.get_header("Cookie") or "").split("; ")
        return dict(p.split("=", 1) for p in pairs if "=" in p)

    def fetch(
        self,
        method: str,
        url: str,
        data: dict[str, str] | bytes | None = None,
        headers: dict[str, str] | None = None,
    ) -> Answer:
        """One request, no redirect followed."""
        url = urljoin(f"https://{HOME}/", url)
        parts = urlsplit(url)
        name = parts.hostname or ""
        if parts.scheme != "https" or not name.endswith(DOMAIN):
            raise SiteError(f"the visitor was sent to {parts.scheme}://{plain(url)}")
        asked = Request(url, method=method)  # noqa: S310
        self.jar.add_cookie_header(asked)
        send = {
            "Host": parts.netloc,
            "User-Agent": "Mozilla/5.0 (release check)",
            "Accept": "text/html,application/xhtml+xml,*/*;q=0.8",
        }
        if asked.get_header("Cookie"):
            send["Cookie"] = str(asked.get_header("Cookie"))
        body = b""
        if isinstance(data, dict):
            body = urlencode(data).encode()
            send["Content-Type"] = "application/x-www-form-urlencoded"
        elif data is not None:
            body = data
        send.update(headers or {})
        raw = socket.create_connection(("127.0.0.1", self.port), 30)
        conn = http.client.HTTPSConnection(name, timeout=45, context=self.tls)
        conn.sock = self.tls.wrap_socket(raw, server_hostname=name)
        conn.sock.settimeout(45)
        target = (parts.path or "/") + (f"?{parts.query}" if parts.query else "")
        conn.putrequest(method, target, skip_host=True, skip_accept_encoding=True)
        for key, value in send.items():
            conn.putheader(key, value.encode())
        if body or method != "GET":
            conn.putheader("Content-Length", str(len(body)))
        conn.endheaders(body or None)
        got = conn.getresponse()
        self.jar.extract_cookies(got, asked)
        text = got.read().decode("utf-8", "replace")
        conn.close()
        return Answer(got.status, got.getheaders(), text, url, [f"{got.status} {plain(url)}"])

    def follow(self, answer: Answer) -> Answer:
        trail = answer.trail
        for _ in range(15):
            if answer.status not in MOVED:
                break
            answer = self.fetch("GET", urljoin(answer.url, answer.head("Location")))
            trail = trail + answer.trail
        answer.trail = trail
        return answer

    def open(self, url: str) -> Answer:
        page = self.follow(self.fetch("GET", url))
        # oauth2-proxy shows a page with one button first; press it.
        form = re.search(
            r'<form method="GET" action="(/oauth2/start)">(.*?)</form>', page.body, re.S
        )
        if form is None:
            return page
        back = re.search(r'name="rd" value="([^"]*)"', form.group(2))
        start = "/oauth2/start?" + urlencode({"rd": html.unescape(back.group(1)) if back else "/"})
        return self.follow(self.fetch("GET", start))

    def post(
        self, path: str, form: dict[str, str], headers: dict[str, str] | None = None
    ) -> Answer:
        """A form the way the app's own pages send it: htmx, with the token from the cookie."""
        send = {"HX-Request": "true", "Origin": f"https://{HOME}"}
        token = self.cookies().get("houndarr_csrf")
        if token:
            send["X-CSRF-Token"] = token
        return self.fetch("POST", path, form, {**send, **(headers or {})})

    # The providers' login pages.

    def sign_in(self, user: str, password: str, start: str = "/settings") -> Answer | None:
        """Open START, sign in wherever that leads; None when the provider refuses the password."""
        answer: Answer | None = self.open(start)
        for _ in range(6):
            if answer is None:
                return None
            where = urlsplit(answer.url)
            if where.hostname == HOME:
                return answer
            if where.hostname == AUTHENTIK and where.path.startswith("/if/flow/"):
                answer = self.authentik(answer, user, password)
            elif where.hostname == AUTHELIA:
                answer = self.authelia(answer, user, password)
            elif where.hostname == DEX:
                answer = self.dex(answer, user, password)
            else:
                break
        raise SiteError(f"no login page known at {answer and answer.trail[-1]}")

    def authentik(self, page: Answer, user: str, password: str) -> Answer | None:
        """authentik's page is a script around this API (/api/v3/flows/executor/)."""
        where = urlsplit(page.url)
        flow = where.path.split("/")[3]
        base = f"https://{where.hostname}/api/v3/flows/executor/"
        api = f"{base}{flow}/?query={quote(where.query, safe='')}"
        answer = self.open(api)
        for _ in range(12):
            asks = answer.json()
            kind = asks.get("component", "")
            if asks.get("response_errors"):
                return None
            if kind == "xak-flow-redirect":
                answer = self.open(urljoin(api, asks["to"]))
                if answer.url.startswith(base):
                    continue
                return answer
            if kind == "ak-stage-session-end":
                return answer
            if kind == "ak-stage-identification":
                reply = {"uid_field": user}
                if asks.get("password_fields"):
                    reply["password"] = password
            elif kind == "ak-stage-password":
                reply = {"password": password}
            elif kind == "ak-stage-consent":
                reply = {"token": str(asks.get("token", ""))}
            else:
                raise SiteError(f"authentik's flow {flow} asks for {kind or answer.body[:80]!r}")
            send = {
                "Content-Type": "application/json",
                "Origin": f"https://{where.hostname}",
                "Referer": f"https://{where.hostname}/",
                "X-authentik-CSRF": self.cookies(AUTHENTIK).get("authentik_csrf", ""),
            }
            body = json.dumps({"component": kind, **reply}).encode()
            answer = self.follow(self.fetch("POST", api, body, send))
        raise SiteError(f"authentik's flow {flow} never ended")

    def authelia(self, page: Answer, user: str, password: str) -> Answer | None:
        back = parse_qs(urlsplit(page.url).query).get("rd", [f"https://{HOME}/"])[0]
        body = {
            "username": user,
            "password": password,
            "keepMeLoggedIn": False,
            "targetURL": back,
            "requestMethod": "GET",
        }
        answer = self.fetch(
            "POST",
            f"https://{AUTHELIA}/api/firstfactor",
            json.dumps(body).encode(),
            {"Content-Type": "application/json", "Accept": "application/json"},
        )
        if answer.status != 200 or answer.json().get("status") != "OK":
            return None
        return self.open((answer.json().get("data") or {}).get("redirect") or back)

    def dex(self, page: Answer, user: str, password: str) -> Answer | None:
        form = re.search(r'<form method="post" action="([^"]+)"', page.body)
        if form is None:
            raise SiteError(f"no login form at {page.trail[-1]}")
        target = urljoin(page.url, html.unescape(form.group(1)))
        login = {"login": MAIL.get(user, user), "password": password}
        answer = self.follow(self.fetch("POST", target, login))
        if 'id="login-error"' in answer.body:
            return None
        if urlsplit(answer.url).path == "/approval":
            # oauth2-proxy asks for this page at every sign-in (approval_prompt=force), whatever
            # Dex's skipApprovalScreen says; a person presses Grant Access.
            asked = re.search(r'name="req" value="([^"]+)"', answer.body)
            if asked is None:
                raise SiteError("Dex' approval page has no form")
            grant = {"req": html.unescape(asked.group(1)), "approval": "approve"}
            answer = self.follow(self.fetch("POST", answer.url, grant))
        return answer


ASK = r"""
import http.client, json, socket, sys
out = []
for ask in json.load(sys.stdin):
    host = ask.get("host", "houndarr")
    if "raw" in ask:
        sock = socket.create_connection((host, 8877), 10)
        sock.settimeout(10)
        sock.sendall(ask["raw"].encode("latin-1"))
        data = b""
        try:
            while part := sock.recv(65536):
                data += part
        except OSError:
            pass
        first = data.split(b"\r\n", 1)[0].decode("latin-1")
        status = int(first.split()[1]) if first.startswith("HTTP/") else 0
        out.append({"status": status, "headers": [], "body": data.decode("latin-1")})
        continue
    conn = http.client.HTTPConnection(host, 8877, timeout=20)
    conn.putrequest(ask.get("method", "GET"), ask["path"], skip_accept_encoding=True)
    for name, value in ask.get("headers", []):
        conn.putheader(name, value.encode())
    body = ask.get("body", "").encode()
    conn.putheader("Content-Length", str(len(body)))
    conn.endheaders(body)
    got = conn.getresponse()
    text = got.read().decode("utf-8", "replace")
    out.append({"status": got.status, "headers": got.getheaders(), "body": text})
    conn.close()
print(json.dumps(out))
"""


def docker(*args: str, stdin: str = "") -> subprocess.CompletedProcess[bytes]:
    done = subprocess.run(  # noqa: S603
        ["docker", *args],  # noqa: S607
        input=stdin.encode(),
        capture_output=True,
        timeout=150,
        check=False,
    )
    if done.returncode != 0:
        raise SiteError(f"docker {args[0]} failed: {done.stderr.decode().strip()[-200:]}")
    return done


def ask_from(container: str, asks: list[dict[str, Any]]) -> list[Answer]:
    """Send ASKS to Houndarr's port 8877 from inside CONTAINER; they go in on stdin, keys too."""
    done = docker("exec", "-i", container, "python", "-c", ASK, stdin=json.dumps(asks))
    return [
        Answer(a["status"], [(k, v) for k, v in a["headers"]], a["body"])
        for a in json.loads(done.stdout)
    ]


def ask_one(container: str, path: str, *headers: tuple[str, str]) -> Answer:
    return ask_from(container, [{"path": path, "headers": list(headers)}])[0]


def log_of(container: str) -> bytes:
    done = docker("logs", container)
    return done.stdout + done.stderr


def started(container: str) -> str:
    return docker("inspect", "-f", "{{.State.StartedAt}}", container).stdout.decode().strip()


def signed_in_as(page: Answer) -> str:
    shown = re.search(r"Signed in as</span>\s*<span[^>]*>(.*?)</span>", page.body, re.S)
    return html.unescape(shown.group(1)).strip() if shown else ""


def csrf_cookies(answer: Answer) -> list[str]:
    return [
        v for k, v in answer.headers if k.lower() == "set-cookie" and v.startswith("houndarr_csrf=")
    ]


def sections(page: Answer) -> dict[str, str]:
    """Admin's sub-sections by id, without the token each page load changes."""
    out = {}
    for part in re.finditer(r'<section id="(admin-[a-z-]+)".*?</section>', page.body, re.S):
        text = re.sub(r'(name="csrf_token" value=")[^"]*', r"\1", part.group(0))
        out[part.group(1)] = " ".join(text.split())
    return out


def sent_to_login(answer: Answer, provider: str) -> bool:
    """True when the proxy or the provider answered and Houndarr was never asked."""
    if answer.status in (401, 403):
        ours = (
            "Authentication header missing",
            "This Houndarr instance",
            "Invalid API key",
            "CSRF",
        )
        return not any(text in answer.body for text in ours)
    to = urlsplit(answer.head("Location"))
    if provider in DOOR:
        return answer.status in MOVED and (to.hostname or HOME, to.path) == (HOME, DOOR[provider])
    return answer.status in MOVED and to.hostname == LOGIN_HOST[provider]


def guide(page: str = "guides/sso-proxy-auth.md") -> str:
    return (GUIDES / page).read_text(encoding="utf-8")


def says(sentence: str) -> bool:
    """The sign-in page holds the sentence, line breaks aside."""
    return sentence in " ".join(guide().split())


def docs_table() -> set[str]:
    part = guide().split("## What changes in proxy mode", 1)[-1].split("\n## ", 1)[0]
    rows = [r.split("|")[1].strip() for r in part.splitlines() if r.startswith("|")]
    return {r for r in rows if r not in ("Area", "") and not set(r) <= set("-: ")}


def docs_widget_fields() -> dict[str, Any]:
    from docblock import blocks

    text = guide("reference/widget-api.md")
    hit = [b for b in blocks(text) if b["heading"] == "Success response" and b["lang"] == "json"]
    return json.loads(str(hit[0]["body"])) if hit else {}


def shape(value: Any) -> Any:
    if isinstance(value, dict):
        return {k: shape(v) for k, v in sorted(value.items())}
    return type(value).__name__


# Parts


def authentik_setup(args: argparse.Namespace) -> None:
    b = Browser(args)
    token = os.environ["SSO_AK_BOOTSTRAP"]

    def api(method: str, path: str, data: object = None, want: int = 200) -> Any:
        body = None if data is None else json.dumps(data).encode()
        answer = b.fetch(
            method,
            f"https://{AUTHENTIK}/api/v3/{path}",
            body,
            {"Authorization": f"Bearer {token}", "Content-Type": "application/json"},
        )
        if answer.status != want:
            said = f"{answer.status}: {answer.body[:200]}"
            raise SiteError(f"authentik {method} {path} answered {said}")
        return json.loads(answer.body) if answer.body else None

    def slugs(path: str, key: str) -> set[str]:
        return {str(r.get(key)) for r in api("GET", path)["results"]}

    flows = {
        "default-authentication-flow",
        "default-invalidation-flow",
        "default-provider-authorization-implicit-consent",
        "default-provider-invalidation-flow",
    }
    scopes = {
        "goauthentik.io/providers/oauth2/scope-openid",
        "goauthentik.io/providers/oauth2/scope-profile",
        "goauthentik.io/providers/oauth2/scope-email",
        "goauthentik.io/providers/proxy/scope-proxy",
    }
    begin, seen = time.monotonic(), "no answer yet"
    while True:
        try:
            who = api("GET", "core/users/me/")["user"]["username"]
            missing = flows - slugs("flows/instances/?page_size=100", "slug")
            missing |= scopes - slugs("propertymappings/provider/scope/?page_size=100", "managed")
            if not missing:
                break
            seen = f"signed in as {who}, still missing {sorted(missing)}"
        except (SiteError, OSError, ValueError, KeyError, http.client.HTTPException) as exc:
            seen = f"{type(exc).__name__}: {exc}"
        if time.monotonic() - begin > args.cap:
            raise SiteError(f"authentik was not ready after {args.cap} s: {seen}")
        time.sleep(3)
    say(True, "authentik is up and set up without a click", f"{time.monotonic() - begin:.0f} s")

    def flow(slug: str) -> str:
        return str(api("GET", f"flows/instances/?slug={slug}")["results"][0]["pk"])

    provider = api(
        "POST",
        "providers/proxy/",
        {
            "name": "Houndarr",
            "authorization_flow": flow("default-provider-authorization-implicit-consent"),
            "invalidation_flow": flow("default-provider-invalidation-flow"),
            "mode": "forward_single",
            "external_host": f"https://{HOME}",
        },
        201,
    )["pk"]
    app = {"name": "Houndarr", "slug": "houndarr", "provider": provider}
    api("POST", "core/applications/", app, 201)
    outpost = api(
        "POST",
        "outposts/instances/",
        {
            "name": "houndarr",
            "type": "proxy",
            "providers": [provider],
            "config": {"authentik_host": f"https://{AUTHENTIK}"},
        },
        201,
    )
    say(True, "proxy provider, application and outpost created", f"forward_single, https://{HOME}")
    for user, mail in MAIL.items():
        pk = api("POST", "core/users/", {"username": user, "name": user, "email": mail}, 201)["pk"]
        api("POST", f"core/users/{pk}/set_password/", {"password": args.password}, 204)
    say(True, "test users created", ", ".join(MAIL))

    # The worker makes the outpost's token a moment after the outpost.
    path = f"core/tokens/{outpost['token_identifier']}/view_key/"
    end = time.monotonic() + 60
    while True:
        try:
            key = api("GET", path)["key"]
            break
        except SiteError:
            if time.monotonic() > end:
                raise
            time.sleep(2)
    out = Path(args.out)
    out.touch(mode=0o600)
    out.write_text(f"SSO_AK_TOKEN={key}\n", encoding="utf-8")
    say(bool(key), "the outpost has its token")


def route(args: argparse.Namespace) -> None:
    signed_in = bool(args.jar) and Path(args.jar).exists()
    b = Browser(args, args.jar)
    end, last = time.monotonic() + args.cap, ""
    while time.monotonic() < end:
        try:
            answer = b.fetch("GET", "/api/health")
            last = f"{answer.status} {plain(answer.head('Location')) or answer.body[:60]!r}"
            if (
                (answer.status == 200 and "ok" in answer.body)
                if signed_in
                else sent_to_login(answer, args.provider)
            ):
                say(True, "the proxy routes to Houndarr", last)
                return
        except (SiteError, OSError, http.client.HTTPException) as exc:
            last = f"{type(exc).__name__}: {exc}"
        time.sleep(1)
    say(False, "the proxy routes to Houndarr", f"after {args.cap} s: {last}")


def shown_for(args: argparse.Namespace, user: str) -> str:
    return MAIL[user] if args.shows == "mail" else user


def signin(args: argparse.Namespace) -> None:
    b = Browser(args)
    first = b.fetch("GET", "/settings")
    page = b.open("/settings")
    say(
        urlsplit(page.url).hostname == LOGIN_HOST[args.provider] and page.status == 200,
        "without a session, a visitor gets the provider's login page",
        " -> ".join(page.trail),
    )
    say("data-page-key" not in first.body, "and nothing of Houndarr's page", first.status)

    wrong = Browser(args)
    refused = wrong.sign_in(args.user, args.password + "x")
    after = wrong.fetch("GET", "/settings")
    say(
        refused is None and sent_to_login(after, args.provider),
        "a wrong password gets nowhere",
        f"refused, then {after.status}",
    )

    done = b.sign_in(args.user, args.password)
    if done is None:
        say(False, "the right password signs in", "the provider refused it")
        return
    landed = urlsplit(done.url)
    say(
        done.status == 200 and landed.hostname == HOME and landed.path == "/settings",
        "the right password opens the page first asked for",
        f"{done.status} {plain(done.url)}",
    )
    shown = signed_in_as(done)
    want = shown_for(args, args.user)
    say(
        shown == want,
        "Admin shows the user's name",
        shown if shown == want else f"{shown!r}, want {want!r} (header {args.header})",
    )
    fresh = Browser(args)
    for cookie in b.jar:
        if not cookie.name.startswith("houndarr_"):
            fresh.jar.set_cookie(cookie)
    issued = csrf_cookies(fresh.fetch("GET", "/"))
    more = csrf_cookies(fresh.fetch("GET", "/"))
    say(
        len(issued) == 1 and not more and "; secure" in issued[0].lower(),
        "the CSRF cookie comes once and is Secure",
        re.sub(r"=[0-9a-f]{16,}", "=...", issued[0]) if issued else "none",
    )
    b.save(args.jar)


def astray(args: argparse.Namespace) -> None:
    done = Browser(args).sign_in(args.user, args.password)
    landed = f"{done.status} {plain(done.url)}" if done else "the provider refused the password"
    say(
        landed == f"200 {HOME}/",
        "control: without the page's --whitelist-domain a visitor for /settings lands on /",
        landed,
    )


def run_pass(args: argparse.Namespace) -> None:
    b = Browser(args, args.jar)
    kept = {k: v for k, v in b.cookies().items() if not k.startswith("houndarr_")}
    here = Path(__file__).resolve().parent / "e2e-pass.py"
    spec = importlib.util.spec_from_file_location("e2e_pass", here)
    if spec is None or spec.loader is None:
        raise SiteError(f"{here} is missing")
    e2e = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(e2e)

    class Cookies(dict[str, str]):
        """e2e-pass clears Houndarr's cookies; a browser keeps the provider's."""

        def clear(self) -> None:
            super().clear()
            self.update(kept)

    begin, call = e2e.Site.__init__, e2e.Site.call

    def with_session(self: Any, parsed: argparse.Namespace) -> None:
        begin(self, parsed)
        self.cookies = Cookies(kept)

    def widget_direct(
        self: Any,
        method: str,
        path: str,
        form: dict[str, str] | None = None,
        headers: dict[str, str] | None = None,
        anonymous: bool = False,
    ) -> tuple[int, dict[str, str], str]:
        # The Homepage guide reads the widget at http://houndarr:8877; part mode asks the provider.
        if anonymous and path == WIDGET:
            got = ask_one(args.outside, path, *(headers or {}).items())
            return got.status, {k.lower(): v for k, v in got.headers}, got.body
        return call(self, method, path, form, headers, anonymous)  # type: ignore[no-any-return]

    e2e.Site.__init__ = with_session
    e2e.Site.call = widget_direct
    argv = ["e2e-pass.py", f"https://{HOME}", "--mock", args.mock, "--phase", args.phase]
    argv += ["--connect", f"127.0.0.1:{args.port}", "--ca", args.ca]
    if args.no_search:
        argv.append("--no-search")
    if args.builtin:
        argv.append("--secure-cookies")
    else:
        argv += ["--proxy-auth", signed_in_as(b.fetch("GET", "/settings")) or "(no name shown)"]
    sys.argv = argv
    if e2e.main() != 0:
        FAILS.append(f"e2e-pass {args.phase}")


def new_key(b: Browser) -> str:
    page = b.post("/settings/api-key/generate", {})
    found = re.search(r"hndarr_[A-Za-z0-9_-]+", page.body)
    say(page.status == 200 and found is not None, "a widget key is made in Admin", page.status)
    return found.group(0) if found else "none"


def mode(args: argparse.Namespace) -> None:
    b = Browser(args, args.jar)
    page = b.fetch("GET", "/settings")
    name = signed_in_as(page)
    parts = sections(page)
    rows = docs_table()
    say(
        rows == ROWS,
        "the page's table has the rows this part checks",
        sorted(rows ^ ROWS) or len(rows),
    )

    for path in ("/login", "/setup"):
        got = b.fetch("GET", path)
        say(got.status == 302 and got.head("Location") == "/", f"{path} leads to /", got.trail[0])

    security = parts.get("admin-security", "")
    fields = [f for f in ("current_password", "new_password") if f'name="{f}"' in page.body]
    say(bool(name) and name in html.unescape(security), "Security shows the name", name)
    say(not fields, "no password field is left on the page", fields or "none")
    say("/docs/guides/sso-proxy-auth" in security, "Security links the guide")
    say("admin-updates" in parts, "Updates is there")
    got = b.post("/settings/admin/update-check/preferences", {})
    say(got.status == 200, "its switch works (left off, so nothing asks GitHub)", got.status)
    got = b.post("/settings/admin/reset-instances", {})
    say(
        got.status == 200 and "reset to defaults for 1 instance." in got.body,
        "Maintenance: reset all instance settings",
        f"{got.status} {words(got.body)[:80]}",
    )
    got = b.post("/settings/admin/clear-logs", {})
    say(
        got.status == 200 and re.search(r"Cleared \d+ log row", got.body) is not None,
        "Maintenance: clear all logs",
        f"{got.status} {words(got.body)[:80]}",
    )
    say(
        "admin-danger" in parts
        and 'name="confirm_username"' in page.body
        and "Type your current username" in page.body,
        "Factory reset asks for the user name",
    )
    Path(args.save).write_text(
        json.dumps({k: parts.get(k, "") for k in ("admin-updates", "admin-maintenance")}),
        encoding="utf-8",
    )

    bare = {"HX-Request": "true"}
    got = b.fetch("POST", "/settings/admin/clear-logs", {}, bare)
    also = b.fetch("POST", "/settings/admin/clear-logs", {}, {**bare, "X-CSRF-Token": "0" * 64})
    right = b.post("/settings/admin/clear-logs", {})
    say(
        (got.status, also.status, right.status) == (403, 403, 200) and "CSRF" in got.body,
        "a change needs its CSRF token",
        f"none {got.status}, wrong {also.status}, right {right.status}",
    )

    got = b.post("/logout", {})
    dropped = any("max-age=0" in v.lower() for v in csrf_cookies(got))
    again = b.fetch("GET", "/")
    say(
        got.status == 302 and got.head("Location") == "/" and dropped,
        "Log out clears the CSRF cookie and leads to /",
        f"{got.trail[0]}, cookie {'cleared' if dropped else 'kept'}",
    )
    say(
        again.status == 200 and "houndarr_csrf" in b.cookies(),
        "and the provider's session opens it again",
        again.status,
    )

    # A visitor who sends the header. The proxy has to drop it.
    header = args.header
    for sent in (header, header.lower(), header.replace("-", "_")):
        got = b.fetch("GET", "/settings", None, {sent: "mallory"})
        say(
            got.status == 200 and signed_in_as(got) == name and "mallory" not in got.body,
            f"signed in, and sending {sent} as well, changes nothing",
            f"{got.status} {signed_in_as(got)}",
        )
    got = Browser(args).fetch("GET", "/settings", None, {header: "mallory"})
    say(sent_to_login(got, args.provider), f"sending {header} without a session", got.status)

    # Straight to port 8877.
    forged = (header, "mallory")
    inside, bare_in = ask_from(
        args.inside, [{"path": "/settings", "headers": [forged]}, {"path": "/settings"}]
    )
    say(
        (inside.status, bare_in.status) == (403, 403) and "mallory" not in inside.body,
        "another container beside Houndarr: with a made-up header, and without",
        f"{inside.status}, {bare_in.status}",
    )
    direct_refused(args.outside, header)
    if args.direct:
        # The page says to remove ports:. Who leaves it in must not open Houndarr to everyone.
        conn = http.client.HTTPConnection("127.0.0.1", args.direct, timeout=20)
        conn.request("GET", "/settings", headers={header: "mallory"})
        got_direct = conn.getresponse()
        say(
            got_direct.status == 403,
            "this machine, with a made-up header to a published port 8877",
            got_direct.status,
        )
        got_direct.read()
        conn.close()
    blocked = log_of(args.container).count(b"Proxy auth: blocked request from untrusted IP")
    say(blocked >= 3, "each refusal is in the log", blocked)
    healthy = ask_one(args.outside, "/api/health")
    say(
        healthy.status == 200 and healthy.json() == {"status": "ok"},
        "/api/health answers anybody on port 8877",
        healthy.status,
    )
    widget_rows(args, b)
    log = log_of(args.container)
    boots, named = log.count(b"Application startup complete"), log.count(b"Auth mode: proxy")
    say(boots == named > 0, "each start names the mode in the log", f"{named} of {boots}")


def direct_refused(container: str, header: str) -> None:
    got = ask_one(container, "/settings", (header, "mallory"))
    page = words(got.body)
    # 1.14.0 and older answer with the second text.
    texts = ("HOUNDARR_TRUSTED_PROXIES", "access through an authenticating reverse proxy")
    say(
        got.status == 403 and any(text in page for text in texts),
        f"a made-up header straight to port 8877 from {container}",
        f"{got.status} {page[:60]}",
    )


def widget_rows(args: argparse.Namespace, b: Browser) -> None:
    old = new_key(b)
    key = new_key(b)
    header = args.header
    got = ask_from(
        args.outside,
        [
            {"path": WIDGET, "headers": [("X-Api-Key", key)]},
            {"path": WIDGET, "headers": [("X-Api-Key", old)]},
            {"path": WIDGET},
            {"path": "/api/status", "headers": [("X-Api-Key", key)]},
        ],
    )
    want = docs_widget_fields()
    say(
        got[0].status == 200 and bool(want) and shape(got[0].json()) == shape(want),
        "the widget answers its key without a sign-in, with the documented fields",
        f"{got[0].status} {json.dumps(got[0].json().get('totals', {}))}",
    )
    say(
        got[1].status == 401 and got[1].head("WWW-Authenticate") == "ApiKey",
        "a regenerated key is refused",
        f"{got[1].status} {got[1].head('WWW-Authenticate')}",
    )
    say(got[2].status == 401, "and so is no key", got[2].status)
    say(got[3].status == 403, "the key opens nothing else", f"/api/status {got[3].status}")
    trusted = ask_one(args.inside, WIDGET, (header, "mallory"))
    say(
        trusted.status == 401 and trusted.head("WWW-Authenticate") == "ApiKey",
        "a trusted header is no key",
        f"{trusted.status} {trusted.head('WWW-Authenticate')}",
    )
    mine = b.fetch("GET", WIDGET)
    say(mine.status == 401, "nor is a signed-in browser", mine.status)
    tries = ask_from(args.outside, [{"path": WIDGET, "headers": [("X-Api-Key", "x")]}] * 6)
    say(
        tries[-1].status == 429 and tries[-1].head("Retry-After") == "60",
        "too many wrong keys are held off for a minute",
        " ".join(str(t.status) for t in tries),
    )
    right = ask_one(args.outside, WIDGET, ("X-Api-Key", key))
    say(right.status == 200, "the right key still works then", right.status)
    out = Browser(args)
    public = [
        out.fetch("GET", WIDGET, None, {"X-Api-Key": key, "Accept": "*/*"}),
        out.fetch("GET", "/api/health"),
    ]
    say(
        all(sent_to_login(got, args.provider) for got in public)
        and says("At your public address the IdP answers first, also for `/api/health`"),
        "docs: at the public address the provider answers first, and the page says so",
        " ".join(str(got.status) for got in public),
    )


def open_path(args: argparse.Namespace) -> None:
    b = Browser(args, args.jar)
    key = new_key(b)
    out = Browser(args)
    got = out.fetch("GET", WIDGET, None, {"X-Api-Key": key})
    bare = out.fetch("GET", WIDGET)
    say(
        got.status == 200 and "totals" in got.json(),
        "the widget at the public address, with the page's lines for its path",
        got.status,
    )
    say(
        bare.status == 401 and bare.head("WWW-Authenticate") == "ApiKey",
        "and it still wants its key there",
        bare.status,
    )
    for path in ("/api/status", f"{WIDGET}s", "/"):
        got = out.fetch("GET", path, None, {"X-Api-Key": key})
        say(sent_to_login(got, args.provider), f"{path} still leads to the login", got.status)
    # The open path is the one way past the provider, so no spelling of it may lead further.
    seen = []
    for path in (
        f"/settings/..{WIDGET}",
        f"{WIDGET}/../../../settings",
        f"{WIDGET}/..;/settings",
        f"{WIDGET}%2f..%2f..%2f..%2fsettings",
        f"/{WIDGET}",
        f"{WIDGET}/",
        f"/settings?x={WIDGET}",
        f"/settings%3f/..{WIDGET}",
    ):
        got = out.fetch("GET", f"https://{HOME}{path}", None, {args.header: "mallory"})
        if "mallory" in got.body or "data-page-key" in got.body:
            seen.append(f"{path} {got.status}")
    say(not seen, "no spelling of that path opens a page for a made-up header", seen or "8 tried")
    got = b.post("/settings/api-key/revoke", {})
    gone = out.fetch("GET", WIDGET, None, {"X-Api-Key": key})
    say((got.status, gone.status) == (200, 401), "a revoked key is refused", gone.status)


def names(args: argparse.Namespace) -> None:
    since = started(args.container)
    reset = "/settings/admin/factory-reset"
    for user in FOREIGN:
        b = Browser(args)
        page = b.sign_in(user, args.password)
        shown, name = signed_in_as(page) if page else "", shown_for(args, user)
        if not say(shown == name, f"{user}: Admin shows the name", shown or "not signed in"):
            continue
        form = {
            "name": "Reset me",
            "type": "sonarr",
            "url": args.mock,
            "api_key": "rv-sonarr-key",
            "connection_verified": "true",
        }
        added = b.post("/settings/instances", form)
        had = len(b.fetch("GET", "/api/status").json()["instances"])
        phrase = b.post(reset, {"confirm_phrase": "reset", "confirm_username": name})
        near = "".join(c if c.isascii() else "e" for c in name)
        near = near if near != name else f"x{name}"
        wrong = b.post(reset, {"confirm_phrase": "RESET", "confirm_username": near})
        kept = len(b.fetch("GET", "/api/status").json()["instances"])
        say(
            (added.status, phrase.status, wrong.status) == (200, 422, 422)
            and had == kept > 0
            and f"does not match '{name}'" in words(wrong.body),
            f"{user}: another name or phrase resets nothing",
            f"{phrase.status}, {wrong.status} {words(wrong.body)[:70]}",
        )
        done = b.post(reset, {"confirm_phrase": "RESET", "confirm_username": name})
        front = b.fetch("GET", done.head("HX-Redirect") or "/none")
        left = b.fetch("GET", "/api/status").json()["instances"]
        say(
            done.status == 200
            and done.head("HX-Redirect") == "/"
            and front.status == 200
            and left == [],
            f"{user}: the name resets Houndarr and leads to an empty dashboard",
            f"{done.status} to {done.head('HX-Redirect') or 'nowhere'}, {len(left)} instances",
        )
        line = f"Factory reset triggered by {name!r} from ".encode()
        say(log_of(args.container).count(line) == 1, f"{user}: the log names who did it")
    say(started(args.container) == since, "the container kept running through every reset")


def signout(args: argparse.Namespace) -> None:
    b = Browser(args, args.jar)
    say(b.fetch("GET", "/").status == 200, "control: signed in before")
    if args.provider == "authentik":
        ping = b.fetch("GET", "/outpost.goauthentik.io/ping")
        say(
            ping.status == 204,
            "docs: the page's router for /outpost.goauthentik.io/ answers at https",
            f"{ping.status}" if ping.status == 204 else f"{ping.status}, want the outpost's 204",
        )
        way = "/outpost.goauthentik.io/sign_out"
        if ping.status != 204:
            way = f"https://{AUTHENTIK}/flows/-/default/invalidation/"
        gone = b.open(way)
        where = urlsplit(gone.url)
        if where.hostname == AUTHENTIK and where.path.startswith("/if/flow/"):
            b.authentik(gone, "", "")
    elif args.provider == "nginx-authentik":
        ping = b.fetch("GET", "/outpost.goauthentik.io/ping")
        say(ping.status == 204, "the outpost answers under Houndarr's name", ping.status)
        gone = b.open("/outpost.goauthentik.io/sign_out")
        where = urlsplit(gone.url)
        if where.hostname == AUTHENTIK and where.path.startswith("/if/flow/"):
            b.authentik(gone, "", "")
    elif args.provider in ("oauth2-proxy", "nginx-oauth2-proxy"):
        b.fetch("GET", "/oauth2/sign_out")
    else:
        b.fetch(
            "POST", f"https://{AUTHELIA}/api/logout", b"{}", {"Content-Type": "application/json"}
        )
    begin, got = time.monotonic(), b.fetch("GET", "/")
    while got.status == 200 and time.monotonic() - begin < 30:
        time.sleep(1)
        got = b.fetch("GET", "/")
    say(
        sent_to_login(got, args.provider),
        "after the provider's sign-out Houndarr is closed too",
        f"{got.status} after {time.monotonic() - begin:.0f} s",
    )


def back(args: argparse.Namespace) -> None:
    log = log_of(args.container)
    say(
        log.count(b"Auth mode: builtin") == 1 and b"Auth mode: proxy" not in log,
        "the log says built-in sign-in",
    )
    b = Browser(args, args.jar)
    got = b.fetch("GET", "/")
    say(
        got.status == 302 and got.head("Location") == "/setup",
        "no admin was ever made, so the setup page comes up",
        f"{got.status} {got.head('Location')}",
    )
    form = {"username": "admin", "password": args.password, "password_confirm": args.password}
    made = b.fetch("POST", "/setup", form)
    say(made.status == 303, "the admin account is made", f"{made.status} {made.head('Location')}")
    got = ask_one(args.inside, "/settings", (args.header, "mallory"))
    say(
        got.status == 302 and got.head("Location") == "/login",
        "the header signs nobody in any more",
        f"{got.status} {got.head('Location')}",
    )
    b.fetch("POST", "/login", {"username": "admin", "password": args.password})
    page = b.fetch("GET", "/settings")
    say(signed_in_as(page) == "admin", "Admin shows the local account", signed_in_as(page))
    now, then = sections(page), json.loads(Path(args.save).read_text(encoding="utf-8"))
    for part in ("admin-updates", "admin-maintenance"):
        say(
            bool(then[part]) and now.get(part) == then[part],
            f"{part} is the same page part as in proxy mode",
            f"{len(then[part])} characters",
        )


def forge(args: argparse.Namespace) -> None:
    """Requests that try to write a log line of their own. --container is Houndarr, --inside an
    address it trusts, --outside one it does not."""
    header = args.header
    ends = ["%0A", "%0D%0A", "%0D", "%1B%5B31m", "%E2%80%A8", "%C2%85", "%0B", "%0C"]
    marks: list[str] = []

    def path(kind: str, end: str) -> str:
        marks.append(f"FORGED-{kind}-{len(marks):02d}")
        return f"/{end}{marks[-1]}%20INFO:"

    refused = ask_from(args.outside, [{"path": path("ip", e)} for e in ends])
    seen = [a.status for a in refused]
    say(set(seen) == {403}, "refused by address", seen)
    refused = ask_from(args.inside, [{"path": path("header", e)} for e in ends])
    seen = [a.status for a in refused]
    say(set(seen) == {401}, "refused without a name", seen)

    controls = ["\u2028", "\u2029", "\x85", "\x9b31m"]
    asks = []
    for char in controls:
        marks.append(f"FORGED-name-{len(marks):02d}")
        sent = [(header, f"rv{char}{marks[-1]}")]
        asks.append({"method": "POST", "path": "/settings/admin/clear-logs", "headers": sent})
    refused = ask_from(args.inside, asks)
    seen = [a.status for a in refused]
    say(set(seen) == {403}, "refused without a token", seen)

    raw = []
    for sent in (
        "rv\nFORGED-raw-lf: x",
        "rv\r\n FORGED-raw-fold",
        "rv\rFORGED-raw-cr",
        "rv\x1b[31mFORGED-raw-esc",
    ):
        text = f"POST /settings HTTP/1.1\r\nHost: houndarr\r\n{header}: {sent}\r\n"
        raw.append({"raw": f"{text}Content-Length: 0\r\nConnection: close\r\n\r\n"})
    seen = [a.status for a in ask_from(args.inside, raw)]
    say(all(400 <= s < 500 for s in seen), "header lines broken by hand are refused", seen)

    text = log_of(args.container)

    def forged(log: bytes) -> list[bytes]:
        lines = re.split(rb"[\n\r\x0b\x0c\x85]|\xe2\x80[\xa8\xa9]", log)
        return [x[:60] for x in lines if x.lstrip().startswith(b"FORGED-")]

    control = forged(b"INFO:     fine\nFORGED-sample INFO: not fine\n")
    begun = forged(text)
    say(len(control) == 1 and not begun, "no log line starts with a visitor's text", begun or "0")
    whole = [m for m in marks if sum(m.encode() in x for x in text.split(b"\n")) != 1]
    say(
        not whole,
        "each refusal is exactly one line, address and name included",
        whole or len(marks),
    )
    raw_bytes = [c for c in (b"\x1b", b"\r", b"\x0b", b"\x0c") if c in text]
    escaped = text.count(rb"\n") + text.count(rb"\x1b")
    say(
        not raw_bytes and escaped >= 2,
        "control characters are written out, not sent to the terminal",
        f"raw {raw_bytes or 0}, written out {escaped}",
    )

    shown = ask_one(args.inside, "/settings", (header, "<b>rv</b>"))
    say(
        shown.status == 200 and "<b>rv</b>" not in shown.body and "&lt;b&gt;rv" in shown.body,
        "a name with HTML in it is shown as text",
        shown.status,
    )


PARTS = {
    "authentik-setup": authentik_setup,
    "route": route,
    "signin": signin,
    "astray": astray,
    "pass": run_pass,
    "mode": mode,
    "open": open_path,
    "names": names,
    "signout": signout,
    "back": back,
    "forge": forge,
}


def main() -> int:
    p = argparse.ArgumentParser(description=(__doc__ or "").split("\n", 1)[0])
    p.add_argument("part", choices=sorted(PARTS))
    p.add_argument("--provider", choices=sorted(LOGIN_HOST), default="authelia")
    p.add_argument("--port", type=int, default=0, help="the stack's published https port")
    p.add_argument("--ca", default=None, help="the check's own certificate authority")
    p.add_argument("--jar", default="", help="this visitor's cookies (written with mode 600)")
    p.add_argument("--user", default="rvalice")
    p.add_argument("--header", default="Remote-User", help="HOUNDARR_AUTH_PROXY_HEADER in use")
    p.add_argument("--container", default="", help="Houndarr's container, for its log")
    p.add_argument("--inside", default="", help="a container on the proxy's network")
    p.add_argument("--outside", default="", help="a container on another network")
    p.add_argument("--mock", default="http://sso-mock:9100/sonarr")
    p.add_argument("--phase", choices=("first", "again"), default="first")
    p.add_argument("--builtin", action="store_true")
    p.add_argument("--no-search", action="store_true")
    p.add_argument("--shows", choices=("name", "mail"), default="name")
    p.add_argument("--direct", type=int, default=0, help="a published port of Houndarr itself")
    p.add_argument("--save", default="", help="where mode keeps two page parts for back")
    p.add_argument("--out", default="", help="where authentik-setup writes the token")
    p.add_argument("--cap", type=int, default=100, help="seconds route and authentik-setup wait")
    args = p.parse_args()
    args.password = os.environ.get("RV_PASS", "")
    if not args.password:
        print("sso-visit: RV_PASS is not set", file=sys.stderr)
        return 2
    try:
        PARTS[args.part](args)
    except (
        SiteError,
        OSError,
        ValueError,
        subprocess.SubprocessError,
        http.client.HTTPException,
    ) as exc:
        say(False, f"part {args.part} could not go on", f"{type(exc).__name__}: {exc}")
    return 1 if FAILS else 0


if __name__ == "__main__":
    sys.exit(main())
