"""Full tier: Houndarr against the real *arr apps the compatibility page names, except Sonarr.

    .venv/bin/python real-apps.py table      name, image, env prefix and alias, for real-apps.sh
    .venv/bin/python real-apps.py nginx      the gateway's config, on stdout
    .venv/bin/python real-apps.py ready      keys, versions and ports, against the docs
    .venv/bin/python real-apps.py seed       a small library, through the API and the database
    .venv/bin/python real-apps.py first      set Houndarr up with a real app (e2e-pass.py)
    .venv/bin/python real-apps.py connect    the connection test, right and wrong in every way
    .venv/bin/python real-apps.py tls        https with a certificate made here
    .venv/bin/python real-apps.py host       host.docker.internal on an engine that lacks the name,
                                             with the page's extra_hosts; bare: without it
    .venv/bin/python real-apps.py extra      the page's extra_hosts value for it, on stdout
    .venv/bin/python real-apps.py search     every search, its command as documented, tags, queue
    .venv/bin/python real-apps.py control    the same with a planted fault in four of the apps
    .venv/bin/python real-apps.py base       the app's own URL base and Allowed Hosts
    .venv/bin/python real-apps.py outage     each app stopped and started again
    .venv/bin/python real-apps.py rotate     each app's API key replaced
    .venv/bin/python real-apps.py before     one instance per app on the previous release
    .venv/bin/python real-apps.py after      the same data on this release
    .venv/bin/python real-apps.py again      sign in and search after a restart (e2e-pass.py)
    .venv/bin/python real-apps.py close      no key in any log, row or answer

real-apps.sh sources rv.sh, starts the containers and calls this. Apps run side by side. What an
app received is read back from the app itself (its command list), never from Houndarr. The apps'
keys are their own, live in $RV_TMP/ia-APP.key (mode 600), reach Houndarr in a form body and are
never printed. An app that is not up, or could not be given a library, is NOT RUN.
One PASS, FAIL, NOT RUN or INFO line per check, then "real-apps-WHAT: PASS|FAIL".
Exit: 0 PASS, 1 FAIL, 2 usage or a changed docs example.
"""

import html
import http.client
import json
import os
import re
import secrets
import sys
import threading
import time
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from typing import Any

import rvlib
from rvlib import check, docker, info, instances, key_of, not_run, port, save_key

HOST = os.environ["RV_HOST"]
COMPAT_DOC = "reference/compatibility.md"
COMMANDS_DOC = "reference/search-commands.md"
TROUBLE_DOC = "guides/troubleshoot-connection.md"
FILMS = (603, 550, 13, 680, 155, 27205, 157336, 238, 278, 424, 120, 121, 122, 11, 105, 329, 78, 62)
ARTISTS = (
    "056e4f3e-d505-4dad-8ec1-d04f521cbb56",  # Daft Punk
    "a74b1b7f-71a5-4011-9441-d0b5e4122711",  # Radiohead, the one with the tag
    "83d91898-7763-47d7-b03b-b92132375c47",  # Pink Floyd
)
AUTHORS = ("Andy Weir", "Ted Chiang")  # the second gets the tag


@dataclass(frozen=True, slots=True)
class App:
    name: str
    kind: str
    row: str
    alias: str
    port: int
    api: str
    prefix: str
    leaf: str
    default_image: str

    @property
    def container(self) -> str:
        return f"{rvlib.PREFIX}ia-{self.name}"

    @property
    def image(self) -> str:
        return os.environ.get(f"RV_{self.name.upper()}_IMAGE") or self.default_image

    @property
    def url(self) -> str:
        return f"http://{self.alias}:{self.port}"


_LSIO = "lscr.io/linuxserver"
_BOOK = ("readarr", "Readarr")
APPS = {
    app.name: app
    for app in (
        App("radarr", "radarr", "Radarr", "radarr", 7878, "v3", "RADARR", "movieId",
            f"{_LSIO}/radarr:version-7.1.2.11103"),
        App("lidarr", "lidarr", "Lidarr", "lidarr", 8686, "v1", "LIDARR", "albumId",
            f"{_LSIO}/lidarr:3.1.6.5079-ls50"),
        App("readarr", *_BOOK, "readarr", 8787, "v1", "READARR", "bookId",
            f"{_LSIO}/readarr:develop-0.4.18.2805-ls157"),
        App("bookshelf", *_BOOK, "bookshelf", 8787, "v1", "READARR", "bookId",
            "ghcr.io/pennydreadful/bookshelf:hardcover-v0.4.21.182"),
        App("chaptarr", *_BOOK, "chaptarr", 8789, "v1", "Chaptarr", "bookId",
            "chaptarr/chaptarr:0.9.1000"),
        App("faustvii", *_BOOK, "faustvii", 8787, "v1", "READARR", "bookId", ""),
        App("whisparr2", "whisparr_v2", "Whisparr v2", "whisparr", 6969, "v3", "WHISPARR",
            "episodeId", "ghcr.io/hotio/whisparr:v2-2.3.0-release.455"),
        App("whisparr3", "whisparr_v3", "Whisparr v3", "whisparr3", 6969, "v3", "WHISPARR",
            "movieId", "ghcr.io/hotio/whisparr:v3-3.6.5-release.1886"),
    )
}  # fmt: skip
# The quality profiles the library uses, by the ids a new app gives them.
PROFILES = {"radarr": (4,), "lidarr": (2,), "readarr": (1,), "chaptarr": (1, 2)} | {
    "whisparr_v2": (4,),
    "whisparr_v3": (4,),
}
API_OF = {"radarr": "v3", "sonarr": "v3", "lidarr": "v1", "readarr": "v1"} | {
    "whisparr_v2": "v3",
    "whisparr_v3": "v3",
}
GROUPED = {
    "lidarr": ("artist_context", ("lidarr", "cutoff_lidarr", "upgrade_lidarr")),
    "readarr": ("author_context", ("readarr", "cutoff_readarr", "upgrade_readarr")),
    "whisparr_v2": ("season_context", ("whisparr_v2", "upgrade_whisparr_v2")),
}


def running() -> list[App]:
    """The apps real-apps.sh started, in the order of APPS."""
    names = (rvlib.TMP / "ia-apps").read_text(encoding="utf-8").split()
    return [app for app in APPS.values() if app.name in names]


def plan_of(app: App) -> dict[str, Any] | None:
    """What the app's library was given, or None when it has none."""
    note = rvlib.TMP / f"ia-{app.name}.json"
    if not note.is_file():
        return None
    plan: dict[str, Any] = json.loads(note.read_text(encoding="utf-8"))
    return plan


def side_by_side(work: Callable[[App], None], apps: list[App], library: bool = False) -> None:
    """Run WORK for every app at once; an app that breaks its own run is a FAIL, not a crash."""
    if library:
        for app in apps:
            if plan_of(app) is None:
                not_run(app.name, "it has no library; see part seed")
        apps = [app for app in apps if plan_of(app) is not None]
    with ThreadPoolExecutor(max(1, len(apps))) as pool:
        jobs = {app.name: pool.submit(work, app) for app in apps}
    for name, job in jobs.items():
        problem = job.exception()
        if problem is not None:
            check(False, f"{name}: the part ran to its end", f"{type(problem).__name__}: {problem}")


# ------------------------------------------------------------ the apps


def call(app: App, path: str, method: str = "GET", body: object = None) -> tuple[int, Any]:
    """Ask an app over its own API, the way its owner's browser would; 0 means no answer."""
    base = (rvlib.TMP / f"ia-{app.name}.base").read_text(encoding="utf-8")
    link = http.client.HTTPConnection("127.0.0.1", port(53), timeout=100)
    send = {"X-Api-Key": key_of(f"ia-{app.name}"), "Content-Type": "application/json"}
    data = None if body is None else json.dumps(body)
    try:
        link.request(method, f"/x/{app.name}{base}/api/{app.api}/{path}", data, send)
        answer = link.getresponse()
        text = answer.read().decode("utf-8", "replace")
    except (OSError, http.client.HTTPException):
        return 0, ""
    finally:
        link.close()
    try:
        return answer.status, json.loads(text)
    except ValueError:
        return answer.status, text


def ask(app: App, path: str, method: str = "GET", body: object = None) -> Any:
    status, data = call(app, path, method, body)
    if 200 <= status < 300:
        return data
    why = ""
    if isinstance(data, list):
        why = "; ".join(str(one.get("errorMessage")) for one in data if isinstance(one, dict))
    raise RuntimeError(f"{app.name} {method} {path.split('?')[0]}: HTTP {status} {why}".strip())


def wait_up(app: App, cap: float = 120) -> None:
    end = time.monotonic() + cap
    while call(app, "system/status")[0] != 200:
        if time.monotonic() > end:
            raise RuntimeError(f"{app.name} did not answer within {cap:.0f} s")
        time.sleep(1)


def restart(app: App) -> None:
    docker("stop", "-t", "30", app.container)
    docker("start", app.container)
    wait_up(app)


def configure(app: App, url_base: str = "", hosts: str = "") -> None:
    """Fill in the app's own URL Base and Allowed Hosts and restart it, as its help text asks."""
    now = ask(app, "config/host")
    change = {"urlBase": url_base}
    if "allowedHosts" in now:
        change["allowedHosts"] = hosts
    ask(app, f"config/host/{now['id']}", "PUT", {**now, **change})
    (rvlib.TMP / f"ia-{app.name}.base").write_text(url_base, encoding="utf-8")
    restart(app)


def library(app: App) -> dict[int, dict[str, Any]]:
    """Every item of the app with its state, tags and parent, from the app itself."""
    found: dict[int, dict[str, Any]] = {}
    if app.kind == "whisparr_v2":
        for series in ask(app, "series"):
            for one in ask(app, f"episode?seriesId={series['id']}"):
                parent = (series["id"], one["seasonNumber"])
                found[one["id"]] = {
                    "tags": series["tags"],
                    "parent": parent,
                    "file": one["hasFile"],
                }
                found[one["id"]]["monitored"] = one["monitored"]
        return found
    if app.kind in ("lidarr", "readarr"):
        parents, items, link, files = {
            "lidarr": ("artist", "album", "artistId", "trackFileCount"),
            "readarr": ("author", "book", "authorId", "bookFileCount"),
        }[app.kind]
        tags = {one["id"]: one["tags"] for one in ask(app, parents)}
        for one in ask(app, items):
            count = (one.get("statistics") or {}).get(files, 0)
            found[one["id"]] = {"tags": tags[one[link]], "parent": one[link], "file": count > 0}
            found[one["id"]] |= {"monitored": one["monitored"], "kind": one.get("mediaType", "")}
        return found
    for one in ask(app, "movie"):
        found[one["id"]] = {"tags": one["tags"], "parent": 0, "file": one["hasFile"]}
        found[one["id"]]["monitored"] = one["monitored"]
    return found


def wanted(app: App, kind: str) -> set[int]:
    answer = ask(app, f"wanted/{kind}?page=1&pageSize=500&monitored=true")
    return {one["id"] for one in answer["records"]}


# ------------------------------------------------------------ Houndarr


class Houndarr:
    """One Houndarr container and a signed-in visitor of it."""

    def __init__(self, name: str = "houndarr", offset: int = 52) -> None:
        self.container = f"{rvlib.PREFIX}ia-{name}"
        self.base = f"http://{name}-ia.{HOST}.localhost:{port(offset)}"
        self.published = port(offset)
        self._lock = threading.Lock()
        self._text, self._read = "", 0.0

    def visit(self) -> Any:
        return rvlib.visitor(self.base, self.published)

    def set_up(self) -> None:
        """Create the admin account of a new install."""
        form = {"username": "admin", "password": os.environ["RV_PASS"]}
        guest = rvlib.visitor(self.base, self.published, sign_in=False)
        guest.go("POST", "/setup", {**form, "password_confirm": form["password"]})

    def log(self, fresh: bool = False) -> str:
        """The container's log, read again at most every two seconds unless it must be FRESH."""
        with self._lock:
            if fresh or time.monotonic() - self._read > 2:
                self._text, self._read = rvlib.logs(self.container), time.monotonic()
            return self._text

    def rows(self, where: str) -> list[dict[str, Any]]:
        """Log rows of the instances WHERE picks, oldest first."""
        columns = "s.id, i.name, s.item_id, s.search_kind, s.action, s.reason, s.cycle_trigger"
        text = "replace(coalesce(s.message, ''), char(10), ' ') AS message"
        tables = "search_log s JOIN instances i ON i.id = s.instance_id"
        # WHERE is built from this file's own app names.
        sql = f"SELECT {columns}, {text} FROM {tables} WHERE {where} ORDER BY s.id"  # noqa: S608
        return rvlib.rows(self.container, sql)

    def cycles(self, name: str, fresh: bool = False) -> int:
        """How often an instance's cycle ended, in whatever way."""
        log = self.log(fresh)
        return sum(
            log.count(text)
            for text in (
                f"[{name}] cycle complete",
                f"[{name}] skipping cycle",
                f"search cycle for {name!r} failed",
                f"could not reach {name!r}",
            )
        )

    def wait_cycle(self, name: str, more_than: int = 0, cap: float = 120) -> None:
        end = time.monotonic() + cap
        while self.cycles(name) <= more_than:
            if time.monotonic() > end:
                raise RuntimeError(f"{name}: no cycle ended within {cap:.0f} s")
            time.sleep(1)
        time.sleep(1)  # a cycle's closing row follows its last log line

    def run_now(self, site: Any, name: str) -> None:
        before, ident = self.cycles(name, fresh=True), self.ident(site, name)
        status, _, _ = site.go("POST", f"/api/instances/{ident}/run-now")
        if status != 202:
            raise RuntimeError(f"{name}: Run now answered {status}")
        self.wait_cycle(name, before)

    def ident(self, site: Any, name: str) -> int:
        return next(int(one["id"]) for one in instances(site) if one["name"] == name)

    def save(self, site: Any, form: dict[str, str], ident: int = 0) -> None:
        """Add an instance, or save it again through Edit when IDENT names one."""
        path = f"/settings/instances/{ident}" if ident else "/settings/instances"
        status, _, body = site.go("POST", path, form)
        if status != 200:
            raise RuntimeError(f"{form['name']}: saving answered {status} {plain(body)[:200]}")

    def test(self, site: Any, kind: str, url: str, key: str) -> str:
        """Test Connection; returns the text the dialog shows."""
        form = {"type": kind, "url": url, "api_key": key}
        return plain(site.go("POST", "/settings/instances/test-connection", form)[2])


def plain(body: str) -> str:
    return " ".join(html.unescape(re.sub(r"<[^>]+>", " ", body)).split())


def form_of(app: App, label: str, url: str = "", key: str = "") -> dict[str, str]:
    """The Add Instance form for one of this scenario's instances."""
    every = {"missing_enabled": "on", "cutoff_enabled": "on", "upgrade_enabled": "on"}
    small = {"batch_size": "2", "cutoff_batch_size": "2", "upgrade_batch_size": "2"}
    wide = {"batch_size": "20", "cutoff_batch_size": "20", "upgrade_batch_size": "20"}
    one = {"missing_enabled": "on", "batch_size": "1"}
    form = {
        "name": f"{app.name} {label}",
        "type": app.kind,
        "url": url or app.url,
        "api_key": key or key_of(f"ia-{app.name}"),
        "connection_verified": "true",
        "search_order": "chronological",
        "sleep_interval_mins": "1440",
        "hourly_cap": "0",
        "cutoff_hourly_cap": "0",
        "upgrade_hourly_cap": "20",
        "post_release_grace_hrs": "0",
        "queue_limit": "0",
    }
    if label == "include":
        form |= every | wide | {"tag_filter_include": "keep"}
    elif label == "exclude":
        form |= every | wide | {"tag_filter_exclude": "keep"}
    elif label.startswith("grouped "):  # one pass each: a parent searched by one rests for all
        mode, fields = GROUPED[app.kind]
        form |= {f"{label.split()[1]}_enabled": "on"} | wide
        form |= {f"{field}_search_mode": mode for field in fields}
    elif label == "random":
        form |= one | {"search_order": "random"}
    elif label == "queue":
        form |= one | {"queue_limit": "1"}
    elif label == "outage":
        form |= one | {"sleep_interval_mins": "1"}
    elif label in ("base", "update"):
        form |= one
    else:
        form |= every | small
    return form


# ------------------------------------------------------------ parts: start


def table() -> None:
    for app in APPS.values():
        print(app.name, app.image or "-", app.prefix, app.alias, sep="\t")


def nginx() -> None:
    """A gateway: this script's way in, and the proxies people put in front of an *arr."""
    admin, proxied = "", ""
    for app in APPS.values():
        admin += f"""
    location /x/{app.name}/ {{
        set $app {app.url};
        rewrite ^/x/{app.name}(/.*)$ $1 break;
        proxy_pass $app;
        proxy_set_header Host 127.0.0.1;
    }}"""
        proxied += f"""
    location /{app.name}/ {{
        set $app {app.url};
        proxy_pass $app;
        proxy_set_header Host $host;
        proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
        proxy_set_header X-Forwarded-Proto $scheme;
    }}
    location /tls/{app.name}/ {{
        set $app {app.url};
        rewrite ^/tls/{app.name}(/.*)$ $1 break;
        proxy_pass $app;
        proxy_set_header Host {app.alias};
    }}"""
    print(f"""resolver 127.0.0.11 valid=1s ipv6=off;
client_max_body_size 50m;
proxy_read_timeout 100s;
server {{
    listen 80 default_server;{admin}
    location /sign-in/ {{ return 302 /login; }}
    location /page/ {{ default_type text/html; return 200 '<title>Sign in</title>'; }}
    location /down/ {{ proxy_pass http://127.0.0.1:9; }}
}}
server {{
    listen 80;
    listen 443 ssl;
    server_name app.example;
    ssl_certificate /etc/nginx/ssl/cert.pem;
    ssl_certificate_key /etc/nginx/ssl/key.pem;{proxied}
}}""")


def ready() -> None:
    page = (rvlib.DOCS / COMPAT_DOC).read_text(encoding="utf-8")
    # The page writes an app's image with its registry, or Docker looks for it on Docker Hub.
    ran = {app.image.rsplit(":", 1)[0] for app in APPS.values() if app.image}
    for image in re.findall(r"`((?:[a-z0-9._-]+/)+[a-z0-9._-]+:[\w.-]+)`", page):
        name = f"{COMPAT_DOC}: {image} is the repository of an image run here"
        check(image.rsplit(":", 1)[0] in ran, name, sorted(ran))
    tested = {}
    for line in page.split("## Tested versions", 1)[1].split("\n## ", 1)[0].splitlines():
        cells = [cell.strip() for cell in line.strip("|").split("|")]
        if len(cells) == 3 and re.search(r"\d\.\d", cells[2]):
            tested[cells[0]] = (cells[1], re.findall(r"\d+(?:\.\d+)+", cells[2]))
    trouble = (rvlib.DOCS / TROUBLE_DOC).read_text(encoding="utf-8")
    ports = " ".join(trouble.split("Default internal ports:", 1)[1].split("\n6.", 1)[0].split())
    seen: dict[str, list[str]] = {}

    def look(app: App) -> None:
        end = time.monotonic() + 120
        found = None
        while found is None and time.monotonic() < end:
            time.sleep(1)
            config = docker("exec", app.container, "sh", "-c", "cat /config/config.xml || true")
            found = re.search(r"<ApiKey>([0-9A-Za-z]{20,})</ApiKey>", config)
        if found is None:
            raise RuntimeError("no API key in /config/config.xml after 2 minutes")
        save_key(f"ia-{app.name}", found.group(1))
        (rvlib.TMP / f"ia-{app.name}.base").write_text("", encoding="utf-8")
        wait_up(app)
        about = ask(app, "system/status")
        seen.setdefault(app.row, []).append(about["version"])
        check(True, f"{app.name}: is up", f"{about['appName']} {about['version']}, {app.image}")
        listed = tested.get(app.row, ("", []))
        check(listed[0] == app.api, f"{app.name}: the page's API version answers", listed[0])
        if not any(about["version"].startswith(one) for one in listed[1]):
            info(f"{app.name}: {COMPAT_DOC} does not name version {about['version']}")
        inside = docker("image", "inspect", "-f", "{{json .Config.ExposedPorts}}", app.image)
        check(f"{app.port}/tcp" in inside, f"{app.name}: listens on the port used here", inside)
        if app.name in ("radarr", "lidarr", "readarr", "bookshelf", "whisparr2", "whisparr3"):
            named = f"{app.row} {app.port}"
            if app.kind.startswith("whisparr"):
                named = f"Whisparr v2 and v3 both {app.port}"
            check(named in ports, f"{app.name}: the troubleshooting page names that port", ports)

    apps = running()
    side_by_side(look, apps)
    for app in APPS.values():
        if app not in apps:
            not_run(app.name, "its image is not local or not set")
    absent = {app.row for app in APPS.values() if app not in apps and app.default_image}
    for row, (_, versions) in tested.items():
        for version in versions:
            if row == "Sonarr":
                continue
            label = f"{COMPAT_DOC}: {row} {version} is one of the versions run"
            if any(one.startswith(version) for one in seen.get(row, [])):
                check(True, label)
            elif row in absent:
                not_run(label, "an app of that row is not up")
            else:
                check(False, label, seen.get(row))


# ------------------------------------------------------------ part: seed


class NoMetadata(RuntimeError):  # noqa: N818
    """The app's metadata server did not answer, which says nothing about Houndarr."""


def idle(app: App, cap: float = 150) -> None:
    """Wait until the app works on nothing."""
    end = time.monotonic() + cap
    while time.monotonic() < end:
        busy = [one for one in ask(app, "command") if one["status"] in ("queued", "started")]
        if not busy:
            return
        time.sleep(2)
    raise NoMetadata(f"still busy after {cap:.0f} s")


def look_up(app: App, path: str) -> Any:
    status, data = call(app, path)
    if status != 200 or not data:
        raise NoMetadata(f"its metadata server gave no answer ({status})")
    return data


def add_films(app: App) -> list[dict[str, Any]]:
    with ThreadPoolExecutor(6) as pool:
        films = list(pool.map(lambda i: look_up(app, f"movie/lookup/tmdb?tmdbId={i}"), FILMS))
    more = {
        "qualityProfileId": 4,
        "rootFolderPath": "/config/media",
        "monitored": True,
        "minimumAvailability": "released",
        "addOptions": {"searchForMovie": False},
    }
    ask(app, "movie/import", "POST", [{**film, **more} for film in films])
    idle(app)
    ids = sorted(one["id"] for one in ask(app, "movie"))
    return [
        {"parent": n, "kind": "", "tagged": n == 1, "ids": ids[n * 6 : n * 6 + 6]} for n in range(3)
    ]


def add_artists(app: App) -> list[dict[str, Any]]:
    more = {
        "qualityProfileId": 2,
        "metadataProfileId": 1,
        "rootFolderPath": "/config/media",
        "monitored": True,
        "monitorNewItems": "all",
        "addOptions": {"monitor": "all", "searchForMissingAlbums": False},
    }
    for ident in ARTISTS:
        artist = look_up(app, f"artist/lookup?term=lidarr:{ident}")[0]
        ask(app, "artist", "POST", {**artist, **more})
    time.sleep(3)
    idle(app)
    names = {one["id"]: one["foreignArtistId"] for one in ask(app, "artist")}
    albums = ask(app, "album")
    groups = []
    for parent, ident in names.items():
        ids = [
            one["id"]
            for one in albums
            if one["artistId"] == parent
            and (one.get("statistics") or {}).get("totalTrackCount", 0) > 0
        ]
        groups.append(
            {"parent": parent, "kind": "", "tagged": ident == ARTISTS[1], "ids": sorted(ids)}
        )
    return groups


def add_authors(app: App) -> list[dict[str, Any]]:
    """Chaptarr keeps ebooks and audiobooks apart: a folder, a profile and a tag list for each."""
    sides = {"ebook": (2, 1, 2), "audiobook": (1, 2, 1)}
    have = [one["path"] for one in ask(app, "rootfolder")]
    for side, (folder, quality, metadata) in sides.items():
        place = f"/config/media/{side}s"
        if place in have:
            continue
        ask(
            app,
            "rootfolder",
            "POST",
            {
                "name": side,
                "path": place,
                "folderType": folder,
                "isCalibreLibrary": False,
                "defaultTags": [],
                f"{side}QualityProfileId": quality,
                f"{side}MetadataProfileId": metadata,
                f"{side}Monitored": True,
                f"{side}MonitorExistingMode": "all",
                f"{side}MonitorNewItems": "all",
            },
        )
    tag = ask(app, "tag")[0]["id"]
    for name in AUTHORS:
        found = look_up(app, "author/lookup?term=" + name.replace(" ", "%20"))
        author = next((one for one in found if name.split()[-1] in one["authorName"]), None)
        if author is None:
            raise NoMetadata(f"its metadata server does not know {name}")
        tags = [tag] if name == AUTHORS[1] else []
        more = {
            "monitored": True,
            "qualityProfileId": 1,
            "metadataProfileId": 2,
            "ebookQualityProfileId": 1,
            "ebookMetadataProfileId": 2,
            "audiobookQualityProfileId": 2,
            "audiobookMetadataProfileId": 1,
            "rootFolderPath": "/config/media/ebooks",
            "ebookRootFolderPath": "/config/media/ebooks",
            "audiobookRootFolderPath": "/config/media/audiobooks",
            "ebookMonitored": True,
            "audiobookMonitored": True,
            "ebookMonitorExistingMode": "all",
            "audiobookMonitorExistingMode": "all",
            "tags": tags,
            "ebookTags": tags,
            "audiobookTags": tags,
            "monitorNewItems": "all",
            "addOptions": {"monitor": "all", "monitored": True, "searchForMissingBooks": False},
        }
        ask(app, "author", "POST", {**author, **more})
    time.sleep(3)
    idle(app)
    tagged = {one["id"]: bool(one["tags"]) for one in ask(app, "author")}
    groups: dict[tuple[int, str], list[int]] = {}
    for one in ask(app, "book"):
        groups.setdefault((one["authorId"], one["mediaType"]), []).append(one["id"])
    return [
        {"parent": parent, "kind": kind, "tagged": tagged[parent], "ids": sorted(ids)}
        for (parent, kind), ids in groups.items()
    ]


def seed_one(app: App) -> None:
    if plan_of(app) is not None:
        check(True, f"{app.name}: has its library already")
        return
    for ident in PROFILES.get(app.name) or PROFILES[app.kind]:  # a cutoff counts only with upgrades
        profile = ask(app, f"qualityprofile/{ident}")
        ask(app, f"qualityprofile/{ident}", "PUT", {**profile, "upgradeAllowed": True})
    feed = ask(app, "config/indexer")  # the feed check would throw the queued release out
    ask(app, f"config/indexer/{feed['id']}", "PUT", {**feed, "rssSyncInterval": 0})
    if not ask(app, "tag"):
        ask(app, "tag", "POST", {"label": "keep"})
    places = ["/config/media"]
    if app.name == "chaptarr":
        places = ["/config/media", "/config/media/ebooks", "/config/media/audiobooks"]
    owner, media = '"$(stat -c %u:%g /config/config.xml)"', " ".join(places)
    make = f"mkdir -p {media} && chown {owner} {media}"
    docker("exec", app.container, "sh", "-c", make)
    if app.name != "chaptarr" and not ask(app, "rootfolder"):
        folder: dict[str, Any] = {"path": "/config/media"}
        if app.api == "v1":
            folder |= {
                "name": "media",
                "defaultMetadataProfileId": 1,
                "defaultQualityProfileId": 2 if app.kind == "lidarr" else 1,
                "defaultMonitorOption": "all",
                "defaultNewItemMonitorOption": "all",
                "defaultTags": [],
                "isCalibreLibrary": False,
            }
        ask(app, "rootfolder", "POST", folder)
    adding = {"radarr": add_films, "lidarr": add_artists, "chaptarr": add_authors}.get(app.name)
    try:
        groups = adding(app) if adding else []
    except NoMetadata as why:
        not_run(f"{app.name} library", str(why))
        return
    tag = ask(app, "tag")[0]["id"]
    idle(app)
    docker("stop", "-t", "30", app.container)
    script = (rvlib.BIN / "real-apps-seed.py").read_text(encoding="utf-8")
    volume = f"{app.container}:/config"
    plan = json.dumps(groups) if groups else ""
    tool = ("--entrypoint", "python", rvlib.IMAGE, "-", app.name, str(tag))
    done = docker("run", "--rm", "-i", "-v", volume, "-e", f"RV_PLAN={plan}", *tool, stdin=script)
    docker("start", app.container)
    wait_up(app)
    note = json.loads(done)
    lists = {kind: wanted(app, kind) for kind in ("missing", "cutoff")}
    end = time.monotonic() + 30
    while call(app, "queue/details")[0] >= 500 and time.monotonic() < end:
        time.sleep(1)  # some answer 500 for a moment after a start
    queue = [one.get(app.leaf) for one in ask(app, "queue/details")]
    ok = note["integrity"] == "ok" and all(lists.values()) and queue == [note["queued"]]
    sizes = {kind: len(ids) for kind, ids in lists.items()}
    if check(ok, f"{app.name}: has a library", {**sizes, "queued": len(queue)}):
        (rvlib.TMP / f"ia-{app.name}.json").write_text(json.dumps(note), encoding="utf-8")


def seed() -> None:
    side_by_side(seed_one, running())


# ------------------------------------------------------------ parts: connect


def pass_with(home: Houndarr, app: App, phase: str) -> None:
    """Run e2e-pass.py in this process, so the app's key is in no command line."""
    sys.argv = ["e2e-pass.py", home.base, "--connect", f"127.0.0.1:{home.published}"]
    sys.argv += ["--mock", app.url, "--type", app.kind, "--phase", phase]
    sys.argv += ["--key", key_of(f"ia-{app.name}")]
    check(rvlib.e2e.main() == 0, f"e2e-pass.py, phase {phase}, with {app.name}")


def with_library() -> App:
    return next(app for app in running() if plan_of(app) is not None)


def switch(home: Houndarr, name: str) -> None:
    site = home.visit()
    path = f"/settings/instances/{home.ident(site, name)}/toggle-enabled"
    status, _, _ = site.go("POST", path)
    check(status == 200, f"{name}: switched", str(status))


def first() -> None:
    home, app = Houndarr(), with_library()
    pass_with(home, app, "first")
    switch(home, f"E2E {app.kind}")  # it would search every minute during the next parts


def again() -> None:
    home, app = Houndarr(), with_library()
    switch(home, f"E2E {app.kind}")
    pass_with(home, app, "again")


def connect_one(app: App) -> None:
    home = Houndarr()
    site, key = home.visit(), key_of(f"ia-{app.name}")
    about = ask(app, "system/status")
    joined = f"Connected to {about['appName']} v{about['version']}. You can now add this instance."

    def expect(name: str, kind: str, url: str, use: str, want: str) -> None:
        text = home.test(site, kind, url, use)
        check(re.search(want, text) is not None, f"{app.name}: {name}", text)

    expect("right key", app.kind, app.url, key, f"^{re.escape(joined)}$")
    expect("a slash at the end of the URL", app.kind, f"{app.url}/", key, f"^{re.escape(joined)}$")
    expect("wrong key", app.kind, app.url, "0" * 32, r"^Connection failed: HTTP 401\.")
    away = app.url.replace(app.alias, f"no-{app.alias}")
    expect("a name nobody has", app.kind, away, key, r"^Connection failed\. Check URL/API key")
    expect("localhost", app.kind, f"http://localhost:{app.port}", key, "not allowed")
    by_proxy = {
        "a proxy that wants a sign-in": ("sign-in", r"^Connection failed: HTTP 302\."),
        "a proxy that answers with a page": ("page", r"^Connection failed\."),
        "a proxy whose app is down": ("down", r"^Connection failed: HTTP 502\. .*in front of it"),
    }
    for name, (path, want) in by_proxy.items():
        expect(name, app.kind, f"http://gateway/{path}", key, want)

    accepted, texts = [], {}
    for kind, api in API_OF.items():
        if kind == app.kind:
            continue
        texts[kind] = home.test(site, kind, app.url, key)
        if texts[kind].startswith("Connected"):
            accepted.append(kind)
        elif api != app.api and app.kind in ("radarr", "lidarr"):
            ok = texts[kind].startswith("Connection failed: HTTP 404.")
            check(ok, f"{app.name}: picked as {kind} gives the 404 the page names", texts[kind])
    if about["appName"] == "Chaptarr":
        ok = accepted == [k for k, api in API_OF.items() if api == app.api and k != app.kind]
        check(ok, f"{app.name}: a name Houndarr does not know still connects", accepted)
    else:
        check(not accepted, f"{app.name}: every other type is refused", accepted or texts)

    found = re.search(r"`(curl <url>/api/v3/system/status\?apikey=<key>)` from inside", _trouble())
    line = found.group(1) if found else "echo the page has no curl line"
    if app.api == "v1" and "Use `/api/v1/` for Lidarr and Readarr instead of" in _trouble():
        line = line.replace("/api/v3/", "/api/v1/")
    line = line.replace("<url>", app.url).replace("<key>", '"$key"')
    said = docker(
        "exec", "-i", home.container, "sh", "-s", stdin=f"key={key}\n{line} 2> /dev/null\n"
    )
    ok = f'"{about["version"]}"' in said
    check(ok, f"{app.name}: the page's curl line works inside the container", line)


def _trouble() -> str:
    text = (rvlib.DOCS / TROUBLE_DOC).read_text(encoding="utf-8")
    return " ".join(text.split())


def connect() -> None:
    apps = running()
    side_by_side(connect_one, apps)
    home, app = Houndarr(), apps[0]
    site, key = home.visit(), key_of(f"ia-{app.name}")
    text = home.test(site, app.kind, f"http://{app.name}_hd:{app.port}", key)
    check(text.startswith("Connected"), "a container name with an underscore", text)
    own = f"http://{os.environ['RV_LAN_IP']}:{port(53)}/x/{app.name}"
    text = home.test(site, app.kind, own, key)
    check(text.startswith("Connected"), "an app on the host, by the host's own address", text)


HOST_NAME = "host.docker.internal"


def extra() -> None:
    """The value of the page's extra_hosts block; nothing when the page has none."""
    page = (rvlib.DOCS / TROUBLE_DOC).read_text(encoding="utf-8")
    found = re.search(rf'extra_hosts:\n\s+- "({HOST_NAME}:[\w-]+)"', page)
    if found and f"--add-host {found.group(1)}" in page:
        print(found.group(1))


def by_host_name(name: str) -> str:
    """What Test Connection says of an app on the host in one more Houndarr."""
    app, one = running()[0], Houndarr(name, 55)
    one.set_up()
    url = f"http://{HOST_NAME}:{port(53)}/x/{app.name}"
    return one.test(one.visit(), app.kind, url, key_of(f"ia-{app.name}"))


# Docker Desktop and Colima add the name in their own DNS; a plain engine on Linux does not. The two
# containers of these parts have that DNS taken away.
def host() -> None:
    said = by_host_name("host")
    label = f"an app on the host by {HOST_NAME}, with the page's extra_hosts"
    check(said.startswith("Connected"), label, said)


def bare() -> None:
    said = by_host_name("bare")
    check(said.startswith("Connection failed"), "control, without that line it is unknown", said)


def tls() -> None:
    app = running()[0]
    key, url = key_of(f"ia-{app.name}"), f"https://app.example/tls/{app.name}"
    home, trusting = Houndarr(), Houndarr("tls", 55)
    text = home.test(home.visit(), app.kind, url, key)
    ok = text.startswith("Connection failed.")
    check(ok, "https with a home-made certificate is refused", text)
    text = home.test(home.visit(), app.kind, f"http://app.example:443/tls/{app.name}", key)
    ok = text.startswith("Connection failed: HTTP 400.") and "http or https" in text
    check(ok, "http:// to an https port gives the 400 the page names", text)
    trusting.set_up()
    text = trusting.test(trusting.visit(), app.kind, url, key)
    name = "control, the same address connects once SSL_CERT_FILE names the certificate"
    check(text.startswith("Connected"), name, text)


# ------------------------------------------------------------ part: search


def documented() -> dict[str, dict[str, Any]]:
    """The command table of the docs page, by instance type."""
    page = (rvlib.DOCS / COMMANDS_DOC).read_text(encoding="utf-8")
    body = page.split("## Per-app command contract", 1)[1].split("\n## ", 1)[0]
    found = {}
    for line in body.splitlines():
        cells = [cell.strip() for cell in line.strip().strip("|").split("|")]
        words = [re.findall(r"`(\w+)`", cell) for cell in cells]
        if len(cells) == 4 and words[1]:
            found[cells[0].lower().replace(" ", "_")] = {
                "default": (words[1][0], words[1][1:]),
                "advanced": (words[2][0], words[2][1:]) if words[2] else None,
                "upgrade": set(words[3]),
                "cutoff_grouped": "missing pass only" not in cells[2],
            }
    return found


class CommandList(threading.Thread):
    """Keeps every command an app lists, which it forgets a few minutes after they end."""

    def __init__(self, app: App) -> None:
        super().__init__(daemon=True)
        self.app, self.seen = app, {}  # type: App, dict[int, dict[str, Any]]
        self.done = threading.Event()

    def look(self) -> None:
        status, data = call(self.app, "command")
        if status == 200:
            self.seen |= {one["id"]: one for one in data}

    def run(self) -> None:
        while not self.done.wait(3):
            self.look()

    def finish(self) -> list[dict[str, Any]]:
        """Wait until no command is left running, then return them all."""
        end = time.monotonic() + 45
        while time.monotonic() < end:
            self.look()
            if all(one["status"] not in ("queued", "started") for one in self.seen.values()):
                break
            time.sleep(2)
        self.done.set()
        return list(self.seen.values())


def command_for(
    row: dict[str, Any], table: dict[str, Any], items: dict[int, dict[str, Any]]
) -> tuple[str, dict[str, Any]]:
    """The command the docs say one log row stands for."""
    item = int(row["item_id"])
    if item > 0:
        name, fields = table["default"]
        return name, {fields[0]: [item]}
    if table["advanced"] is None:
        return "none", {}
    name, fields = table["advanced"]
    if len(fields) == 1:
        return name, {fields[0]: -item // 1000}
    seasons = {-(s * 1000 + n): (s, n) for s, n in (one["parent"] for one in items.values())}
    return name, dict(zip(fields, seasons.get(item, (0, 0)), strict=True))


def search_one(app: App) -> None:
    home = Houndarr()
    site, table = home.visit(), documented()[app.kind]
    plan = plan_of(app) or {}
    items = library(app)
    tag = next(one["id"] for one in ask(app, "tag") if one["label"] == "keep")
    tagged = {i for i, one in items.items() if tag in one["tags"]}
    held, future, off = plan["queued"], plan["future"], plan["unmonitored"]
    missing, cutoff = wanted(app, "missing"), wanted(app, "cutoff")
    lists = {
        "missing": missing - {held, future},
        "cutoff": cutoff,
        "upgrade": {i for i, x in items.items() if x["monitored"] and x["file"]} - cutoff,
    }
    ok = all(ids & tagged and ids - tagged for ids in lists.values()) and held in missing
    ok = ok and off not in missing and not items[off]["monitored"] and not items[off]["file"]
    sizes = {kind: [len(ids & tagged), len(ids - tagged)] for kind, ids in lists.items()}
    check(ok, f"{app.name}: control, the library holds every case (tagged, not tagged)", sizes)

    where = f"i.url LIKE '{app.url}%'"
    began = max([row["id"] for row in home.rows(where)] or [0])
    line = len(home.log(fresh=True).splitlines())
    listed = CommandList(app)
    listed.look()
    old = set(listed.seen)
    listed.start()
    labels = ["passes", "include", "exclude", "random", "queue"]
    grouped = {kind: f"grouped {kind}" for kind in lists} if app.kind in GROUPED else {}
    labels += grouped.values()
    formats = {}
    if app.name == "chaptarr":
        page = (rvlib.DOCS / COMPAT_DOC).read_text(encoding="utf-8")
        formats = {kind: f"{app.url}/readarr/hc/{kind}" for kind in ("ebook", "audiobook")}
        ok = all(f"`{url}`" in page for url in formats.values())
        check(ok, f"{app.name}: the page names the address of each format", list(formats.values()))
    for label in [*labels, *formats]:
        home.save(site, form_of(app, label, formats.get(label, "")))
    for label in [*labels, *formats]:
        home.wait_cycle(f"{app.name} {label}")
    commands = [one for one in listed.finish() if one["id"] not in old]
    rows = [row for row in home.rows(where) if row["id"] > began]

    def searched(label: str) -> dict[str, set[int]]:
        mine = [r for r in rows if r["name"] == f"{app.name} {label}" and r["action"] == "searched"]
        return {k: {r["item_id"] for r in mine if r["search_kind"] == k} for k in lists}

    got = searched("passes")
    ok = all(got[kind] and got[kind] <= ids for kind, ids in lists.items())
    seen = {kind: sorted(ids) for kind, ids in got.items()}
    check(ok, f"{app.name}: missing, cutoff and upgrade each search their own list", seen)
    for label, inside in (("include", True), ("exclude", False)):
        got = searched(label)
        want = {k: {i for i in ids if (i in tagged) == inside} for k, ids in lists.items()}
        ok = got == want
        seen = {kind: [len(got[kind]), len(want[kind])] for kind in lists}
        check(ok, f"{app.name}: a tag filter to {label} picks exactly those items", seen)
    if formats:
        kinds = {items[i]["kind"] for ids in searched("exclude").values() for i in ids}
        check(len(kinds) == 2, f"{app.name}: one instance searches both formats", sorted(kinds))
        for kind in formats:
            got = searched(kind)
            ok = all(got.values()) and {items[i]["kind"] for s in got.values() for i in s} == {kind}
            seen = {k: sorted(ids) for k, ids in got.items()}
            check(ok, f"{app.name}: the {kind} address searches only that format", seen)
    if grouped:
        got = {kind: searched(label)[kind] for kind, label in grouped.items()}
        by_parent = {kind: all(i < 0 for i in ids) for kind, ids in got.items()}
        want = {"missing": True, "cutoff": table["cutoff_grouped"], "upgrade": True}
        ok = all(got.values()) and by_parent == want
        label = f"{app.name}: the grouped mode searches by parent in the passes the page names"
        check(ok, label, by_parent)
    ids = searched("random")["missing"]
    ok = len(ids) == 1 and ids <= lists["missing"]
    check(ok, f"{app.name}: Random order picks a wanted item", sorted(ids))

    # Neither item has the tag, so only the exclude filter lets them get that far.
    mine_too = [r for r in rows if r["name"] == f"{app.name} exclude" and r["action"] == "skipped"]
    skips = {r["item_id"]: r["reason"] for r in mine_too}
    want_skips = {held: "already in download queue"}
    if future in missing:
        want_skips[future] = "not yet released"
    seen = {i: skips.get(i) for i in want_skips}
    check(seen == want_skips, f"{app.name}: a queued or unreleased item is skipped", seen)
    every = {r["item_id"] for r in rows if r["action"] == "searched"}
    ok = not every & {held, future, off}
    check(ok, f"{app.name}: queued, unreleased and unmonitored items are never searched")
    full = [r for r in rows if r["name"] == f"{app.name} queue"]
    ok = [r["reason"] for r in full] == ["queue backpressure (1/1)"]
    check(ok, f"{app.name}: Queue Limit 1 holds the cycle back", [r["reason"] for r in full])

    # What the app got, from its own list, against the docs' table.
    unmatched, names = [], set()
    explained: set[int] = set()
    for row in rows:
        if row["action"] != "searched":
            continue
        name, fields = command_for(row, table, items)
        hits = [
            one
            for one in commands
            if one["name"] == name
            and one["status"] == "completed"
            and all(one["body"].get(k) == v for k, v in fields.items())
        ]
        names.add(f"{name} ({' + '.join(fields)})")
        explained |= {one["id"] for one in hits}
        if not hits or (row["search_kind"] == "upgrade" and name not in table["upgrade"]):
            unmatched.append([row["name"], row["item_id"], name])
    ok = bool(names) and not unmatched
    label = f"{app.name}: it completed the command the page names for each search"
    check(ok, label, unmatched or sorted(names))
    known = {table["default"][0], *table["upgrade"]}
    extra = [one["name"] for one in commands if one["name"] in known and one["id"] not in explained]
    check(not extra, f"{app.name}: it got no search Houndarr did not log", extra)

    mine = next(one for one in instances(site) if one["name"] == f"{app.name} passes")
    shown = [mine["monitored_total"], mine["unreleased_count"]]
    real = [len(missing) + len(cutoff), int(future in missing)]
    check(shown == real, f"{app.name}: the dashboard's totals equal the app's", [shown, real])
    errors = [r["message"] for r in rows if r["action"] == "error"]
    check(not errors, f"{app.name}: no error row", errors[:3])
    sent = [
        t for t in home.log().splitlines()[line:] if f"{app.url}/" in t and "HTTP Request:" in t
    ]
    codes = [int(m.group(1)) for t in sent if (m := re.search(r'"HTTP/[\d.]+ (\d+)', t))]
    ok = bool(codes) and all(200 <= code < 300 for code in codes)
    check(ok, f"{app.name}: every request was answered 2xx", f"{len(codes)} requests")
    lists_read = [t for t in sent if "/wanted/" in t]
    ok = all("monitored=true" in t for t in lists_read) and (
        bool(lists_read) or app.kind == "whisparr_v3"
    )
    label = f"{app.name}: every wanted list was asked for monitored items only"
    check(ok, label, f"{len(lists_read)} reads")
    unsorted = [t for t in home.log().splitlines() if "came back sorted by" in t and app.url in t]
    check(not unsorted, f"{app.name}: the wanted lists came back in the order asked for")


def search() -> None:
    side_by_side(search_one, running(), library=True)


def control() -> None:
    """Search again with one planted fault per app; the check that owns the fault has to fail.

    lidarr: the docs' table names another command. radarr: the include filter is not sent.
    readarr: the cutoff pass is not grouped. whisparr2: a search Houndarr never made."""
    planted = {
        "lidarr": "it completed the command the page names for each search",
        "radarr": "a tag filter to include picks exactly those items",
        "readarr": "the grouped mode searches by parent in the passes the page names",
        "whisparr2": "it got no search Houndarr did not log",
    }
    real_check, real_form, real_table, real_home = check, form_of, documented, Houndarr
    failed: set[str] = set()

    def quiet(ok: bool, name: str, seen: object = "") -> bool:
        if not ok:
            failed.add(name)
        return ok

    def table_with_fault() -> dict[str, dict[str, Any]]:
        found = real_table()
        found["lidarr"]["default"] = ("AlbumsSearch", ["albumIds"])
        return found

    def form_with_fault(app: App, label: str, url: str = "", key: str = "") -> dict[str, str]:
        form = real_form(app, label, url, key)
        if app.name == "radarr" and label == "include":
            form.pop("tag_filter_include")
        if app.name == "readarr" and label == "grouped cutoff":
            form.pop("cutoff_readarr_search_mode")
        return form

    def stranger() -> None:
        time.sleep(12)
        app = APPS["whisparr2"]
        queued = (plan_of(app) or {})["queued"]  # the one Houndarr leaves alone
        ask(app, "command", "POST", {"name": "EpisodeSearch", "episodeIds": [queued]})

    home = Houndarr("control", 55)
    home.set_up()
    home.visit()  # alone: on a new database, two first sign-ins at once undo each other
    apps = [app for app in running() if app.name in planted and plan_of(app) is not None]
    mine = globals()
    mine |= {"check": quiet, "documented": table_with_fault, "form_of": form_with_fault}
    mine["Houndarr"] = lambda name="control", offset=55: real_home(name, offset)
    if any(app.name == "whisparr2" for app in apps):
        threading.Thread(target=stranger, daemon=True).start()
    side_by_side(search_one, apps)
    mine |= {"check": real_check, "documented": real_table, "form_of": real_form}
    mine["Houndarr"] = real_home
    for app in apps:
        seen = sorted(name for name in failed if name.startswith(f"{app.name}: "))
        want = f"{app.name}: {planted[app.name]}"
        check(want in seen, f"{app.name}: its planted fault turns the check red", seen)


# ------------------------------------------------------------ part: base


def base_one(app: App) -> None:
    home = Houndarr()
    site, key, name = home.visit(), key_of(f"ia-{app.name}"), f"{app.name} random"
    prefix, under = f"/{app.name}", f"{app.url}/{app.name}"
    has_hosts = "allowedHosts" in ask(app, "config/host")

    def newest() -> str:
        return str(home.rows(f"i.name = '{name}'")[-1]["message"])

    def failing(code: int, why: str) -> None:
        home.run_now(site, name)
        text = newest()
        ok = re.match(rf"missing list fetch failed: HTTP {code} from /", text) is not None
        check(ok, f"{app.name}: {why}, the Logs page says HTTP {code}", text)

    configure(app, prefix, "app.example")
    if has_hosts:
        text = home.test(site, app.kind, under, key)
        ok = text.startswith("Connection failed: HTTP 400.") and app.alias in text
        ok = ok and "Allowed Hosts" in text
        check(ok, f"{app.name}: Allowed Hosts refuses and the message says so", text)
        failing(400, "with Allowed Hosts filled in")
        text = home.test(site, app.kind, f"http://app.example{prefix}", key)
        ok = text.startswith("Connected")
        check(ok, f"{app.name}: a proxy that passes on an allowed name connects", text)
        configure(app, prefix, f"app.example,{app.alias}")
    else:
        info(f"{app.name}: has no Allowed Hosts setting")
    text = home.test(site, app.kind, app.url, key)
    ok = text.startswith("Connection failed: HTTP 307.")
    check(ok, f"{app.name}: a URL without the app's own URL base gets the 307 the page names", text)
    failing(307, "without the URL base")
    text = home.test(site, app.kind, under, key)
    check(text.startswith("Connected"), f"{app.name}: a URL with the app's own URL base", text)
    home.save(site, form_of(app, "base", under))
    home.wait_cycle(f"{app.name} base")
    actions = {row["action"] for row in home.rows(f"i.name = '{app.name} base'")}
    ok = "searched" in actions and "error" not in actions
    check(ok, f"{app.name}: searches under its URL base", sorted(actions))

    configure(app)
    text = home.test(site, app.kind, app.url, key)
    check(text.startswith("Connected"), f"{app.name}: control, both settings empty again", text)
    home.run_now(site, name)
    ok = newest() == f"'{name}' is healthy again"
    check(ok, f"{app.name}: the instance is healthy again", newest())


def base() -> None:
    side_by_side(base_one, running(), library=True)


# ------------------------------------------------------------ parts: outage, rotate


def outage_one(app: App) -> None:
    home = Houndarr()
    site, name = home.visit(), f"{app.name} outage"
    lost, retry = f"Could not reach {app.url}", f"could not reach {name!r}"

    def until(done: Callable[[], bool], what: str, cap: float) -> None:
        end = time.monotonic() + cap
        while not done():
            if time.monotonic() > end:
                raise RuntimeError(f"{what} did not happen within {cap:.0f} s")
            time.sleep(2)

    def mine() -> list[dict[str, Any]]:
        return home.rows(f"i.name = '{name}'")

    home.save(site, form_of(app, "outage"))
    docker("stop", "-t", "30", app.container)
    until(lambda: any(row["message"] == lost for row in mine()), "the outage row", 90)
    until(lambda: home.log().count(retry) >= 2, "a second try", 90)
    found = [row for row in mine() if row["message"] == lost]
    label = f"{app.name}: stopped, one row for the whole outage"
    check(len(found) == 1, label, f"{len(found)} row(s), {home.log().count(retry)} tries")
    state = next(one for one in instances(site) if one["name"] == name)
    check(bool(state["active_error"]), f"{app.name}: the dashboard marks the instance")
    docker("start", app.container)
    wait_up(app)
    back = f"'{name}' ({app.url}) is reachable again"
    until(lambda: any(row["message"] == back for row in mine()), "the closing row", 60)
    after = [row for row in mine() if row["id"] > found[0]["id"]]
    ok = any(row["action"] == "searched" for row in after)
    ok = ok and not any(row["action"] == "error" for row in after)
    check(
        ok, f"{app.name}: started, it is reachable again and searched", [r["action"] for r in after]
    )
    state = next(one for one in instances(site) if one["name"] == name)
    check(not state["active_error"], f"{app.name}: the dashboard clears the instance")
    switch(home, name)


def outage() -> None:
    side_by_side(outage_one, running(), library=True)


def rekey(app: App, key: str) -> None:
    """Put a key into the stopped app's config.xml, as regenerating it in the app would."""
    code = (
        "import re, sys; p = '/config/config.xml'; old = open(p).read(); "
        "new = re.sub('<ApiKey>.*?</ApiKey>', f'<ApiKey>{sys.stdin.read()}</ApiKey>', old); "
        "assert new != old; open(p, 'w').write(new)"
    )
    docker("stop", "-t", "30", app.container)
    volume = ("-v", f"{app.container}:/config", "--entrypoint", "python", rvlib.IMAGE)
    docker("run", "--rm", "-i", *volume, "-c", code, stdin=key)
    save_key(f"ia-{app.name}", key)
    docker("start", app.container)
    wait_up(app)


def rotate_one(app: App) -> None:
    home = Houndarr()
    site, name, old = home.visit(), f"{app.name} random", key_of(f"ia-{app.name}")
    began = max(row["id"] for row in home.rows(f"i.name = '{name}'"))

    def newer() -> list[str]:
        mine = home.rows(f"i.name = '{name}'")
        return [str(row["message"]) for row in mine if row["id"] > began]

    rekey(app, secrets.token_hex(16))
    home.run_now(site, name)
    text = (newer() or [""])[-1]
    ok = re.match(r"missing list fetch failed: HTTP 401 from /", text) is not None
    check(ok, f"{app.name}: a replaced key gives the 401 row the page names", text)
    home.save(site, form_of(app, "random"), home.ident(site, name))
    home.run_now(site, name)
    ok = f"'{name}' is healthy again" in newer()
    check(ok, f"{app.name}: the new key, entered through Edit, works", newer()[-1])
    save_key(f"ia-{app.name}-replaced", key_of(f"ia-{app.name}"))
    rekey(app, old)


def rotate() -> None:
    side_by_side(rotate_one, running(), library=True)


# ------------------------------------------------------------ parts: update, close


def before() -> None:
    home = Houndarr("old", 55)
    home.set_up()
    home.visit()  # alone: on a new database, two first sign-ins at once undo each other

    def add(app: App) -> None:
        home.save(home.visit(), form_of(app, "update"))
        home.wait_cycle(f"{app.name} update")
        found = home.rows(f"i.name = '{app.name} update' AND s.action = 'searched'")
        check(len(found) == 1, f"{app.name}: the previous release searches it", f"{len(found)}")

    side_by_side(add, running(), library=True)


def after() -> None:
    home = Houndarr("new", 55)

    def look(app: App) -> None:
        site, name = home.visit(), f"{app.name} update"
        old = home.rows(f"i.name = '{name}'")
        check(bool(old), f"{app.name}: its earlier rows are there", f"{len(old)}")
        home.run_now(site, name)
        new = [row for row in home.rows(f"i.name = '{name}'") if row["id"] > old[-1]["id"]]
        ok = any(row["action"] == "searched" for row in new)
        ok = ok and not any(row["action"] == "error" for row in new)
        seen = [f"{row['action']} {row['message']}".strip() for row in new]
        check(ok, f"{app.name}: searches after the update with its stored key", seen)

    side_by_side(look, running(), library=True)


def close() -> None:
    home = Houndarr()
    site = home.visit()
    surfaces = {
        "log": home.log(),
        "rows": json.dumps(home.rows("1 = 1")),
        "/api/status": site.go("GET", "/api/status")[2],
        "/api/logs": site.go("GET", "/api/logs?limit=5000")[2],
        "Settings page": site.go("GET", "/settings")[2],
    }
    ok = all(len(text) > 100 for text in surfaces.values())
    check(ok, "control, every surface has text", {k: len(v) for k, v in surfaces.items()})
    for app in running():
        keys = [key_of(f"ia-{app.name}")]
        if (rvlib.TMP / f"ia-{app.name}-replaced.key").is_file():
            keys.append(key_of(f"ia-{app.name}-replaced"))
        where = [name for name, text in surfaces.items() if any(key in text for key in keys)]
        config = docker("run", "--rm", "-v", f"{app.container}:/config:ro", "--entrypoint", "cat",
                        rvlib.IMAGE, "/config/config.xml")  # fmt: skip
        ok = not where and keys[0] in config
        check(ok, f"{app.name}: its key shows nowhere (control: the app's config holds it)", where)
    errors = re.findall(r"^Traceback.*$", surfaces["log"], re.M)
    check(not errors, "no traceback in Houndarr's log", f"{len(errors)}")


def main() -> int:
    what = sys.argv[1] if len(sys.argv) == 2 else ""
    parts: dict[str, Callable[[], None]] = {
        "ready": ready,
        "seed": seed,
        "first": first,
        "connect": connect,
        "tls": tls,
        "host": host,
        "bare": bare,
        "search": search,
        "control": control,
        "base": base,
        "outage": outage,
        "rotate": rotate,
        "before": before,
        "after": after,
        "again": again,
        "close": close,
    }
    if what in ("table", "nginx", "extra"):
        globals()[what]()
        return 0
    if what not in parts:
        print(__doc__, file=sys.stderr)
        return 2
    parts[what]()
    return rvlib.verdict(f"real-apps-{what}")


if __name__ == "__main__":
    sys.exit(main())
