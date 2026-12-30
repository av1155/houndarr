"""Full tier: does every install method and integration the docs name have a scenario?

    python methods-check.py REPO METHODS_TSV SCENARIO_DIR

Reads the install pages, the sections of the reverse proxy page, the sign-in tabs, the tested apps
and forks, and a list of platform names anywhere in the docs, the README and the chart, and
compares them with METHODS_TSV. FAIL when the docs name something the table does not, when the
table names something the docs no longer do, or when a row's scenario is not among select.sh's
`always` or its file never mentions the method. It can't see a platform whose name NAMES lacks,
nor what a scenario does with a method. A NOTE per row that says what its scenario can't run
here. Exit: 0 PASS, 1 FAIL.
"""

import re
import sys
from pathlib import Path

# A name here counts as soon as a page mentions it; add a platform the day the docs do.
NAMES = (
    "SWAG|Nginx Proxy Manager|HAProxy|Apache|Pangolin|Cloudflare|Tailscale|Zoraxy|NPMplus|Envoy|"
    "Istio|Podman|Proxmox|LXC|Synology|QNAP|TrueNAS|CasaOS|Portainer|Dockge|Coolify|Komodo|Swarm|"
    "Nomad|OpenShift|k3s|MicroK8s|Talos|Flux|Argo CD|ArgoCD|Kustomize|OpenMediaVault|Umbrel|"
    "Runtipi|Cosmos|NixOS|systemd|Homepage|Homarr|Organizr|Heimdall|Dashy|Glance|Prometheus|"
    "Grafana|Home Assistant|Keycloak|Zitadel|Pocket ID|TinyAuth|Kanidm|Okta|Windows Server|WSL|"
    "CapRover|Dokploy|Easypanel|Dokku|Rancher|YunoHost|DietPi|ZimaOS|Auth0|Logto"
)
# Sections of the proxy page that name no setup; any other heading there counts as one.
NO_SETUP = {"Required settings", "Serving from a sub-path", "Trusted proxies"}


def mentions(page: Path, name: str) -> bool:
    """Say whether a scenario file names the method, a heading's bracketed words aside."""
    text = " ".join(page.read_text(encoding="utf-8").split())
    return re.sub(r" \(.*\)$", "", name).lower() in text.lower()


def main() -> int:
    repo, table, scenarios = Path(sys.argv[1]), Path(sys.argv[2]), Path(sys.argv[3])
    docs = repo / "website" / "docs"
    found: set[tuple[str, str]] = set()
    install = docs / "guides" / "installation"
    # A page in a subfolder keeps the folder in its name, since `nas/docker` is not `docker`.
    names = [p.relative_to(install).with_suffix("").as_posix() for p in install.rglob("*.md*")]
    found |= {("install", name) for name in names}
    proxy = (docs / "guides" / "reverse-proxy.md").read_text(encoding="utf-8")
    headings = set(re.findall(r"^#{2,} (?:Example: )?(.+)$", proxy, re.M))
    found |= {("proxy", m) for m in headings - NO_SETUP}
    sso = (docs / "guides" / "sso-proxy-auth.md").read_text(encoding="utf-8")
    found |= {("sso", m) for m in re.findall(r"""<TabItem\b[^>]*?\svalue=["']([^"']+)""", sso)}
    compat = (docs / "reference" / "compatibility.md").read_text(encoding="utf-8")
    tested = compat.split("## Tested versions", 1)[1].split("\n\n", 2)[1]
    rows = [line.split("|")[1].strip() for line in tested.splitlines()[2:]]
    forks = compat.split("## Readarr forks", 1)[1]
    found |= {("app", name) for name in rows if name}
    found |= {("app", m) for m in re.findall(r"^- \[([^\]]+)\]\(", forks, re.M)}
    pages = [*docs.rglob("*.md*"), repo / "README.md", *(repo / "charts").rglob("*.*")]
    text = "\n".join(p.read_text(encoding="utf-8") for p in pages if p.is_file())
    # Case matters: some of these names are ordinary words in lower case.
    found |= {("mention", m) for m in re.findall(rf"(?<![\w-])({NAMES})(?![\w-])", text)}

    listed: dict[tuple[str, str], str] = {}
    for line in table.read_text(encoding="utf-8").splitlines():
        if line and not line.startswith("#"):
            kind, name, scenario, *limit = line.split("\t")
            listed[(kind, name)] = scenario
            if limit:
                print(f"NOTE  {kind} {name!r}, not run here: {limit[0]}")
    bad = [f"no scenario runs {kind} {name!r}" for kind, name in sorted(found - set(listed))]
    bad += [
        f"the docs no longer name {kind} {name!r}" for kind, name in sorted(set(listed) - found)
    ]
    select = Path(__file__).with_name("select.sh").read_text(encoding="utf-8")
    always = re.search(r'^always="([^"]+)"', select, re.M)
    every_run = always.group(1).split() if always else []
    for (kind, name), scenario in listed.items():
        page = scenarios / f"{scenario}.md"
        if scenario not in every_run:
            bad.append(f"{scenario}, the scenario of {kind} {name!r}, doesn't run every time")
        elif not page.is_file():
            bad.append(f"scenario file missing: {page.name}")
        elif not mentions(page, name):
            bad.append(f"{page.name} never mentions {kind} {name!r}")
    for line in bad:
        print(f"FAIL  {line}")
    counts = f"{len(found)} named in the docs, {len(listed)} listed"
    print(f"methods: {'FAIL' if bad else 'PASS'} ({counts})")
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
