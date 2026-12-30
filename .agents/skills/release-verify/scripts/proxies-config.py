"""Full tier, proxies: write each proxy's config files out of the reverse proxy docs page.

    python proxies-config.py KIND PAGE OUT [KEY=VALUE ...]

KIND     nginx, caddy, traefik, npm, swag, chain, example, outside, ipv6 or same-machine
PAGE     guides/reverse-proxy.md of the docs under test
OUT      a folder; the files each kind writes are named in its function below

The page's blocks go in as they stand. What a reader has to replace is replaced here by exact
text, and a text that is not on the page any more, or is there twice, ends with exit 1 and its
name, so an example that moved or changed fails the check instead of being tested in an old form.
An address or range the page lets Houndarr trust becomes the test network's address or range, so a
page that lists too much still does. Added lines, which the page does not have, carry the comment
"added by the check" where the format allows one. Exit: 0 written, 1 the page changed, 2 usage.
"""

import re
import sys
from pathlib import Path

from docblock import blocks

NGINX = "Example: Nginx"
CADDY = "Example: Caddy"
TRAEFIK = "Example: Traefik (Docker labels)"
SUBPATH = "Serving from a sub-path"
FIXED = "Give the proxy a fixed address"
HOST_PROXY = "A proxy outside Docker"
CDN = "Behind a CDN"
MANAGER = "Nginx Proxy Manager"
OTHER = '    location / {  # added by the check\n        return 404 "the other app\\n";\n    }\n'


class PageChangedError(Exception):
    """The docs page no longer holds a text this check relies on."""


class DocsPage:
    def __init__(self, path: Path) -> None:
        self.text = path.read_text(encoding="utf-8")
        self.blocks = blocks(self.text)

    def block(self, heading: str, lang: str, number: int = 1) -> str:
        hits = [b for b in self.blocks if b["heading"] == heading and b["lang"] == lang]
        if len(hits) < number:
            raise PageChangedError(f"no {lang} block {number} under '{heading}'")
        return str(hits[number - 1]["body"])

    def says(self, sentence: str) -> None:
        if sentence not in re.sub(r"\s+", " ", self.text):
            raise PageChangedError(f"the page no longer says: {sentence}")

    def maybe(self, heading: str, lang: str) -> str:
        """The block, or nothing: the check that needs it then runs without it."""
        try:
            return self.block(heading, lang)
        except PageChangedError:
            return ""


def swap(text: str, old: str, new: str) -> str:
    """Replace *old*, which has to be in *text* exactly once."""
    if text.count(old) != 1:
        raise PageChangedError(f"{text.count(old)} x {old!r}, want 1")
    return text.replace(old, new)


def trusting(text: str, keys: dict[str, str]) -> str:
    """The block with the test network's numbers in HOUNDARR_TRUSTED_PROXIES."""
    found = re.findall(r"HOUNDARR_TRUSTED_PROXIES=(\S+)", text)
    if len(found) != 1:
        raise PageChangedError(f"{len(found)} x HOUNDARR_TRUSTED_PROXIES in the example, want 1")
    ours = keys["subnet"] if "/" in found[0] else keys["proxy"]
    return text.replace(f"HOUNDARR_TRUSTED_PROXIES={found[0]}", f"HOUNDARR_TRUSTED_PROXIES={ours}")


def indent(text: str, by: int) -> str:
    return "".join(" " * by + line if line.strip() else line for line in text.splitlines(True))


def nginx_server(page: DocsPage, name: str, inside: str) -> str:
    """The page's server block for another host name, with *inside* in place of its location."""
    own = page.block(NGINX, "nginx")
    head, mark, _ = own.partition("    location / {")
    if not mark:
        raise PageChangedError("the Nginx example has no 'location / {'")
    head = swap(head, "server_name houndarr.example.com;", f"server_name {name};")
    head = swap(head, "listen 443 ssl;", "listen 443 ssl;\n    http2 on;  # added by the check")
    return f"{head}{inside}}}\n"


def nginx(page: DocsPage, out: Path, _: dict[str, str]) -> None:
    """houndarr.conf: the own host as on the page, a host per sub-path form, and the wrong form.

    The sub-path hosts also turn HTTP/2 on, which the page's example does not.
    """
    location = page.block(SUBPATH, "nginx")
    page.says("To strip the prefix, write `proxy_pass http://houndarr:8877/;` with the trailing")
    page.says("Keep the slash at the end of `location /houndarr/` too")
    strip = swap(location, "proxy_pass http://houndarr:8877;", "proxy_pass http://houndarr:8877/;")
    wrong = swap(location, "location /houndarr/ {", "location /houndarr {")
    (out / "houndarr.conf").write_text(
        "\n".join(
            [
                page.block(NGINX, "nginx"),
                nginx_server(page, "example.com", indent(location, 4) + OTHER),
                nginx_server(page, "strip.example.com", indent(strip, 4) + OTHER),
                nginx_server(page, "wrong.example.com", indent(wrong, 4) + OTHER),
            ]
        ),
        encoding="utf-8",
    )


def caddy_site(block: str, old: str, new: str) -> str:
    """*block* for the site *new*, with the check's own certificate instead of a public one."""
    line = "    tls /certs/cert.pem /certs/key.pem  # added by the check\n"
    return swap(block, f"{old} {{\n", f"{new} {{\n{line}")


def caddy(page: DocsPage, out: Path, _: dict[str, str]) -> None:
    """Caddyfile: the page's three sites, and the pass-through one without its slash."""
    own = page.block(CADDY, "text")
    through = page.block(SUBPATH, "text", 1)
    strip = page.block(SUBPATH, "text", 2)
    if "handle_path" not in strip:
        raise PageChangedError("the second Caddy sub-path example has no handle_path")
    wrong = swap(through, "reverse_proxy /houndarr/* ", "reverse_proxy /houndarr* ")
    (out / "Caddyfile").write_text(
        "\n".join(
            [
                caddy_site(own, "houndarr.example.com", "houndarr.example.com"),
                caddy_site(through, "example.com", "example.com"),
                caddy_site(strip, "example.com", "strip.example.com"),
                caddy_site(wrong, "example.com", "wrong.example.com"),
            ]
        ),
        encoding="utf-8",
    )


TRAEFIK_TLS = """\
tls:
  certificates:
    - certFile: /certs/cert.pem
      keyFile: /certs/key.pem
"""


def traefik(page: DocsPage, out: Path, keys: dict[str, str]) -> None:
    """own.yml, pass.yml and strip.yml for docker compose, dynamic/check.yml for Traefik.

    Needs subnet=CIDR, the network Traefik and Houndarr share, and proxy=IP, Traefik's address.
    The certificate resolver keeps its name; proxies-lib.sh points it at a dead address, and the
    certificate comes from a file.
    """
    own = page.block(TRAEFIK, "yaml")
    (out / "own.yml").write_text(trusting(own, keys), encoding="utf-8")
    for number, name in ((1, "pass"), (2, "strip")):
        labels = page.block(SUBPATH, "yaml", number)
        if ("stripprefix" in labels) != (name == "strip"):
            raise PageChangedError(f"Traefik sub-path example {number} is not the {name} one")
        (out / f"{name}.yml").write_text(
            "services:\n  houndarr:\n" + indent(labels, 4), encoding="utf-8"
        )
    page.says("`PathPrefix` alone matches any path that starts with the string")
    (out / "dynamic").mkdir(exist_ok=True)
    (out / "dynamic" / "check.yml").write_text(
        TRAEFIK_TLS
        + "http:\n  routers:\n    wrong:\n"
        + "      rule: Host(`wrong.example.com`) && PathPrefix(`/houndarr`)\n"
        + "      entryPoints: [websecure]\n      service: houndarr@docker\n      tls: {}\n",
        encoding="utf-8",
    )


def swag(_: DocsPage, out: Path, keys: dict[str, str]) -> None:
    """SWAG's own templates filled in as their tags ask: nginx/proxy-confs/ and site-confs/.

    Needs subdomain=FILE and subfolder=FILE, the _template samples of the SWAG image. The strip
    host uses the rewrite line SWAG's own samples use for apps without a URL base.
    """

    def fill(name: str) -> str:
        text = Path(keys[name]).read_text(encoding="utf-8")
        kept = [x for x in text.splitlines(True) if "REMOVE THIS LINE BEFORE SUBMITTING" not in x]
        text = "".join(kept)
        for tag, value in (
            ("<container_name>", "houndarr"),
            ("<port_number>", "8877"),
            ("<http or https>", "http"),
        ):
            if tag not in text:
                raise PageChangedError(f"SWAG's {name} template has no {tag}")
            text = text.replace(tag, value)
        return text

    confs, sites = out / "nginx" / "proxy-confs", out / "nginx" / "site-confs"
    confs.mkdir(parents=True, exist_ok=True)
    sites.mkdir(parents=True, exist_ok=True)
    folder = fill("subfolder")
    (confs / "houndarr.subdomain.conf").write_text(fill("subdomain"), encoding="utf-8")
    (confs / "houndarr.subfolder.conf").write_text(folder, encoding="utf-8")
    active = "\n    proxy_pass $upstream_proto://$upstream_app:$upstream_port;\n"
    strip = swap(folder, active, "\n    rewrite ^/houndarr/(.*)$ /$1 break;" + active)
    (sites / "strip.conf").write_text(
        "server {\n    listen 443 ssl;\n    server_name strip.example.com;\n"
        "    include /config/nginx/ssl.conf;\n" + indent(strip, 4) + "}\n",
        encoding="utf-8",
    )


def npm(page: DocsPage, out: Path, _: dict[str, str]) -> None:
    """advanced.txt: the line for Custom Nginx Configuration, empty when the page has none."""
    (out / "advanced.txt").write_text(page.maybe(MANAGER, "nginx"), encoding="utf-8")


def chain(page: DocsPage, out: Path, keys: dict[str, str]) -> None:
    """A CDN's stand-in (outer.conf) in front of one own proxy: Nginx, Caddy or Traefik.

    Needs inner=IP and outer=IP, their addresses, and subnet= and proxy= as traefik() does. The
    CDN's range of the page becomes the stand-in's address. Writes nginx.conf, Caddyfile and
    Caddyfile.told, own.yml, dynamic/check.yml and traefik.told, Traefik's extra argument. The
    "told" files hold the page's blocks for a CDN; without such a block they add nothing.
    """
    own = page.block(NGINX, "nginx")
    inner = f"proxy_pass https://{keys['inner']};\n        proxy_ssl_server_name on;\n"
    inner += "        proxy_ssl_name $host;\n"
    outer = swap(own, "proxy_pass http://houndarr:8877;\n", inner)
    (out / "outer.conf").write_text(outer, encoding="utf-8")
    (out / "nginx.conf").write_text(own, encoding="utf-8")
    site = caddy_site(page.block(CADDY, "text"), "houndarr.example.com", "houndarr.example.com")
    told = {lang: page.maybe(CDN, lang) for lang in ("text", "yaml")}
    for lang, block in told.items():
        told[lang] = swap(block, "203.0.113.0/24", f"{keys['outer']}/32") if block else ""
    (out / "Caddyfile").write_text(site, encoding="utf-8")
    (out / "Caddyfile.told").write_text(f"{told['text']}\n{site}", encoding="utf-8")
    argument = re.fullmatch(r'- "(\S+)"\s*', told["yaml"]) if told["yaml"] else None
    if told["yaml"] and argument is None:
        raise PageChangedError("Traefik's block for a CDN is not one quoted argument")
    (out / "traefik.told").write_text(argument.group(1) if argument else "", encoding="utf-8")
    traefik(page, out, keys)


def example_file(page: DocsPage, keys: dict[str, str]) -> str:
    """The worked example with a network name, a range, a port and a volume of the check's own.

    Needs net=NAME, prefix=10.1.2. (the range's first three numbers), port=PORT and volume=NAME.
    The addresses keep their last number. The images and names come from the caller's own file.
    """
    text = page.block(FIXED, "yaml")
    if text.count("172.30.0.") < 3:
        raise PageChangedError("the worked example no longer uses 172.30.0.x")
    text = text.replace("172.30.0.", keys["prefix"])
    text = swap(text, "    name: proxy\n", f"    name: {keys['net']}\n")
    text = swap(text, '"443:443"', f'"{keys["port"]}:443"')
    text = swap(text, "- ./data:/data", "- data:/data")
    return f"{text}\nvolumes:\n  data:\n    name: {keys['volume']}\n    external: true\n"


def example(page: DocsPage, out: Path, keys: dict[str, str]) -> None:
    """The worked example: one.yml as printed; two-proxy.yml and two-houndarr.yml, the same with a
    Compose file for each; houndarr.conf, the Nginx example it names. old-proxy.yml is the proxy's
    file before its reader found the page, two-apps.yml Houndarr's with the network it shares with
    the apps."""
    page.says("in Houndarr's file write `external: true` in place of the `ipam:` lines")
    page.says("add the network they share, such as `default`, but keep the proxy out of that one.")
    page.says(
        "Docker can't give a range to a network you already have: Compose stops the proxy and then"
        " fails. Run `docker compose down` for every app on that network first. If the network is"
        " still there, remove it with `docker network rm` and its name. Then start the proxy, and"
        " the other apps after it."
    )
    text = example_file(page, keys)
    (out / "one.yml").write_text(text, encoding="utf-8")
    (out / "houndarr.conf").write_text(page.block(NGINX, "nginx"), encoding="utf-8")
    services, _, rest = text.partition("networks:\n  proxy:\n    name:")
    nginx_part, mark, houndarr_part = services.partition("  houndarr:\n")
    networks, volumes = rest.split("\nvolumes:\n")
    if not mark or "ipv4_address" not in nginx_part or "ipv4_address" in houndarr_part:
        raise PageChangedError("the worked example is not Nginx, then Houndarr, then the network")
    ipam = f"    ipam:\n      config:\n        - subnet: {keys['prefix']}0/24\n"
    shared = "networks:\n  proxy:\n    name:" + swap(networks, ipam, "    external: true\n")
    (out / "two-proxy.yml").write_text(
        f"{nginx_part}networks:\n  proxy:\n    name:{networks}", encoding="utf-8"
    )
    fixed = f"      proxy:\n        ipv4_address: {keys['prefix']}250\n"
    old = swap(nginx_part, fixed, "      - proxy\n")
    (out / "old-proxy.yml").write_text(
        f"{old}networks:\n  proxy:\n    name:{swap(networks, ipam, '')}", encoding="utf-8"
    )
    for name, networks_too in (("two-houndarr", ""), ("two-apps", "      - default\n")):
        part = swap(houndarr_part, "      - proxy\n", f"      - proxy\n{networks_too}")
        (out / f"{name}.yml").write_text(
            f"services:\n{mark}{part}{shared}\nvolumes:\n{volumes}", encoding="utf-8"
        )


def outside(page: DocsPage, out: Path, keys: dict[str, str]) -> None:
    """The worked example without its proxy, which runs on the Docker host: page.yml, and open.yml
    with the port open to everyone. houndarr.conf is the Nginx example for that proxy.

    Needs what example_file() does, and inner=PORT for Houndarr's own port.
    """
    page.says("List that address, and publish the port to that machine only")
    page.says("The proxy then forwards to `http://127.0.0.1:8877`")
    text = example_file(page, {**keys, "port": keys["inner"]})
    head, tail = text.split("  nginx:\n", 1)
    text = head + "  houndarr:\n" + tail.split("  houndarr:\n", 1)[1]
    ports = page.block(HOST_PROXY, "yaml")
    ports = swap(ports, "127.0.0.1:8877:8877", f"127.0.0.1:{keys['inner']}:8877")
    text = swap(text, "    volumes:\n", indent(ports, 4) + "    volumes:\n")
    trust = "HOUNDARR_TRUSTED_PROXIES=" + keys["prefix"]
    text = swap(text, f"{trust}250", f"{trust}1")
    (out / "page.yml").write_text(text, encoding="utf-8")
    (out / "open.yml").write_text(swap(text, '"127.0.0.1:', '"'), encoding="utf-8")
    conf = swap(page.block(NGINX, "nginx"), "listen 443 ssl;", f"listen {keys['port']} ssl;")
    conf = swap(conf, "http://houndarr:8877", f"http://127.0.0.1:{keys['inner']}")
    (out / "houndarr.conf").write_text(conf, encoding="utf-8")


def ipv6(page: DocsPage, out: Path, keys: dict[str, str]) -> None:
    """houndarr.conf: the page's Nginx example, listening on IPv6 too.

    Needs houndarr6=IPV6. Port 443 has an IPv4 and an IPv6 listener; 8443 has one listener for
    both, which writes an IPv4 visitor as ::ffff:a.b.c.d. over6.example.com reaches Houndarr
    over IPv6.
    """
    own = page.block(NGINX, "nginx")
    both = "listen 443 ssl;\n    listen [::]:443 ssl;  # added by the check"
    dual = swap(own, "listen 443 ssl;", both)
    mapped = swap(own, "listen 443 ssl;", "listen [::]:8443 ssl ipv6only=off;")
    over6 = swap(dual, "houndarr.example.com", "over6.example.com")
    over6 = swap(over6, "http://houndarr:8877", f"http://[{keys['houndarr6']}]:8877")
    (out / "houndarr.conf").write_text("\n".join([dual, mapped, over6]), encoding="utf-8")


def same_machine(page: DocsPage, out: Path, _: dict[str, str]) -> None:
    """houndarr.conf: the page's Nginx example, connecting to Houndarr on localhost."""
    page.says("connects to `localhost` or `127.0.0.1`, without Docker in between, comes from")
    own = page.block(NGINX, "nginx")
    (out / "houndarr.conf").write_text(
        swap(own, "http://houndarr:8877", "http://localhost:8877"), encoding="utf-8"
    )


KINDS = {
    "nginx": nginx,
    "caddy": caddy,
    "traefik": traefik,
    "npm": npm,
    "swag": swag,
    "chain": chain,
    "example": example,
    "outside": outside,
    "ipv6": ipv6,
    "same-machine": same_machine,
}


def main() -> int:
    if len(sys.argv) < 4 or sys.argv[1] not in KINDS:
        print(__doc__, file=sys.stderr)
        return 2
    kind, out = sys.argv[1], Path(sys.argv[3])
    keys = dict(pair.split("=", 1) for pair in sys.argv[4:])
    out.mkdir(parents=True, exist_ok=True)
    try:
        KINDS[kind](DocsPage(Path(sys.argv[2])), out, keys)
    except PageChangedError as exc:
        print(f"proxies-config {kind}: {exc}", file=sys.stderr)
        return 1
    except KeyError as exc:
        print(f"proxies-config {kind}: {exc} is not given", file=sys.stderr)
        return 2
    print(f"proxies-config {kind}: written to {out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
