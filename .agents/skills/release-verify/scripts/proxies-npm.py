"""Full tier, proxies: set Nginx Proxy Manager up through its API, as its page does for a user.

    python proxies-npm.py API CERTS setup
    python proxies-npm.py API CERTS cache HOST on|off
    python proxies-npm.py API CERTS advanced HOST FILE

API is the admin port, such as http://127.0.0.1:19676. CERTS holds leaf.pem, ca.pem and key.pem.
`setup` goes through the first-run form (the first user), signs in, uploads the certificate as a
custom one and creates four proxy hosts, all with Force SSL, HTTP/2 and Block Common Exploits on:

    houndarr.example.com   forwards to houndarr:8877
    example.com            the mock as "the other app", custom location /houndarr/ to houndarr:8877
    strip.example.com      the same, with the location's host written houndarr/ to strip the prefix
    wrong.example.com      the same, with the location written /houndarr, without its slash

`cache` turns Cache Assets on or off for one host, `advanced` puts FILE into its Custom Nginx
Configuration. Sign-in details are made up here and live only
in the throwaway container. Prints what NPM says about each host. Exit: 0 every host is online,
1 a call failed or a host is not, 2 usage.
"""

import json
import sys
import time
import urllib.error
import urllib.request
import uuid
from pathlib import Path

EMAIL = "check@example.com"
SECRET = "Npm-Check-1!"  # noqa: S105


class Npm:
    def __init__(self, api: str) -> None:
        self.api = api.rstrip("/") + "/api"
        self.token = ""

    def call(
        self, method: str, path: str, data: object = None, raw: tuple[str, bytes] | None = None
    ) -> object:
        body, kind = None, "application/json"
        if raw is not None:
            kind, body = raw
        elif data is not None:
            body = json.dumps(data).encode()
        request = urllib.request.Request(self.api + path, data=body, method=method)  # noqa: S310
        if body is not None:
            request.add_header("Content-Type", kind)
        if self.token:
            request.add_header("Authorization", f"Bearer {self.token}")
        try:
            with urllib.request.urlopen(request, timeout=60) as answer:  # noqa: S310
                return json.loads(answer.read() or b"null")
        except urllib.error.HTTPError as exc:
            text = exc.read().decode("utf-8", "replace")[:300]
            raise SystemExit(f"proxies-npm: {method} {path} answered {exc.code}: {text}") from None

    def wait(self, cap: float = 120) -> dict[str, object]:
        end = time.monotonic() + cap
        while time.monotonic() < end:
            try:
                with urllib.request.urlopen(self.api + "/", timeout=5) as answer:  # noqa: S310
                    state = json.loads(answer.read())
                if state.get("status") == "OK":
                    return dict(state)
            except (OSError, ValueError):
                pass
            time.sleep(1)
        raise SystemExit(f"proxies-npm: the API did not answer within {cap:.0f}s")

    def sign_in(self) -> None:
        answer = self.call("POST", "/tokens", {"identity": EMAIL, "secret": SECRET})
        self.token = str(dict(answer)["token"])  # type: ignore[call-overload]


def upload(files: dict[str, Path]) -> tuple[str, bytes]:
    edge = uuid.uuid4().hex
    body = b""
    for field, path in files.items():
        head = (
            f"--{edge}\r\n"
            f'Content-Disposition: form-data; name="{field}"; filename="{path.name}"\r\n'
            "Content-Type: application/x-pem-file\r\n\r\n"
        )
        body += head.encode() + path.read_bytes() + b"\r\n"
    return f"multipart/form-data; boundary={edge}", body + f"--{edge}--\r\n".encode()


def setup(npm: Npm, certs: Path) -> int:
    state = npm.wait()
    print(f"Nginx Proxy Manager {'.'.join(str(v) for v in dict(state['version']).values())}")  # type: ignore[call-overload]
    if not state.get("setup"):
        npm.call(
            "POST",
            "/users",
            {
                "name": "Release Check",
                "nickname": "Check",
                "email": EMAIL,
                "roles": ["admin"],
                "is_disabled": False,
                "auth": {"type": "password", "secret": SECRET},
            },
        )
    npm.sign_in()
    made = npm.call("POST", "/nginx/certificates", {"provider": "other", "nice_name": "check"})
    certificate = int(dict(made)["id"])  # type: ignore[call-overload]
    files = {
        "certificate": certs / "leaf.pem",
        "certificate_key": certs / "key.pem",
        "intermediate_certificate": certs / "ca.pem",
    }
    npm.call("POST", f"/nginx/certificates/{certificate}/upload", raw=upload(files))

    base: dict[str, object] = {
        "forward_scheme": "http",
        "access_list_id": 0,
        "certificate_id": certificate,
        "ssl_forced": True,
        "http2_support": True,
        "hsts_enabled": False,
        "hsts_subdomains": False,
        "block_exploits": True,
        "caching_enabled": False,
        "allow_websocket_upgrade": False,
        "advanced_config": "",
        "meta": {},
    }
    houndarr = {"forward_host": "houndarr", "forward_port": 8877}
    other = {"forward_host": "mock", "forward_port": 9100}

    def location(path: str, host: str) -> dict[str, object]:
        return {
            "path": path,
            "forward_scheme": "http",
            "forward_host": host,
            "forward_port": 8877,
            "advanced_config": "",
        }

    hosts: list[tuple[str, dict[str, object], list[dict[str, object]]]] = [
        ("houndarr.example.com", dict(houndarr), []),
        ("example.com", dict(other), [location("/houndarr/", "houndarr")]),
        ("strip.example.com", dict(other), [location("/houndarr/", "houndarr/")]),
        ("wrong.example.com", dict(other), [location("/houndarr", "houndarr")]),
    ]
    for name, target, locations in hosts:
        npm.call(
            "POST",
            "/nginx/proxy-hosts",
            {**base, **target, "domain_names": [name], "locations": locations},
        )
    return report(npm)


def report(npm: Npm) -> int:
    """NPM tests each host's config with nginx and stores the result on the host."""
    bad = 0
    for host in list(npm.call("GET", "/nginx/proxy-hosts")):  # type: ignore[call-overload]
        meta = host.get("meta") or {}
        online = bool(meta.get("nginx_online"))
        bad += not online
        why = "" if online else f": {str(meta.get('nginx_err'))[:300]}"
        cache = "on" if host.get("caching_enabled") else "off"
        print(f"{host['domain_names'][0]} online={online} cache-assets={cache}{why}")
    return 1 if bad else 0


def change(npm: Npm, name: str, what: dict[str, object]) -> int:
    npm.wait()
    npm.sign_in()
    for host in list(npm.call("GET", "/nginx/proxy-hosts")):  # type: ignore[call-overload]
        if name in host["domain_names"]:
            npm.call("PUT", f"/nginx/proxy-hosts/{host['id']}", what)
            return report(npm)
    print(f"proxies-npm: no host {name}", file=sys.stderr)
    return 1


def main() -> int:
    args = sys.argv[1:]
    if len(args) == 3 and args[2] == "setup":
        return setup(Npm(args[0]), Path(args[1]))
    if len(args) == 5 and args[2] == "cache" and args[4] in ("on", "off"):
        return change(Npm(args[0]), args[3], {"caching_enabled": args[4] == "on"})
    if len(args) == 5 and args[2] == "advanced":
        text = Path(args[4]).read_text(encoding="utf-8")
        return change(Npm(args[0]), args[3], {"advanced_config": text})
    print(__doc__, file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main())
