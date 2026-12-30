"""Full tier: does every install method and integration the docs name have a scenario?

    python methods-check.py REPO METHODS_TSV SCENARIO_DIR

Reads the install pages, the reverse proxy examples and the setups under "Trusted proxies", the
sign-in tabs, the tested apps and forks, and a list of platform names anywhere in the docs, the
README and the chart, and compares them with METHODS_TSV. FAIL when the docs name something the
table does not, when a scenario file is missing, or when the table names something the docs no
longer do. A NOTE per row that says what its scenario can't run here. Exit: 0 PASS, 1 FAIL.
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
    "Grafana|Home Assistant|Keycloak|Zitadel|Pocket ID|TinyAuth|Kanidm|Okta|Windows Server|WSL"
)


def main() -> int:
    repo, table, scenarios = Path(sys.argv[1]), Path(sys.argv[2]), Path(sys.argv[3])
    docs = repo / "website" / "docs"
    found: set[tuple[str, str]] = set()
    found |= {("install", p.stem) for p in (docs / "guides" / "installation").glob("*.md*")}
    proxy = (docs / "guides" / "reverse-proxy.md").read_text(encoding="utf-8")
    found |= {("proxy", m) for m in re.findall(r"^## Example: (.+)$", proxy, re.M)}
    found |= {("proxy", m) for m in re.findall(r"^### (.+)$", proxy, re.M)}
    sso = (docs / "guides" / "sso-proxy-auth.md").read_text(encoding="utf-8")
    found |= {("sso", m) for m in re.findall(r'<TabItem\s+value="([^"]+)"', sso)}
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
    bad += [
        f"scenario file missing: {s}.md"
        for s in sorted(set(listed.values()))
        if not (scenarios / f"{s}.md").is_file()
    ]
    for line in bad:
        print(f"FAIL  {line}")
    counts = f"{len(found)} named in the docs, {len(listed)} listed"
    print(f"methods: {'FAIL' if bad else 'PASS'} ({counts})")
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
