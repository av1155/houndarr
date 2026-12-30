"""Full tier, install-k8s: the Helm page's values table against the chart, without a cluster.

    python k8s-values.py HELM_PAGE CHART_FOLDER VALUES_JSON

VALUES_JSON is the chart's values.yaml as JSON (yq -o=json values.yaml), so this needs only the
standard library; `helm` has to be on PATH.
Checks: the table and values.yaml list the same keys with the same defaults; setting each key
changes what the chart renders, and a variable the table names for a key appears then; the chart's
labels are valid for a released version and for the version Flux makes of it, which has
"+<digest>" at its end (`helm template` never checks labels, the API server does).
Lines: PASS or FAIL, then "k8s-values: PASS|FAIL". Exit: 0 PASS, 1 FAIL, 2 usage.
"""

import json
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

# A label value as the API server accepts it (apimachinery's IsValidLabelValue).
LABEL = re.compile(r"(([A-Za-z0-9][-A-Za-z0-9_.]*)?[A-Za-z0-9])?")
# Values the generic change below would not reach or would make invalid.
CHANGED = {
    "securityMode": "nonroot",
    "env.cookieSamesite": "strict",
    "env.authMode": "proxy",
    "env.urlBase": "/houndarr",
    "ingress.annotations": {"rv": "yes"},
    "extraEnv": [{"name": "RV", "value": "yes"}],
}
FAILS = 0


def say(ok: bool, step: str, detail: str = "") -> None:
    global FAILS
    FAILS += not ok
    print(f"{'PASS' if ok else 'FAIL'}  {step}{': ' + detail if detail else ''}")


def leaves(node: object, prefix: str = "") -> dict[str, object]:
    if isinstance(node, dict) and node:
        found: dict[str, object] = {}
        for key, value in node.items():
            found |= leaves(value, f"{prefix}.{key}" if prefix else key)
        return found
    return {prefix: node}


def shown(value: object) -> str:
    if value == "":
        return '""'
    return json.dumps(value) if isinstance(value, (bool, dict, list)) else str(value)


def changed(key: str, value: object) -> object:
    if key in CHANGED:
        return CHANGED[key]
    if isinstance(value, bool):
        return not value
    return value + 1 if isinstance(value, int) else f"{value}rv"


def render(chart: Path, values: dict[str, object]) -> str:
    args = [
        token
        for key, value in values.items()
        for token in ("--set-json", f"{key}={json.dumps(value)}")
    ]
    done = subprocess.run(  # noqa: S603
        ["helm", "template", "houndarr", str(chart), *args],  # noqa: S607
        capture_output=True,
        text=True,
    )
    return done.stdout if done.returncode == 0 else f"render failed: {done.stderr.strip()}"


def main() -> int:
    if len(sys.argv) != 4:
        print(__doc__, file=sys.stderr)
        return 2
    page, chart = Path(sys.argv[1]).read_text(encoding="utf-8"), Path(sys.argv[2])
    values = leaves(json.loads(Path(sys.argv[3]).read_text(encoding="utf-8")))
    table = {
        key: (default, text)
        for key, default, text in re.findall(
            r"^\| `([^`]+)` \| `([^`]*)` \| (.*) \|$",
            page.split("## Values reference", 1)[-1],
            re.M,
        )
    }
    say(len(table) > 20, "the page has a values table", f"{len(table)} keys")
    missing, stale = sorted(set(values) - set(table)), sorted(set(table) - set(values))
    say(
        not missing,
        "every value of the chart is in the table",
        ", ".join(missing) or f"{len(values)} values",
    )
    say(not stale, "the table names no value the chart lacks", ", ".join(stale))
    wrong = [
        f"{k}: page {table[k][0]}, chart {shown(v)}"
        for k, v in values.items()
        if k in table and table[k][0] != shown(v)
    ]
    say(not wrong, "the defaults are the chart's", "; ".join(wrong))

    # Everything that only shows once an Ingress with TLS is on.
    on = {"ingress.enabled": True, "ingress.tls.enabled": True}
    usual = render(chart, on)
    dead, unnamed = [], []
    for key, value in values.items():
        rest = {k: v for k, v in on.items() if k != key}
        if key == "ingress.enabled":
            rest = {}
        before = usual if rest == on else render(chart, rest)
        after = render(chart, rest | {key: changed(key, value)})
        if before == after or after.startswith("render failed"):
            dead.append(f"{key} ({after[:120]})" if after.startswith("render failed") else key)
        for name in re.findall(r"HOUNDARR_[A-Z_]+", table.get(key, ("", ""))[1]):
            if f"name: {name}\n" not in after:
                unnamed.append(f"{key} without {name}")
    say(
        not dead,
        "setting each value changes the manifests",
        ", ".join(dead) or f"{len(values)} values",
    )
    say(not unnamed, "each variable the table names is set by its value", ", ".join(unnamed))
    control = render(chart, on | {"rv.unknown": "x"}) == usual
    say(control, "control: an unknown value changes nothing")

    for version in ("1.99.0", "1.99.0+0123456789ab"):
        with tempfile.TemporaryDirectory() as folder:
            copy = Path(shutil.copytree(chart, Path(folder) / "houndarr"))
            meta = copy / "Chart.yaml"
            meta.write_text(
                re.sub(
                    r"^version: .*$",
                    f"version: {version}",
                    meta.read_text(encoding="utf-8"),
                    flags=re.M,
                ),
                encoding="utf-8",
            )
            labels = re.findall(
                r'^\s+(?:helm\.sh|app\.kubernetes\.io)/[\w-]+: "?([^"\n]*)"?$',
                render(copy, on),
                re.M,
            )
        invalid = sorted(
            {label for label in labels if not LABEL.fullmatch(label) or len(label) > 63}
        )
        name = "labels are valid for " + (
            "the version Flux gives the chart" if "+" in version else "a released version"
        )
        say(
            len(labels) > 8 and not invalid,
            name,
            ", ".join(invalid) or f"{len(labels)} labels, chart {version}",
        )

    print(f"k8s-values: {'FAIL' if FAILS else 'PASS'}")
    return 1 if FAILS else 0


if __name__ == "__main__":
    sys.exit(main())
