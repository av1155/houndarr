"""Full tier, proxies: use a proxied Houndarr in a real browser at the address the docs give it.

    uv run --frozen --group e2e python proxies-browser.py BASE LABEL --connect HOST:PORT \
        --ca-cert FILE --mock URL [--engine NAME] [--want-protocol h2]

Run it from $RV_WT after sourcing rv.sh (RV_PASS, RV_ART). BASE is the public address, such as
https://example.com/houndarr, with no port: the browser really asks for port 443. A small proxy
inside this script answers its CONNECT requests, sends that one host name to --connect, refuses
every other host and writes down who was asked for, so no name is looked up and nothing leaves
the machine. --ca-cert is the check's own certificate authority. Chromium trusts exactly that
authority's key and is first shown to refuse the site without it; Firefox and WebKit cannot be
given one here and run with certificate errors ignored.

Walks: the sign-in page, Dashboard, Logs, Settings and Help, an instance added with a connection
test (MOCK is its address as Houndarr reaches it), a page opened with a slash too many, Back and
Forward, Log out, and a page asked for after it. PASS when every step lands where it should, every
request of the page stays on BASE's host and under its path, over https, none answers 400 or more,
the console has no error, the session cookie is Secure and HttpOnly, and Chromium's protocol is
--want-protocol when given. The stylesheet also asks Google Fonts, as the docs say; this script
answers that itself with an empty file.

Writes $RV_ART/logs/proxies-browser-LABEL.json and screenshots in $RV_ART/shots/. One PASS or FAIL
line per step, then "proxies-browser LABEL: PASS|FAIL". Exit: 0 PASS, 1 FAIL, 2 usage.
"""

import argparse
import base64
import contextlib
import hashlib
import json
import os
import re
import socket
import subprocess
import sys
import threading
from pathlib import Path
from urllib.parse import urlsplit

from playwright.sync_api import Browser, Page, Response, expect, sync_playwright
from playwright.sync_api import Error as PlaywrightError

# WebKit names an in-flight request a navigation dropped; the browser suite allows both.
DROPPED = re.compile(r"^htmx:[A-Za-z]+$|access control checks\.?$")
# The stylesheet imports them (security/overview.md says so).
FONTS = re.compile(r"^https://fonts\.(googleapis|gstatic)\.com/")


class Mapper(threading.Thread):
    """An HTTP proxy that tunnels one host name to one address and refuses the rest."""

    def __init__(self, name: str, target: tuple[str, int]) -> None:
        super().__init__(daemon=True)
        self.name_wanted = name
        self.target = target
        self.asked: dict[str, int] = {}
        self.listener = socket.create_server(("127.0.0.1", 0))
        self.port = self.listener.getsockname()[1]

    def run(self) -> None:
        while True:
            client, _ = self.listener.accept()
            threading.Thread(target=self.serve, args=(client,), daemon=True).start()

    def serve(self, client: socket.socket) -> None:
        try:
            head = b""
            while b"\r\n\r\n" not in head:
                part = client.recv(4096)
                if not part:
                    return
                head += part
            method, where = head.split(b"\r\n", 1)[0].decode("latin-1").split(" ")[:2]
            self.asked[where] = self.asked.get(where, 0) + 1
            if method != "CONNECT" or where != f"{self.name_wanted}:443":
                client.sendall(b"HTTP/1.1 403 Forbidden\r\nContent-Length: 0\r\n\r\n")
                client.close()
                return
            server = socket.create_connection(self.target, 20)
            server.settimeout(None)
            client.sendall(b"HTTP/1.1 200 Connection established\r\n\r\n")
            threading.Thread(target=self.pump, args=(server, client), daemon=True).start()
            self.pump(client, server)
        except OSError:
            client.close()

    @staticmethod
    def pump(source: socket.socket, sink: socket.socket) -> None:
        with contextlib.suppress(OSError):
            while data := source.recv(65536):
                sink.sendall(data)
        for end in (source, sink):
            with contextlib.suppress(OSError):
                end.shutdown(socket.SHUT_RDWR)


def key_hash(pem: Path) -> str:
    """The base64 SHA-256 of a certificate's public key, the form Chromium's switch takes."""
    command = ["openssl", "x509", "-in", str(pem), "-noout", "-pubkey"]
    key = subprocess.run(command, check=True, capture_output=True, text=True).stdout  # noqa: S603
    der = base64.b64decode("".join(key.splitlines()[1:-1]))
    return base64.b64encode(hashlib.sha256(der).digest()).decode()


class Walk:
    def __init__(self, page: Page, args: argparse.Namespace, shots: Path) -> None:
        self.page = page
        self.base = args.base.rstrip("/")
        self.label = args.label
        self.mock = args.mock
        self.shots = shots
        self.origin = "{0.scheme}://{0.netloc}".format(urlsplit(self.base))
        self.prefix = urlsplit(self.base).path
        self.requests: list[dict[str, object]] = []
        self.errors: list[str] = []
        self.steps: list[dict[str, object]] = []
        page.on("request", lambda r: self.requests.append({"method": r.method, "url": r.url}))
        page.on("response", self.answered)
        page.on("console", lambda m: self.errors.append(m.text) if m.type == "error" else None)
        page.on("pageerror", lambda e: self.errors.append(f"pageerror: {e.message}"))

    def answered(self, response: Response) -> None:
        self.requests.append({"status": response.status, "url": response.url})

    def say(self, ok: bool, step: str, detail: str = "") -> None:
        print(f"{'PASS' if ok else 'FAIL'}  {step}{': ' + detail if detail else ''}", flush=True)
        self.steps.append({"step": step, "ok": ok, "detail": detail})

    def at(self) -> str:
        return self.page.url.split("?")[0]

    def shot(self, name: str) -> None:
        self.page.screenshot(path=str(self.shots / f"proxies-{self.label}-{name}.png"))

    def shell(self, step: str, route: str, key: str) -> None:
        """The page is the one asked for, with the header, the nav and Log out around it."""
        page = self.page
        page.wait_for_url(re.compile(rf"^{re.escape(self.base + route)}/?(\?.*)?$"), timeout=15000)
        expect(page.locator(f'#app-content [data-page-key="{key}"]')).to_be_attached(timeout=15000)
        whole = (
            page.locator("header nav").count() > 0 and page.locator("button.nav-logout").count() > 0
        )
        self.say(whole, step, self.at())

    def settle(self) -> None:
        busy = ".htmx-request, .htmx-settling, .htmx-swapping, .htmx-added"
        expect(self.page.locator(busy)).to_have_count(0, timeout=15000)

    def sign_in(self, password: str) -> None:
        page = self.page
        page.goto(f"{self.base}/", wait_until="load")
        self.say(
            self.at() == f"{self.base}/login", "a visitor is sent to the sign-in page", self.at()
        )
        self.shot("login")
        page.fill("input[name=username]", "admin")
        page.fill("input[name=password]", password)
        with page.expect_response(lambda r: r.request.method == "POST", timeout=20000) as sent:
            page.click("button[type=submit]")
        if sent.value.status != 303:
            self.say(
                False, "sign-in form", f"{sent.value.status} (429: this visitor's limit is on)"
            )
            raise PlaywrightError("no sign-in")
        self.shell("sign in, Dashboard", "/", "dashboard")
        news = page.locator("dialog#changelog-modal[open]")
        page.wait_for_load_state("networkidle", timeout=15000)
        if news.count():
            news.get_by_role("button", name="Got it").click()
            expect(news).to_have_count(0, timeout=10000)

    def pages(self) -> None:
        page = self.page
        for route, key in (("/logs", "logs"), ("/settings", "settings"), ("/", "dashboard")):
            page.locator(f'.pill-nav a[data-shell-route="{route}"]').click()
            self.shell(f"menu to {key}", route, key)
            self.settle()
        page.goto(f"{self.base}/settings/", wait_until="load")
        self.shell("a slash too many still opens Settings", "/settings", "settings")
        page.locator('a[href$="/settings/help"]:visible').first.click()
        self.shell("Help", "/settings/help", "settings-help")

    def add_instance(self) -> None:
        page = self.page
        name = f"Browser {self.label}"
        page.goto(f"{self.base}/settings", wait_until="load")
        self.settle()
        page.get_by_role("button", name=re.compile(r"add\s*instance", re.I)).first.click()
        form = page.locator('form[data-form-mode="add"]')
        expect(form).to_be_visible(timeout=15000)
        self.settle()
        form.locator('input[name="name"]').fill(name)
        form.locator('select[name="type"]').select_option("sonarr")
        form.locator('input[name="url"]').fill(self.mock)
        form.locator('input[name="api_key"]').fill("rv-sonarr-key")
        form.locator("button[data-test-connection-btn]").click()
        note = page.locator("#instance-connection-status")
        expect(note).to_contain_text("Connected to", timeout=20000)
        self.say(True, "connection test", " ".join((note.text_content() or "").split())[:80])
        save = form.locator("#instance-submit-btn")
        expect(save).to_be_enabled(timeout=10000)
        save.click()
        expect(page.locator("#instance-tbody")).to_contain_text(name, timeout=15000)
        self.say(True, "instance saved", name)
        self.shot("settings")

    def back_and_forward(self) -> None:
        page = self.page
        self.settle()
        page.locator('.pill-nav a[data-shell-route="/logs"]').click()
        self.shell("menu to logs again", "/logs", "logs")
        self.settle()
        page.go_back()
        self.shell("Back to Settings", "/settings", "settings")
        page.go_forward()
        self.shell("Forward to Logs", "/logs", "logs")
        self.settle()

    def sign_out(self) -> None:
        page = self.page
        page.locator("button.nav-logout").click()
        page.wait_for_url(re.compile(rf"^{re.escape(self.base)}/login"), timeout=15000)
        self.say(True, "Log out", self.at())
        page.goto(f"{self.base}/settings", wait_until="load")
        self.say(
            self.at() == f"{self.base}/login", "signed out, Settings asks to sign in", self.at()
        )

    def judge(self) -> None:
        urls = sorted({str(r["url"]) for r in self.requests})
        inside = [u for u in urls if u.startswith(f"{self.origin}{self.prefix}/")]
        inside += [u for u in urls if u.split("?")[0] == self.base]
        outside = [
            u
            for u in urls
            if u not in inside and not u.startswith(("data:", "blob:")) and not FONTS.match(u)
        ]
        self.say(
            len(inside) > 10 and not outside,
            "every request stays under the public address, over https",
            f"{len(inside)} addresses" if not outside else ", ".join(outside[:4]),
        )
        bad = [
            f"{r['status']} {r['url']}"
            for r in self.requests
            if int(str(r.get("status", 0))) >= 400
        ]
        self.say(not bad, "no request was refused or failed", ", ".join(bad[:4]))
        errors = [e for e in self.errors if not DROPPED.search(e)]
        self.say(not errors, "no console error", " | ".join(errors[:3])[:300])


def refuses_unknown_ca(browser: Browser, base: str) -> tuple[bool, str]:
    page = browser.new_page()
    try:
        page.goto(f"{base}/", timeout=20000)
    except PlaywrightError as exc:
        found = re.search(r"net::ERR_\w+", str(exc))
        return bool(found and "CERT" in found.group(0)), found.group(0) if found else str(exc)[:120]
    finally:
        page.close()
    return False, "the page opened"


def run(args: argparse.Namespace, password: str, art: Path) -> tuple[bool, dict[str, object]]:
    where, _, port = args.connect.rpartition(":")
    mapper = Mapper(urlsplit(args.base).hostname or "", (where, int(port)))
    mapper.start()
    proxy = {"server": f"http://127.0.0.1:{mapper.port}"}
    chromium = args.engine == "chromium"
    trust = [f"--ignore-certificate-errors-spki-list={key_hash(Path(args.ca_cert))}"]
    with sync_playwright() as pw:
        kind = getattr(pw, args.engine)
        control = (True, "")
        if chromium:
            plain = kind.launch(headless=True, proxy=proxy)
            control = refuses_unknown_ca(plain, args.base.rstrip("/"))
            plain.close()
        browser = kind.launch(headless=True, proxy=proxy, args=trust if chromium else [])
        context = browser.new_context(
            viewport={"width": 1280, "height": 800}, ignore_https_errors=not chromium
        )
        context.route(
            FONTS, lambda route: route.fulfill(status=200, content_type="text/css", body="")
        )
        walk = Walk(context.new_page(), args, art / "shots")
        if chromium:
            walk.say(control[0], "without the check's CA the browser refuses the site", control[1])
        stopped = ""
        try:
            walk.sign_in(password)
            jar = {c["name"]: c for c in context.cookies()}
            session = jar.get("houndarr_session", {})
            walk.say(
                bool(session.get("secure")) and bool(session.get("httpOnly")),
                "session cookie is Secure and HttpOnly",
            )
            if chromium:
                got = walk.page.evaluate(
                    "() => performance.getEntriesByType('navigation')[0].nextHopProtocol"
                )
                want = args.want_protocol
                walk.say(not want or got == want, "protocol", f"{got}, want {want or 'any'}")
            walk.pages()
            walk.add_instance()
            walk.back_and_forward()
            walk.sign_out()
        except (PlaywrightError, AssertionError) as exc:
            stopped = " ".join(str(exc).split())[:400]
            walk.say(False, "the walk stopped", f"{stopped} (at {walk.at()})")
            walk.shot("stopped")
        walk.judge()
        version = browser.version
        browser.close()
    ok = all(bool(s["ok"]) for s in walk.steps)
    return ok, {
        "base": args.base,
        "engine": f"{args.engine} {version}",
        "steps": walk.steps,
        "hosts_asked": mapper.asked,
        "console": walk.errors,
        "requests": walk.requests,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    parser.add_argument("base")
    parser.add_argument("label")
    parser.add_argument("--connect", required=True)
    parser.add_argument("--ca-cert", required=True)
    parser.add_argument("--mock", required=True)
    parser.add_argument("--engine", choices=("chromium", "firefox", "webkit"), default="chromium")
    parser.add_argument("--want-protocol", default="")
    args = parser.parse_args()
    password = os.environ.get("RV_PASS", "")
    art = Path(os.environ.get("RV_ART", ""))
    if not password or not os.environ.get("RV_ART") or not art.is_dir():
        print("proxies-browser: source rv.sh first (RV_PASS and RV_ART)", file=sys.stderr)
        return 2
    for folder in ("shots", "logs"):
        (art / folder).mkdir(exist_ok=True)
    ok, results = run(args, password, art)
    out = art / "logs" / f"proxies-browser-{args.label}.json"
    out.write_text(json.dumps(results, indent=1), encoding="utf-8")
    print(f"evidence: {out}")
    print(f"proxies-browser {args.label}: {'PASS' if ok else 'FAIL'}")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
