"""Full tier: what homepage.sh asks of the real Homepage, a browser and the widget address.

    uv run --frozen --group e2e python homepage.py nginx              the proxy's config, on stdout
    uv run --frozen --group e2e python homepage.py services           services.yaml, on stdout
    uv run --frozen --group e2e python homepage.py prepare            an instance and a key each
    uv run --frozen --group e2e python homepage.py contract           curl examples, the key's rules
    uv run --frozen --group e2e python homepage.py cards CHECK...     read cards in a browser
    uv run --frozen --group e2e python homepage.py refresh            a card left open reads again
    uv run --frozen --group e2e python homepage.py links [ENGINE...]  arrive from another site
    uv run --frozen --group e2e python homepage.py rekey VARIANT      new key; the old one stops
    uv run --frozen --group e2e python homepage.py revoke VARIANT     no key; the address refuses
    uv run --frozen --group e2e python homepage.py renew VARIANT      a key by the Admin dialog
    uv run --frozen --group e2e python homepage.py unhealthy VARIANT  an instance with an error
    uv run --frozen --group e2e python homepage.py watch CARD         a card left open meanwhile
    uv run --frozen --group e2e python homepage.py toggle VARIANT     flip every instance on or off

A CHECK is numbers:CARD:VARIANT (the four numbers equal the widget address and Houndarr's own
dashboard), broken:CARD:REGEX (the card shows Homepage's error and its details match), or
zero:CARD (the first three numbers are 0). VARIANT is lax, strict, base or sso.

nginx and services take their text from the docs pages and change only names, addresses and the
key; they exit 2 when the text they replace is gone. homepage.sh sources rv.sh first. Keys live
in $RV_TMP/hp-VARIANT.key (mode 600) and are never printed.
One PASS, FAIL or NOT RUN line per check, then "homepage-WHAT: PASS|FAIL" (not for nginx and
services). Exit: 0 PASS, 1 FAIL, 2 usage or a changed docs example.
"""

import base64
import contextlib
import hashlib
import json
import os
import re
import sys
import time
from typing import Any

import rvlib
from rvlib import check, doc, instances, key_of, port, rows, save_key, swap

HOST = os.environ["RV_HOST"]
HOMEPAGE_DOC = "guides/homepage-integration.md"
WIDGET_DOC = "reference/widget-api.md"
PLACEHOLDER = "hndarr_xxxxxxxxxxxxxxxxxxxxxxxxxx"
DOCS_WIDGET = "http://houndarr:8877/api/v1/widget"
DOCS_PROXIED = "https://example.com/houndarr/api/v1/widget"
SIGNED_IN_AS = "rvuser"

# Homepage opens from a site of its own: a browser takes the last two labels of a .localhost
# name as the site, so <host>-dash.localhost and <host>.localhost are two sites.
DASH = f"http://dash.{HOST}-dash.localhost:{port(49)}"
DASH_SAME_SITE = f"http://dash.{HOST}.localhost:{port(49)}"
LINKS = f"http://links.{HOST}-dash.localhost:{port(51)}"
# variant: the address a browser uses, and its published port
VARIANTS = {
    "lax": (f"http://lax.{HOST}.localhost:{port(48)}", port(48)),
    "strict": (f"http://strict.{HOST}.localhost:{port(50)}", port(50)),
    "base": (f"http://base.{HOST}.localhost:{port(51)}/houndarr", port(51)),
    "sso": (f"http://sso.{HOST}.localhost:{port(51)}", port(51)),
}
# card: the variant its link opens, the address Homepage's container reads, whose key it holds
CARDS = {
    "Houndarr": ("lax", DOCS_WIDGET, "lax"),
    "Wrong key": ("lax", DOCS_WIDGET, ""),
    "Sub-path": ("base", "http://houndarr-base:8877/api/v1/widget", "base"),
    "Sub-path by proxy": ("base", DOCS_PROXIED, "base"),
    "Proxy sign-in": ("sso", "http://houndarr-sso:8877/api/v1/widget", "sso"),
    "Strict": ("strict", "http://houndarr-strict:8877/api/v1/widget", "strict"),
}
VARIANT_PARTS = ("rekey", "revoke", "renew", "toggle", "unhealthy")
FIELDS = ("eligible", "gated", "unreleased", "searches_7d")


def site(variant: str, sign_in: bool = True) -> Any:
    """A visitor of one Houndarr; the proxy signs an sso visitor in by itself."""
    base, published = VARIANTS[variant]
    guest = rvlib.visitor(base, published, sign_in and variant != "sso")
    if variant == "sso":
        guest.go("GET", "/")
    return guest


def widget(variant: str, headers: dict[str, str] | None = None) -> tuple[int, dict[str, str], Any]:
    """Read the widget address with only a key, as a dashboard does."""
    send = {"X-Api-Key": key_of(f"hp-{variant}")} if headers is None else headers
    status, head, body = site(variant, sign_in=False).go("GET", "/api/v1/widget", None, send, True)
    return status, head, json.loads(body)


def container(variant: str) -> str:
    """The running container of a variant; base has a second one after its update."""
    names = [f"{rvlib.PREFIX}hp-{variant}-new", f"{rvlib.PREFIX}hp-{variant}"]
    running = rvlib.docker("ps", "--format", "{{.Names}}").split()
    return next(name for name in names if name in running)


# ------------------------------------------------------------ configs from the docs


def nginx() -> None:
    location = doc("guides/reverse-proxy.md", "Serving from a sub-path", "nginx")
    location = swap(location, "http://houndarr:8877;", "http://houndarr-base:8877;")
    lax, strict = VARIANTS["lax"][0], VARIANTS["strict"][0]
    opens = f"window.open(&quot;{lax}/&quot;, &quot;_blank&quot;)"
    links = (
        "<!doctype html><title>Links</title>"
        f'<a id="lax" href="{lax}/">Houndarr</a> <a id="strict" href="{strict}/">Strict</a> '
        f'<button id="window" onclick="{opens}">New window</button> '
        f'<iframe id="frame" src="{lax}/"></iframe>'
    )
    print(f"""# The docs' sub-path example, under the docs' host name, with a home-made certificate.
server {{
    listen 80;
    listen 443 ssl;
    server_name example.com base.{HOST}.localhost;
    ssl_certificate /etc/nginx/ssl/cert.pem;
    ssl_certificate_key /etc/nginx/ssl/key.pem;
{location}}}
# A proxy that signs every visitor in under one name.
server {{
    listen 80;
    server_name sso.{HOST}.localhost;
    location / {{
        resolver 127.0.0.11 valid=2s ipv6=off;
        set $houndarr houndarr-sso;
        proxy_pass http://$houndarr:8877;
        proxy_set_header Host $http_host;
        proxy_set_header Remote-User {SIGNED_IN_AS};
        proxy_set_header X-Forwarded-For $remote_addr;
    }}
}}
# Another site, with the kinds of link dashboards make.
server {{
    listen 80;
    server_name links.{HOST}-dash.localhost;
    location / {{
        default_type text/html;
        return 200 '{links}';
    }}
}}""")


def services() -> None:
    page = (rvlib.DOCS / HOMEPAGE_DOC).read_text(encoding="utf-8")
    if DOCS_PROXIED not in page:
        print(f"{HOMEPAGE_DOC} no longer names {DOCS_PROXIED}", file=sys.stderr)
        raise SystemExit(2)
    group, entry = doc(HOMEPAGE_DOC, "Add Houndarr to `services.yaml`", "yaml").split("\n", 1)
    out = [group + "\n"]
    for card, (variant, address, key) in CARDS.items():
        text = swap(entry, "- Houndarr:", f"- {card}:")
        text = swap(text, "href: http://houndarr:8877\n", f"href: {VARIANTS[variant][0]}\n")
        text = swap(text, f"url: {DOCS_WIDGET}\n", f"url: {address}\n")
        # A card without a key of its own keeps the page's placeholder, as a hasty reader would.
        if key:
            text = swap(text, PLACEHOLDER, key_of(f"hp-{key}"), "the placeholder key")
        out.append(text)
    sys.stdout.write("".join(out))


# ------------------------------------------------------------ over HTTP


def new_key(variant: str) -> str:
    status, _, body = site(variant).go("POST", "/settings/api-key/generate")
    found = re.search(r"hndarr_[A-Za-z0-9_-]+", body)
    if status != 200 or found is None:
        raise RuntimeError(f"{variant}: generating a key answered {status}")
    return found.group(0)


def prepare() -> None:
    """Give each Houndarr a second library with all three searches on, and a widget key.

    Upgrade searches count only under Searches, so a card's four numbers differ from each other.
    The others get one to three more libraries, never searched, so theirs differ between cards.
    """
    for number, variant in enumerate(VARIANTS):
        guest = site(variant)
        more = {"base": 1, "sso": 2, "strict": 3}.get(variant, 0)
        for app in ("sonarr", "lidarr", "readarr")[:more]:
            idle = {
                "name": f"Idle {app}",
                "type": app,
                "url": f"http://hp-mock:9100/{app}",
                "api_key": f"rv-{app}-key",
                "connection_verified": "true",
                "sleep_interval_mins": "1440",
            }
            status, _, _ = guest.go("POST", "/settings/instances", idle)
            check(status == 200, f"{variant}: a library without searches is added", str(status))
        form = {
            "name": "Library",
            "type": "radarr",
            "url": "http://hp-mock:9100/radarr",
            "api_key": "rv-radarr-key",
            "connection_verified": "true",
            "search_order": "chronological",
            "sleep_interval_mins": "1440",
            "missing_enabled": "on",
            "batch_size": str(3 + number % 2),
            "hourly_cap": "0",
            "cutoff_enabled": "on",
            "cutoff_batch_size": "2",
            "cutoff_hourly_cap": "0",
            "upgrade_enabled": "on",
            "upgrade_batch_size": "2",
            "upgrade_hourly_cap": "5",
        }
        status, _, _ = guest.go("POST", "/settings/instances", form)
        check(status == 200, f"{variant}: a library with all three searches is added", str(status))
        save_key(f"hp-{variant}", new_key(variant))
    end = time.monotonic() + 100
    for variant in VARIANTS:
        guest, ready = site(variant), False
        while not ready and time.monotonic() < end:
            seen = instances(guest)
            ready = all(int(one.get("monitored_total") or 0) > 0 for one in seen) and any(
                one["name"] == "Library" and one.get("last_cycle_end") for one in seen
            )
            if not ready:
                time.sleep(3)
        check(ready, f"{variant}: its first searches are done")


def run_curl(script: str, key: str = "") -> str:
    """Run a docs command as printed, in a container on Homepage's network, with KEY filled in."""
    text = swap(script, PLACEHOLDER, key, "the placeholder key") if key else script
    network = f"{rvlib.PREFIX}hp-net"
    shell = ("run", "--rm", "-i", "--network", network, "--entrypoint", "sh", rvlib.IMAGE, "-s")
    return rvlib.docker(*shell, stdin=text).replace("\r", "")


def shape(value: Any) -> Any:
    """Field names and value types of a JSON answer."""
    if isinstance(value, dict):
        return {name: shape(inner) for name, inner in value.items()}
    return type(value).__name__


def first_line(answer: str) -> str:
    return answer.split("\n", 1)[0]


def contract() -> None:
    key = key_of("hp-lax")
    want = shape(json.loads(doc(WIDGET_DOC, "Success response", "json")))
    test = doc(HOMEPAGE_DOC, "Test the endpoint from the Homepage network", "bash")
    answer = run_curl(test, key)
    body = answer.partition("\n\n")[2]
    ok = answer.startswith("HTTP/1.1 200")
    check(ok, "Homepage page: its curl test answers 200", first_line(answer))
    real = json.loads(body) if ok else {}
    check(shape(real) == want, "the answer has the fields and types the page shows", shape(real))
    stamp = str(real.get("generated_at"))
    check(stamp.endswith("Z") and "T" in stamp, "generated_at is a UTC time ending in Z", stamp)
    answer = run_curl(test)
    ok = answer.startswith("HTTP/1.1 401")
    check(ok, "the same command with the page's placeholder key answers 401", first_line(answer))

    answer = run_curl(doc(WIDGET_DOC, "Curl examples", "bash", 1), key)
    ok = answer.startswith("{") and shape(json.loads(answer)) == want
    check(ok, "widget page: the first example prints the JSON alone")
    answer = run_curl(doc(WIDGET_DOC, "Curl examples", "bash", 2), key)
    ok = answer.startswith("HTTP/1.1 200")
    check(ok, "widget page: the second example shows 200 and headers", first_line(answer))
    answer = run_curl(doc(WIDGET_DOC, "Curl examples", "bash", 3))
    named = doc(WIDGET_DOC, "Curl examples", "http", 1).strip()
    ok = answer.startswith("HTTP/1.1 401") and named.lower() in answer.lower()
    check(ok, "widget page: the third example gets 401 with the header the page names", named)

    raw = key.removeprefix("hndarr_")
    size = len(base64.urlsafe_b64decode(raw + "=" * (-len(raw) % 4)))
    ok = key.startswith("hndarr_") and size == 32
    check(ok, "keys page: hndarr_ and 32 random bytes", f"{size} bytes")
    digest = hashlib.sha256(key.encode()).hexdigest()
    stored = rows(container("lax"), "SELECT hash, last_used_at FROM widget_api_key")
    ok = len(stored) == 1 and stored[0]["hash"] == digest
    check(ok, "keys page: the database holds one key, as its SHA-256", f"{len(stored)} row(s)")
    check(bool(stored and stored[0]["last_used_at"]), "keys page: last used is noted after a read")
    find = "exec 3<&0; cat /data/* 2> /dev/null | grep -acF -f /dev/fd/3 - || true"
    seen = [
        rvlib.docker("exec", "-i", container("lax"), "sh", "-c", find, stdin=text).strip()
        for text in (key, digest)
    ]
    ok = seen[0] == "0" and int(seen[1] or 0) > 0
    name = "keys page: the key itself is in no file of the data folder"
    check(ok, name, f"key x{seen[0]}, control (its hash) x{seen[1]}")

    browser = site("lax")
    status, _, _ = browser.go("GET", "/api/v1/widget")
    control, _, _ = browser.go("GET", "/api/status")
    ok = status == 401 and control == 200
    check(ok, "a signed-in browser without the key gets 401", f"{status}, control {control}")
    guest = site("lax", sign_in=False)
    status, _, _ = guest.go("GET", f"/api/v1/widget?X-Api-Key={key}", None, None, True)
    check(status == 401, "a key in the address does not count", str(status))
    for method, path in (
        ("GET", "/api/status"),
        ("GET", "/api/logs"),
        ("GET", "/settings"),
        ("POST", "/api/instances/1/run-now"),
        ("POST", "/settings/api-key/revoke"),
    ):
        status, head, _ = guest.go(method, path, None, {"X-Api-Key": key}, True)
        ok = status == 302 and head.get("location") == "/login"
        check(ok, f"the key opens nothing else: {method} {path}", str(status))
    status, _, _ = widget("sso", {"Remote-User": SIGNED_IN_AS})
    check(status == 401, "proxy sign-in: the proxy's name without the key gets 401", str(status))
    status, _, _ = widget("sso")
    check(status == 200, "proxy sign-in: the key alone is enough", str(status))
    for variant in ("lax", "strict"):
        no_token = {"X-CSRF-Token": ""}
        status, _, _ = site(variant).go("POST", "/settings/api-key/revoke", None, no_token)
        kept = len(rows(container(variant), "SELECT hash FROM widget_api_key"))
        ok = status == 403 and kept == 1
        check(ok, f"{variant}: a change without the page's token is refused", str(status))


def rekey(variant: str) -> None:
    name, sql = f"hp-{variant}", "SELECT hash, last_used_at FROM widget_api_key"
    old, before = key_of(name), rows(container(variant), sql)
    save_key(name, new_key(variant))
    after = rows(container(variant), sql)
    ok = len(after) == 1 and after[0]["last_used_at"] is None and after != before
    label = f"{variant}: one key, new and never used"
    check(ok, label, f"{len(before)} then {len(after)} row(s)")
    save_key(f"{name}-old", old)  # part down looks for it in the logs too
    status, _, _ = widget(variant, {"X-Api-Key": old})
    check(status == 401, f"{variant}: the old key gets 401 at once", str(status))
    status, _, _ = widget(variant)
    check(status == 200, f"{variant}: the new key works", str(status))
    tries = [widget(variant, {"X-Api-Key": "hndarr_wrong"})[0] for _ in range(6)]
    status, _, _ = widget(variant)
    ok = tries == [401] * 5 + [429] and status == 200
    check(ok, f"{variant}: after a 429 the current key works right away", [*tries, status])


def revoke(variant: str) -> None:
    status, _, _ = widget(variant)
    check(status == 200, f"{variant}: control, the key works before", str(status))
    status, _, body = site(variant).go("POST", "/settings/api-key/revoke")
    ok = status == 200 and "Not configured" in body
    check(ok, f"{variant}: Revoke leaves no key", str(status))
    status, head, _ = widget(variant)
    ok = status == 401 and head.get("www-authenticate") == "ApiKey"
    check(ok, f"{variant}: the revoked key gets 401", str(status))


def renew(variant: str) -> None:
    """Make a key the way the page says: Settings > Admin > API key, Generate key, copy, close."""
    from playwright.sync_api import sync_playwright

    save_key(f"hp-{variant}-revoked", key_of(f"hp-{variant}"))  # as rekey does with the old one
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        context = browser.new_context(viewport={"width": 1280, "height": 900})
        browser_sign_in(context, variant)
        page = context.new_page()
        page.goto(VARIANTS[variant][0] + "/settings")
        page.locator("#admin-toggle").click()
        page.locator("#admin-api-key").get_by_role("button", name="Generate key").click()
        dialog = page.locator("#api-key-reveal-modal")
        dialog.wait_for(timeout=15000)
        found = re.search(r"hndarr_[A-Za-z0-9_-]+", dialog.inner_html())
        shown = dialog.locator("[data-copy-api-key]").count() == 1 and found is not None
        check(shown, f"{variant}: Generate key shows the key with a Copy button")
        if found is None:
            return
        save_key(f"hp-{variant}", found.group(0))
        dialog.locator("[data-close-api-key-reveal]").first.click()
        dialog.wait_for(state="hidden", timeout=15000)
        left = found.group(0) in page.content()
        page.reload()
        page.locator("#admin-api-key").wait_for(state="attached")
        again = found.group(0) in page.content()
        browser.close()
    # The page says the key shows once. Until the dialog closes it stands in the page.
    label = f"{variant}: once closed, the key is on the page no more"
    check(not left and not again, label, f"after closing {left}, after a reload {again}")
    status, _, _ = widget(variant)
    check(status == 200, f"{variant}: a new key works after the revoke", str(status))


def toggle(variant: str) -> None:
    guest = site(variant)
    for one in instances(guest):
        status, _, _ = guest.go("POST", f"/settings/instances/{one['id']}/toggle-enabled")
        check(status == 200, f"{variant}: {one['name']} switched", str(status))


def unhealthy(variant: str) -> None:
    """An instance with an error leaves the totals, as the pages say, and comes back."""
    name, mock = "Library", f"{rvlib.PREFIX}hp-mock"
    ask = "import sys, urllib.request as u; u.urlopen(u.Request('http://localhost:9100/__rules__', "
    ask += "sys.stdin.buffer.read(), {'Content-Type': 'application/json'}, method='PUT')).read()"
    guest = site(variant)

    def turn(rules: str, marked: bool) -> tuple[int, int]:
        """Set the mock's faults and search once more; the card's totals, the healthy ones' sum."""
        rvlib.docker("exec", "-i", mock, "python", "-c", ask, stdin=rules)
        ident = next(one["id"] for one in instances(guest) if one["name"] == name)
        guest.go("POST", f"/api/instances/{ident}/run-now")
        end, seen = time.monotonic() + 90, instances(guest)
        # The other Radarr instance searches every minute and meets the same faults.
        while {bool(one["active_error"]) for one in seen if one["type"] == "radarr"} != {marked}:
            if time.monotonic() > end:
                raise RuntimeError(f"{variant}: its Radarr instances did not follow the mock")
            time.sleep(2)
            seen = instances(guest)
        time.sleep(21)  # the totals are kept for 20 s
        for _ in range(4):
            total = sum(int(widget(variant)[2]["totals"][field]) for field in FIELDS[:3])
            healthy = [x for x in instances(guest) if x["enabled"] and not x["active_error"]]
            want = sum(int(one["monitored_total"] or 0) for one in healthy)
            if total == want:
                break
            time.sleep(7)  # a search ran between the two reads
        return total, want

    less, healthy = turn('[{"match": "/radarr/api/v3/wanted", "status": 401}]', True)
    check(0 < less == healthy, f"{variant}: an instance with an error is left out", [less, healthy])
    back, healthy = turn("[]", False)
    ok = less < back == healthy
    check(ok, f"{variant}: and counts again once it is healthy", [less, back, healthy])


# ------------------------------------------------------------ in a browser

READ_CARD = """card => ({
  blocks: [...card.querySelectorAll('.service-block')].map(b => ({
    label: b.querySelector('.service-block-label').textContent.trim(),
    value: b.querySelector('.service-block-value').textContent.trim(),
  })),
  error: card.querySelector('details') ? card.querySelector('details').textContent : '',
})"""
EVERY_CARD = """() => [...document.querySelectorAll('li.service')].every(card => {
  const values = [...card.querySelectorAll('.service-block-value')];
  return card.querySelector('details') || (values.length
    && values.every(one => one.textContent.trim() !== '-'));
})"""
READ_PAGE = """() => {
  const marker = document.querySelector('#app-content [data-page-key]');
  return {
    path: location.pathname,
    key: marker ? marker.dataset.pageKey : '',
    signIn: !!document.querySelector('input[name="password"]'),
  };
}"""
READ_DASHBOARD = """() => ['eligible', 'gated', 'unrel']
  .map(n => Number(document.querySelector('.dash-lh__stat-value--' + n).textContent))
  .concat(Number(document.querySelector('.dash-lh__eyebrow').textContent
    .match(/([0-9]+) item/)[1]))"""
LOGGED = (
    "SELECT COUNT(*) AS n FROM search_log WHERE action = 'searched' "
    "AND timestamp > strftime('%Y-%m-%dT%H:%M:%fZ', 'now', '-7 days')"
)


def read_card(page: Any, card: str) -> dict[str, Any]:
    """Load Homepage and wait until CARD shows numbers or an error; it first paints dashes."""
    page.goto(DASH)
    item = page.locator(f'li.service[data-name="{card}"]')
    item.wait_for(timeout=40000)
    end = time.monotonic() + 30
    seen: dict[str, Any] = {"blocks": [], "error": ""}
    while time.monotonic() < end:
        seen = item.evaluate(READ_CARD)
        if seen["error"] or (seen["blocks"] and all(b["value"] != "-" for b in seen["blocks"])):
            break
        page.wait_for_timeout(300)
    return seen


def browser_sign_in(context: Any, variant: str) -> None:
    page = context.new_page()
    page.goto(VARIANTS[variant][0] + "/")
    if page.locator('input[name="password"]').count():
        page.fill('input[name="username"]', "admin")
        page.fill('input[name="password"]', os.environ["RV_PASS"])
        page.click('button[type="submit"]')
    page.locator('#app-content [data-page-key="dashboard"]').wait_for(state="attached")
    page.close()


def numbers(page: Any, card: str, variant: str) -> list[int]:
    """Compare a card with the widget address, Houndarr's dashboard and the search log."""
    seen: dict[str, Any] = {"blocks": [], "error": ""}
    shown: list[int] = []
    want: list[int] = []
    own: list[int] = []
    logged = -1
    good = False
    for _ in range(4):
        before = widget(variant)[2].get("totals", {})
        seen = read_card(page, card)
        page.goto(VARIANTS[variant][0] + "/")
        page.locator(".dash-lh__stat-value--eligible").wait_for(timeout=20000)
        own = page.evaluate(READ_DASHBOARD)
        logged = rows(container(variant), LOGGED)[0]["n"]
        want = [before.get(field, -1) for field in FIELDS]
        shown = [int(re.sub(r"\D", "", b["value"]) or -1) for b in seen["blocks"]]
        good = shown == want and own == [*want[:3], before.get("tracked")] and logged == want[3]
        if good or seen["error"]:
            break
        page.wait_for_timeout(6000)  # a search ran between two of the reads
    labels = [b["label"] for b in seen["blocks"]]
    ok = labels == ["Eligible", "Gated", "Unreleased", "Searches"]
    check(ok, f"{card}: the four labels", labels or seen["error"][:200])
    counts = {"card": shown, "widget": want, "dashboard": own, "log": logged}
    check(good, f"{card}: its numbers equal Houndarr's dashboard, log and widget address", counts)
    ok = len(set(shown)) == 4 and 0 not in shown
    check(ok, f"{card}: four different numbers, so a swapped label would show", shown)
    return shown


def cards(wanted: list[str]) -> None:
    from playwright.sync_api import Error as PlaywrightError
    from playwright.sync_api import sync_playwright

    checks = [tuple((one + "::").split(":", 2)) for one in wanted]
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        context = browser.new_context(viewport={"width": 1280, "height": 900})
        for variant in sorted({rest.rstrip(":") for kind, _, rest in checks if kind == "numbers"}):
            browser_sign_in(context, variant)
        page = context.new_page()
        own: dict[str, list[int]] = {}
        for kind, card, rest in checks:
            if kind == "numbers":
                own[card] = numbers(page, card, rest.rstrip(":"))
            elif kind == "broken":
                error = re.sub(r"\s+", " ", read_card(page, card)["error"])
                ok = "API Error" in error and re.search(rest.removesuffix("::"), error) is not None
                check(ok, f"{card}: shows an error with its reason", error or "no error shown")
            else:
                values = [b["value"] for b in read_card(page, card)["blocks"]]
                check(values[:3] == ["0", "0", "0"], f"{card}: the totals are zero", values)
        apart = ("Houndarr", "Sub-path", "Proxy sign-in", "Strict")
        servers = [own[card] for card in apart if card in own]
        if len(servers) > 1:
            ok = len({tuple(one) for one in servers}) == len(servers)
            check(ok, "each card shows its own Houndarr", servers)
        page.goto(DASH)
        page.locator('li.service[data-name="Houndarr"]').wait_for(timeout=40000)
        # A picture for a person, once every card is read.
        with contextlib.suppress(PlaywrightError):
            page.wait_for_function(EVERY_CARD, timeout=30000)
        page.wait_for_timeout(1500)
        shot = rvlib.ART / "shots" / f"homepage-{time.strftime('%H%M%S')}.png"
        page.screenshot(path=str(shot))
        browser.close()


def refresh() -> None:
    """Leave Homepage open: the page's refreshInterval must make a card ask Houndarr again."""
    from playwright.sync_api import sync_playwright

    entry = doc(HOMEPAGE_DOC, "Add Houndarr to `services.yaml`", "yaml")
    found = re.search(r"refreshInterval: (\d+)", entry)
    every = int(found.group(1)) / 1000 if found else 0
    seen: list[float] = []

    def note(request: Any) -> None:
        if "/api/services/proxy" in request.url and "service=Strict&" in f"{request.url}&":
            seen.append(time.monotonic())

    with sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        page = browser.new_page()
        page.on("request", note)
        page.goto(DASH)
        page.wait_for_timeout(int(every * 1000) + 8000)
        browser.close()
    gaps = [round(b - a, 1) for a, b in zip(seen, seen[1:], strict=False)]
    ok = every > 0 and any(abs(gap - every) <= 4 for gap in gaps)
    label = f"a card left open reads Houndarr again after the page's {every:.0f} seconds"
    check(ok, label, f"{len(seen)} reads, gaps {gaps}")


def watch(card: str) -> None:
    """Keep one page of Homepage open while Houndarr goes away and comes back."""
    from playwright.sync_api import sync_playwright

    with sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        page = browser.new_page()
        read_card(page, card)
        rvlib.info("the card is open")
        item, began, turns = page.locator(f'li.service[data-name="{card}"]'), time.monotonic(), []
        while time.monotonic() - began < 240 and len(turns) < 2:
            page.wait_for_timeout(500)
            seen = item.evaluate(READ_CARD)
            numbers_now = seen["blocks"] and all(b["value"] != "-" for b in seen["blocks"])
            state = "error" if seen["error"] else "numbers" if numbers_now else ""
            if state == ("error" if not turns else "numbers"):
                turns.append(round(time.monotonic() - began))
                rvlib.info(f"the open card shows its {state} after {turns[-1]} s")
        browser.close()
    ok = len(turns) == 2
    label = f"{card}: a page left open shows the outage and then the numbers, without a reload"
    check(ok, label, turns)


def where(page: Any) -> str:
    """Name the page a link ended on: dashboard, sign-in, or its path."""
    page.wait_for_load_state("domcontentloaded")
    page.wait_for_timeout(400)
    state = page.evaluate(READ_PAGE)
    if state["key"] == "dashboard" and not state["signIn"]:
        return "dashboard"
    if state["signIn"] and state["path"].endswith("/login"):
        return "sign-in"
    return str(state["path"])


def from_card(context: Any, dash: str, card: str) -> str:
    """Click a card's name on Homepage, which opens a new tab."""
    page = context.new_page()
    page.goto(dash)
    link = page.locator(f'li.service[data-name="{card}"] a.service-title-text')
    link.wait_for(timeout=40000)
    with context.expect_page(timeout=15000) as opened:
        link.click()
    ended = where(opened.value)
    opened.value.close()
    page.close()
    return ended


def links_in(engine: str, browser: Any, context: Any) -> None:
    def ends(want: str, name: str, ended: str) -> None:
        check(ended == want, f"{engine}: {name}", ended)

    guest = browser.new_context()
    name = "control, a visitor who never signed in lands on the sign-in page"
    ends("sign-in", name, from_card(guest, DASH, "Houndarr"))
    name = "lax, Homepage's link opens Houndarr signed in"
    ends("dashboard", name, from_card(context, DASH, "Houndarr"))
    name = "strict, Homepage's link asks for a sign-in"
    ends("sign-in", name, from_card(context, DASH, "Strict"))
    typed = context.new_page()
    typed.goto(VARIANTS["strict"][0] + "/")
    name = "strict, control, the same session is good when the address is typed"
    ends("dashboard", name, where(typed))

    # What Homarr and Organizr make: a link to a page, and a window a script opens.
    for element, name, want in (
        ("#lax", "lax, a plain link on another site opens Houndarr signed in", "dashboard"),
        ("#strict", "strict, a plain link on another site asks for a sign-in", "sign-in"),
    ):
        page = context.new_page()
        page.goto(LINKS)
        page.click(element)
        page.wait_for_url(lambda url: not url.startswith(LINKS), timeout=15000)
        ends(want, name, where(page))
        page.close()
    page = context.new_page()
    page.goto(LINKS)
    with context.expect_page(timeout=15000) as opened:
        page.click("#window")
    name = "lax, a window another site's script opens is signed in"
    ends("dashboard", name, where(opened.value))
    asks = page.frame_locator("#frame").locator('input[name="password"]').count()
    shown = "sign-in" if asks else "dashboard"
    rvlib.info(f"{engine}: in a frame of another site Houndarr shows its {shown} page")
    if engine == "chromium":
        name = "strict, control, a link from the same site opens Houndarr signed in"
        ends("dashboard", name, from_card(context, DASH_SAME_SITE, "Strict"))
        name = "the proxy signs in a visitor who comes from Homepage"
        ends("dashboard", name, from_card(context, DASH, "Proxy sign-in"))


def links(engines: list[str]) -> None:
    from playwright.sync_api import Error as PlaywrightError
    from playwright.sync_api import TimeoutError as PlaywrightTimeout
    from playwright.sync_api import sync_playwright

    with sync_playwright() as playwright:
        for engine in engines:
            try:
                browser = getattr(playwright, engine).launch()
                context = browser.new_context(viewport={"width": 1280, "height": 900})
                for variant in ("lax", "strict"):
                    browser_sign_in(context, variant)
            except PlaywrightError as exc:
                why = str(exc).strip().split("\n")[0][:160]
                if engine == "chromium" or isinstance(exc, PlaywrightTimeout):
                    check(False, f"{engine} opens Houndarr", why)
                else:
                    rvlib.not_run(engine, why)
                continue
            links_in(engine, browser, context)
            browser.close()


def main() -> int:
    what, rest = (sys.argv[1] if len(sys.argv) > 1 else ""), sys.argv[2:]
    if what in ("nginx", "services") and not rest:
        globals()[what]()
        return 0
    if what in ("prepare", "contract", "refresh") and not rest:
        globals()[what]()
    elif what in VARIANT_PARTS and len(rest) == 1 and rest[0] in VARIANTS:
        globals()[what](rest[0])
    elif what == "watch" and len(rest) == 1:
        watch(rest[0])
    elif what == "cards" and rest:
        cards(rest)
    elif what == "links":
        links(rest or ["chromium", "firefox", "webkit"])
    else:
        print(__doc__, file=sys.stderr)
        return 2
    return rvlib.verdict(f"homepage-{what}")


if __name__ == "__main__":
    sys.exit(main())
