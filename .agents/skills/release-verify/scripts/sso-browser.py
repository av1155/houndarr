"""Full tier, sso: sign in on the provider's real login page and use Houndarr, in Chromium.

    uv run --frozen --group e2e python sso-browser.py PROVIDER PORT [--user NAME] [--mock URL]
        [--label LABEL] [--shows name|mail]
    uv run --frozen --group e2e python sso-browser.py authentik PORT --menu

sso-provider.sh runs it as its stage `browser`, from $RV_WT with rv.sh's environment (RV_PASS,
RV_ART). PROVIDER is a name sso-provider.sh knows and PORT the stack's https port.
Every name under example.com goes to 127.0.0.1:PORT and every other host is refused, so the
addresses are the docs' own and nothing leaves the machine. The certificate is the check's own;
sso-visit.py verifies it, and here the browser is told to accept it.

Walks: Settings without a session (the provider's page has to come up), the login form typed and
sent, Admin's name, an instance added with a connection test (the CSRF token has to come from the
cookie on the very first page), Dashboard, Logs, Log out (the provider's session stays, so the
dashboard is back), a factory reset with a wrong name and with the right one, typed in the dialog.
The refusal's 422 has to show up in the console record, so an empty record means something.
Then the provider's session ends while the page is open: what Run now and a click in the
navigation do are NOTEs to judge, and a reload has to lead to the login page.

--menu goes through step 1 of the Authentik tab in Authentik's own admin pages instead, as its
administrator (SSO_AK_ADMIN), and looks for every name the step prints in bold, in its order. It
leaves the form before the end: sso-visit.py has made the application through the API.

Writes $RV_ART/logs/sso-browser-PROVIDER.json and screenshots sso-PROVIDER-NN-*.png in
$RV_ART/shots/, with LABEL after PROVIDER when a second walk must not replace the first. One
PASS, FAIL or NOTE line per step, then "sso-browser PROVIDER: PASS|FAIL".
Exit: 0 PASS, 1 FAIL.
"""

import argparse
import json
import os
import re
import sys
from pathlib import Path
from urllib.parse import urlsplit

from playwright.sync_api import Error as PlaywrightError
from playwright.sync_api import Page, Route, expect, sync_playwright

HOME = "https://houndarr.example.com"
LOGIN_HOST = {
    "authentik": "authentik.example.com",
    "authelia": "auth.example.com",
    "oauth2-proxy": "dex.example.com",
    "nginx": "auth.example.com",
    "caddy": "auth.example.com",
    "nginx-authentik": "authentik.example.com",
    "nginx-oauth2-proxy": "dex.example.com",
}
MAIL = {"andré": "andre", "niccolà": "niccola", "用户": "yonghu"}


class Walk:
    def __init__(self, page: Page, provider: str, name: str) -> None:
        self.page = page
        self.provider = provider
        self.name = name
        self.steps: list[dict[str, object]] = []
        self.console: list[str] = []
        self.expected: list[str] | None = None
        self.shots = Path(os.environ["RV_ART"]) / "shots"
        page.on("console", self.heard)
        page.on("pageerror", lambda err: self.console.append(f"pageerror: {err}"))

    def heard(self, message: object) -> None:
        kind, text = getattr(message, "type", ""), getattr(message, "text", "")
        source = (getattr(message, "location", None) or {}).get("url", "")
        # Only what Houndarr's own pages report; the provider's page is not this check's subject.
        if kind == "error" and source.startswith(HOME):
            found = self.console if self.expected is None else self.expected
            found.append(f"{urlsplit(source).path}: {text[:200]}")

    def say(self, ok: bool | None, what: str, seen: object = "") -> None:
        word = "NOTE" if ok is None else "PASS" if ok else "FAIL"
        print(f"{word}  browser: {what}{f': {seen}' if seen != '' else ''}", flush=True)
        label = re.sub("[^a-z]+", "-", what.lower())[:40].strip("-")
        shot = str(self.shots / f"sso-{self.name}-{len(self.steps):02d}-{label}.png")
        try:
            self.page.screenshot(path=shot)
        except PlaywrightError as exc:
            shot = f"none: {str(exc)[:80]}"
        self.steps.append({"ok": ok, "step": what, "seen": str(seen), "shot": shot})

    def host(self) -> str:
        return urlsplit(self.page.url).hostname or ""

    def where(self) -> str:
        parts = urlsplit(self.page.url)
        return f"{parts.hostname}{parts.path}"

    def idle(self) -> None:
        expect(
            self.page.locator(".htmx-request, .htmx-settling, .htmx-swapping, .htmx-added")
        ).to_have_count(0)

    def sign_in(self, user: str, password: str) -> None:
        """Type into the page the provider shows and press Enter, as a person does."""
        page = self.page
        login = LOGIN_HOST[self.provider]
        self.press_start()
        if login == "authentik.example.com":
            page.locator("input[name=uidField]").fill(user)
            page.keyboard.press("Enter")
            page.locator("ak-stage-password input[name=password]").fill(password)
        elif login == "dex.example.com":
            page.locator("#login").fill(f"{MAIL.get(user, user)}@example.com")
            page.locator("#password").fill(password)
        else:
            page.locator("#username-textfield").fill(user)
            page.locator("#password-textfield").fill(password)
        page.keyboard.press("Enter")
        if login == "dex.example.com":
            # Dex asks once more, since oauth2-proxy sends approval_prompt=force.
            page.wait_for_url(re.compile(r"/approval\?|^https://houndarr\."), timeout=30_000)
            if urlsplit(page.url).path == "/approval":
                page.get_by_role("button", name="Grant Access").click()
        page.wait_for_url(f"{HOME}/**", timeout=30_000)
        page.wait_for_load_state("networkidle")

    def press_start(self) -> None:
        """oauth2-proxy shows a page with one button before the provider's own."""
        start = self.page.locator('form[action="/oauth2/start"] button')
        if start.count():
            start.first.click()
            self.page.wait_for_url(f"https://{LOGIN_HOST[self.provider]}/**", timeout=30_000)

    def close_news(self) -> bool:
        """Close What's new when it opened by itself; the page behind it takes no click."""
        button = self.page.get_by_role("button", name="Got it")
        try:
            button.wait_for(state="visible", timeout=4_000)
        except PlaywrightError:
            return False
        button.click()
        expect(self.page.locator("dialog[open]")).to_have_count(0)
        return True

    def open_admin(self) -> None:
        """Open Admin and wait until it stands still, as the repo's browser suite does."""
        panel = self.page.locator("#admin-grouped")
        if panel.get_attribute("data-open") != "true":
            self.page.locator("#admin-toggle").click()
        expect(panel).to_have_attribute("data-open", "true")
        self.page.wait_for_function(
            "() => document.getElementById('admin-body')?.style.height === 'auto'", timeout=5_000
        )

    def add_instance(self, mock: str) -> None:
        page = self.page
        page.locator("#add-instance-btn").click()
        form = page.locator('form[data-form-mode="add"]')
        expect(form).to_be_visible()
        self.idle()
        form.locator('input[name="name"]').fill("Browser Sonarr")
        form.locator('select[name="type"]').select_option("sonarr")
        form.locator('input[name="url"]').fill(mock)
        form.locator('input[name="api_key"]').fill("rv-sonarr-key")
        with page.expect_response(lambda r: "/test-connection" in r.url) as got:
            form.locator("button[data-test-connection-btn]").click()
        tested = got.value.status
        self.idle()
        status = page.locator("#instance-connection-status")
        expect(status).to_contain_text("Connected to")
        expect(form.locator("#instance-submit-btn")).to_be_enabled(timeout=10_000)
        form.evaluate("form => form.requestSubmit()")
        expect(page.locator("#instance-tbody")).to_contain_text("Browser Sonarr", timeout=10_000)
        self.say(tested == 200, "an instance is added with a connection test", tested)

    def reset(self, name: str) -> int:
        """Type RESET and NAME into the dialog; returns the answer's status."""
        page = self.page
        self.open_admin()
        page.locator('[data-confirm-reset="factory"]').click()
        dialog = page.locator("#confirm-dialog")
        expect(dialog).to_be_visible()
        page.locator("#confirm-phrase-input").fill("RESET")
        page.locator("#confirm-username-input").fill(name)
        go = page.locator("#confirm-go")
        expect(go).to_be_enabled()
        page.wait_for_timeout(300)  # the panel comes in over 220 ms
        with page.expect_response(lambda r: "/factory-reset" in r.url) as got:
            go.click()
        return got.value.status


def over(w: Walk) -> None:
    """The provider's session ends while a page of Houndarr is open."""
    page = w.page
    page.locator('.pill-nav a[href="/"]').click()
    expect(page.locator('#app-content [data-page-key="dashboard"]')).to_have_count(1)
    w.idle()
    for cookie in page.context.cookies():
        if not cookie["name"].startswith("houndarr_"):
            page.context.clear_cookies(name=cookie["name"], domain=cookie["domain"])
    for what, press in (
        ("Run now", page.get_by_role("button", name="Run now").first),
        ("a click in the navigation", page.locator('.pill-nav a[href="/logs"]')),
    ):
        if w.host() != "houndarr.example.com":
            break
        press.click()
        toast, said = page.locator("#toast"), ""
        for _ in range(20):
            page.wait_for_timeout(200)
            if toast.is_visible():
                said = (toast.text_content() or "").strip() or said
        if w.host() == LOGIN_HOST[w.provider]:
            w.say(True, f"session over, {what} leads to the login page", w.where())
            continue
        w.say(None, f"session over, {what}", f"stays on {w.where()}, message {said!r}")
        page.wait_for_timeout(5_000)  # the message goes by itself
    page.reload()
    page.wait_for_load_state("networkidle")
    w.press_start()
    w.say(w.host() == LOGIN_HOST[w.provider], "and a reload leads to the login page", w.where())


def walk(w: Walk, user: str, password: str, mock: str, shown_as: str) -> None:
    page = w.page
    w.expected = []  # oauth2-proxy answers at Houndarr's address, with a 403
    page.goto(f"{HOME}/settings")
    page.wait_for_load_state("networkidle")
    w.press_start()
    w.say(w.host() == LOGIN_HOST[w.provider], "the provider's login page comes up", w.where())
    w.sign_in(user, password)
    w.expected = None
    w.say(
        w.where() == "houndarr.example.com/settings", "signed in, on the page asked for", w.where()
    )
    if w.close_news():
        w.say(
            None,
            "What's new opened by itself on an install with nothing in it yet",
            "the setup page marks the release as seen, and proxy sign-in never runs it",
        )
    w.open_admin()
    shown = page.locator("#admin-security span.font-mono").first.text_content() or ""
    w.say(shown.strip() == shown_as, "Admin shows the name", shown.strip())
    w.say(page.locator("#admin-security input[type=password]").count() == 0, "no password form")
    w.add_instance(mock)

    for path, key in (("/", "dashboard"), ("/logs", "logs"), ("/settings", "settings")):
        page.locator(f'.pill-nav a[href="{path}"]').click()
        expect(page.locator(f'#app-content [data-page-key="{key}"]')).to_have_count(1)
        w.idle()
        w.say(urlsplit(page.url).path == path, f"the navigation opens {key}", w.where())

    page.locator("button.nav-logout").click()
    page.wait_for_load_state("networkidle")
    front = page.locator('#app-content [data-page-key="dashboard"]').count()
    w.say(
        w.where() == "houndarr.example.com/" and front == 1,
        "Log out leads to the dashboard, the provider's session is still there",
        w.where(),
    )

    page.locator('.pill-nav a[href="/settings"]').click()
    expect(page.locator('#app-content [data-page-key="settings"]')).to_have_count(1)
    w.idle()
    w.expected = []  # the refusal below is a 422, which the browser puts into the console
    status = w.reset("somebody else")
    flash = page.locator("[data-admin-flash]")
    expect(flash).to_contain_text("does not match")
    said = (flash.text_content() or "").strip()
    w.say(status == 422, "another name resets nothing", f"{status} {said}")
    heard, w.expected = w.expected, None
    label = "control: the console record holds that refusal"
    w.say(any("422" in line for line in heard), label, "; ".join(heard))
    status = w.reset(shown_as)
    page.wait_for_url(f"{HOME}/", timeout=15_000)
    page.wait_for_load_state("networkidle")
    left = page.evaluate("async () => (await (await fetch('/api/status')).json()).instances.length")
    empty = status == 200 and left == 0
    w.say(empty, "the name resets Houndarr, the dashboard is empty", f"{left} instances")
    errors = "; ".join(w.console[:3])
    w.say(not errors, "no error in the console of Houndarr's pages", errors or "none")

    w.close_news()
    page.locator('.pill-nav a[href="/settings"]').click()
    expect(page.locator('#app-content [data-page-key="settings"]')).to_have_count(1)
    w.idle()
    w.add_instance(mock)  # for a Run now button
    w.expected = []
    over(w)


def menu(w: Walk) -> None:
    page = w.page
    guide = Path(os.environ["RV_DOCS"]) / "guides" / "sso-proxy-auth.md"
    step = guide.read_text(encoding="utf-8").split("**Step 1", 1)[1].split("**Step 2", 1)[0]
    step = step.split("**", 1)[1]  # the end of the step's own bold title
    names = [" ".join(name.split()) for name in re.findall(r"\*\*([^*]+)\*\*", step)]
    page.goto("https://authentik.example.com/if/flow/default-authentication-flow/?next=/if/admin/")
    page.locator("input[name=uidField]").fill("akadmin")
    page.keyboard.press("Enter")
    page.locator("ak-stage-password input[name=password]").fill(os.environ["SSO_AK_ADMIN"])
    page.keyboard.press("Enter")
    page.wait_for_url(re.compile(r"^https://authentik\.example\.com/if/admin/"))
    for name in names:
        if " > " in name:
            group, item = name.split(" > ", 1)
            page.goto("https://authentik.example.com/if/admin/#/administration/overview")
            page.reload()  # out of whatever form is open
            button = page.get_by_role("button", name=group, exact=True).first
            button.wait_for()
            link = page.get_by_role("link", name=item, exact=True).first
            if not link.is_visible():
                button.click()
            link.click()
            w.say(True, f"docs: step 1, {name}", w.where())
            continue
        if name == "Copy token":  # "Open the new outpost and click"
            page.get_by_role("link", name="houndarr").or_(
                page.get_by_role("button", name="houndarr")
            ).first.click()
        # The last one: a form lies over the page it was opened from.
        found = page.get_by_text(name, exact=True).locator("visible=true").last
        found.wait_for()
        w.say(True, f"docs: step 1, {name}")
        if name in ("New Application", "Proxy Provider", "Forward auth (single application)"):
            found.click()
        if name == "New Application":
            page.locator('input[name="name"]').first.fill("Look")
        if name in ("New Application", "Proxy Provider"):  # the page leaves Next to the reader
            page.get_by_role("button", name="Next").locator("visible=true").last.click()
            page.wait_for_timeout(1_500)


def main() -> int:
    p = argparse.ArgumentParser(description=(__doc__ or "").split("\n", 1)[0])
    p.add_argument("provider", choices=sorted(LOGIN_HOST))
    p.add_argument("port", type=int)
    p.add_argument("--user", default="andré")
    p.add_argument("--mock", default="http://sso-mock:9100/sonarr")
    p.add_argument("--shows", choices=("name", "mail"), default="name")
    p.add_argument("--menu", action="store_true", help="Authentik's own pages, step 1 of its tab")
    p.add_argument("--label", default="", help="part of the names of this walk's files")
    args = p.parse_args()
    name = f"{args.provider}-{args.label}" if args.label else args.provider
    name = f"{name}-menu" if args.menu else name
    with sync_playwright() as play:
        rule = f"MAP *.example.com 127.0.0.1:{args.port}"
        browser = play.chromium.launch(args=[f"--host-resolver-rules={rule}"])
        context = browser.new_context(
            ignore_https_errors=True, locale="en-US", viewport={"width": 1280, "height": 900}
        )

        def only_ours(route: Route) -> None:
            host = urlsplit(route.request.url).hostname or ""
            if host.endswith(".example.com"):
                route.continue_()
            else:
                route.abort()

        context.route("**/*", only_ours)
        w = Walk(context.new_page(), args.provider, name)
        w.page.set_default_timeout(20_000)
        try:
            shown = f"{MAIL.get(args.user, args.user)}@example.com"
            shown = shown if args.shows == "mail" else args.user
            if args.menu:
                menu(w)
            else:
                walk(w, args.user, os.environ["RV_PASS"], args.mock, shown)
        except (PlaywrightError, AssertionError) as exc:
            reason = str(exc).splitlines()[0][:200]
            w.say(False, "the walk could not go on", f"at {w.where()}: {reason}")
        browser.close()
    out = Path(os.environ["RV_ART"]) / "logs" / f"sso-browser-{name}.json"
    result = {"provider": args.provider, "steps": w.steps, "console": w.console}
    out.write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    failed = any(step["ok"] is False for step in w.steps)
    print(f"sso-browser {args.provider}: {'FAIL' if failed else 'PASS'}")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
