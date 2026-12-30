"""Full tier, integrations: can every image the docs name be pulled under that name?

    python docs-images.py DOCS [FILE...]      (such as README.md and docker-compose.yml)

Reads the names the way Docker does (no host: Docker Hub, no slash: its library, no tag: latest)
and asks each registry for the manifest with an anonymous token. Nothing is pulled. Two controls:
an image that exists on Docker Hub, and one that does not.
One PASS, FAIL or NOT RUN line per name, then "docs-images: PASS|FAIL|NOT RUN". Exit: 0 PASS,
1 FAIL, 2 usage, 3 NOT RUN when nothing failed and a registry gave no answer.
"""

import json
import re
import sys
import urllib.error
import urllib.request
from pathlib import Path

NAMES = (
    r"image:\s*[\"']?([\w./-]+(?::[\w.-]+)?)",
    r"--image=([^\s`\\]+)",
    r"`((?:[a-z0-9.-]+/)+[a-z0-9._-]+:[\w.-]+)`",
    r"\b((?:ghcr|quay|lscr)\.io/[\w./-]+(?::[\w.-]+)?)",
)
KINDS = (
    "oci.image.index.v1",
    "docker.distribution.manifest.list.v2",
    "oci.image.manifest.v1",
    "docker.distribution.manifest.v2",
)
ACCEPT = ", ".join(f"application/vnd.{kind}+json" for kind in KINDS)


def ask(url: str, method: str = "HEAD", token: str = "") -> tuple[int, str, bytes]:
    """Status, the header that says where to get a token, and the body; 0 without an answer."""
    headers = {"User-Agent": "docs-check", "Accept": ACCEPT}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    try:
        with urllib.request.urlopen(  # noqa: S310
            urllib.request.Request(url, headers=headers, method=method),  # noqa: S310
            timeout=40,
        ) as answer:
            return answer.status, "", answer.read()
    except urllib.error.HTTPError as exc:
        return exc.code, exc.headers.get("www-authenticate") or "", b""
    except OSError:
        return 0, "", b""


def manifest(name: str) -> int:
    ref, _, tag = name.rpartition(":") if ":" in name.rpartition("/")[2] else (name, "", "latest")
    host, slash, rest = ref.partition("/")
    if not slash or "." not in host:
        host, rest = "registry-1.docker.io", ref if slash else f"library/{ref}"
    url = f"https://{host}/v2/{rest}/manifests/{tag}"
    status, where, _ = ask(url)
    if status != 401 or not where:
        return status
    part = dict(re.findall(r'(\w+)="([^"]*)"', where))
    scope = f"service={part.get('service', '')}&scope=repository:{rest}:pull"
    status, _, body = ask(f"{part['realm']}?{scope}", "GET")
    if status != 200:
        return status
    said = json.loads(body)
    return ask(url, token=str(said.get("token") or said.get("access_token")))[0]


def main() -> int:
    if len(sys.argv) < 2:
        print(__doc__, file=sys.stderr)
        return 2
    docs = Path(sys.argv[1])
    found: dict[str, set[str]] = {}
    for page in [*sorted(docs.rglob("*.md*")), *map(Path, sys.argv[2:])]:
        text = page.read_text(encoding="utf-8")
        for number, line in enumerate(text.splitlines(), start=1):
            for pattern in NAMES:
                for name in re.findall(pattern, line):
                    # A chart has a manifest of its own kind, and a mask such as X.Y.Z is no tag.
                    if "/charts/" not in name and "X.Y" not in name:
                        found.setdefault(name.rstrip("."), set()).add(f"{page.name}:{number}")
    bad, silent = 0, 0
    wanted = dict.fromkeys(sorted(found), (200,))
    wanted |= {"library/nginx:alpine": (200,), "av1155/no-such-image-rv:latest": (401, 403, 404)}
    for name, want in wanted.items():
        status = manifest(name)
        where = ", ".join(sorted(found.get(name, {"control"}))[:3])
        word = "NOT RUN" if status in (0, 429) else "PASS" if status in want else "FAIL"
        bad, silent = bad + (word == "FAIL"), silent + (word == "NOT RUN")
        print(f"{word}  {name}: {status or 'no answer'} [{where}]")
    print(f"docs-images: {'FAIL' if bad else 'NOT RUN' if silent else 'PASS'}")
    return 1 if bad else 3 if silent else 0


if __name__ == "__main__":
    sys.exit(main())
