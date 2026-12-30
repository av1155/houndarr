"""Unraid's template for Houndarr: the docker command it turns into, and what the docs say about it.

    python unraid-template.py command XML [options]       print the command Unraid runs on Apply
        --field 'NAME=VALUE'    a field as the owner edits it, by its name in the editor
        --var KEY=VALUE         a variable added with "Add another Path, Port, Variable, ..."
                                (both repeatable)
        --without NAME          a field the owner removed (repeatable)
        --network N             another Network Type, such as proxy for "Custom : proxy"
        --name N, --image REF   another container name or image
    python unraid-template.py check XML REPO [CREATEDOCKER_PHP]    compare fields, defaults and
        texts with the docs page, the variables table, the code and Unraid's own editor
    python unraid-template.py same A B    do two files hold the same command, word by word? The
        program's path, the word create or run -d and the "--" before the image don't count
    python unraid-template.py wiring A B    the same, for -e, -p and -v only (older Unraid versions
        pass fewer labels and limits)

`command` follows xmlToVar and xmlToCommand in Unraid's Helpers.php (github.com/unraid/webgui,
emhttp/plugins/dynamix.docker.manager/include); install-unraid.sh runs that PHP itself and
compares with `same`. Standard library only. One PASS or FAIL line per check, then
"unraid-template: PASS|FAIL". Exit: 0 PASS, 1 FAIL, 2 bad usage.
"""

import argparse
import re
import shlex
import sys
import xml.etree.ElementTree as ET
from pathlib import Path

FAILS: list[str] = []
# Read by the app, but of no use on Unraid: the image sets the first, the port field the others.
NOT_FOR_UNRAID = {"HOUNDARR_DATA_DIR", "HOUNDARR_HOST", "HOUNDARR_PORT"}
NUMBERS = [
    *("zero", "one", "two", "three", "four", "five", "six", "seven", "eight", "nine", "ten"),
    *("eleven", "twelve", "thirteen", "fourteen", "fifteen", "sixteen", "seventeen", "eighteen"),
]


def say(ok: bool, step: str, detail: str = "") -> None:
    print(f"{'PASS' if ok else 'FAIL'}  {step}{': ' + detail if detail else ''}")
    if not ok:
        FAILS.append(step)


def load(name: str) -> ET.Element:
    # The project's own template, and defusedxml is not in the standard library.
    return ET.parse(name).getroot()  # noqa: S314


def quote(text: str) -> str:
    """PHP's escapeshellarg."""
    return "'" + text.replace("'", "'\\''") + "'"


def fields(root: ET.Element) -> list[dict[str, str]]:
    found = []
    for node in root.iter("Config"):
        one = {
            key: node.get(key, "")
            for key in ("Name", "Target", "Default", "Mode", "Type", "Display")
        }
        default = one["Default"]
        if one["Type"] == "Variable" and "|" in default:
            default = default.split("|", 1)[0]
        one["Value"] = (node.text or "") or default
        found.append(one)
    return found


def command(args: argparse.Namespace) -> int:
    root = load(args.xml)
    text = {
        tag: (root.findtext(tag) or "")
        for tag in ("Name", "Repository", "Network", "WebUI", "Icon")
    }
    if args.name:
        text["Name"] = args.name
    if args.image:
        text["Repository"] = args.image
    if args.network:
        text["Network"] = args.network
    every = fields(root)
    for edit in args.field:
        name, _, value = edit.partition("=")
        hit = [one for one in every if one["Name"] == name]
        if len(hit) != 1:
            print(
                f"unraid-template: the template has {len(hit)} field(s) named {name!r}",
                file=sys.stderr,
            )
            return 1
        # An emptied field falls back to its default, as strlen($config['Value']) does.
        hit[0]["Value"] = value or hit[0]["Default"]
    for name in args.without:
        if name not in {one["Name"] for one in every}:
            print(f"unraid-template: the template has no field {name!r}", file=sys.stderr)
            return 1
    every = [one for one in every if one["Name"] not in args.without]
    for extra in args.var:
        key, _, value = extra.partition("=")
        every.append({"Type": "Variable", "Target": key, "Value": value, "Mode": ""})
    env = [
        quote("TZ=America/Los_Angeles"),
        'HOST_OS="Unraid"',
        quote("HOST_HOSTNAME=Tower"),
        quote("HOST_CONTAINERNAME=" + text["Name"]),
    ]
    labels = ["net.unraid.docker.managed=dockerman"]
    labels += ["net.unraid.docker.webui=" + quote(text["WebUI"])] if text["WebUI"] else []
    labels += ["net.unraid.docker.icon=" + quote(text["Icon"])] if text["Icon"] else []
    ports, paths = [], []
    for one in every:
        kind = one["Type"].lower()
        if kind == "variable":
            env.append(f"{quote(one['Target'])}={quote(one['Value'])}")
        elif kind == "port":
            ports.append(quote(f"{one['Value']}:{one['Target']}/{one['Mode']}"))
        elif kind == "path":
            paths.append(f"{quote(one['Value'])}:{quote(one['Target'])}:{quote(one['Mode'])}")
        else:
            print(f"unraid-template: no rule here for a {one['Type']} field", file=sys.stderr)
            return 1
    words = [
        "docker",
        "run",
        "-d",
        "--name=" + quote(text["Name"]),
        "--net=" + quote(text["Network"].lower()),
    ]
    words += ["--pids-limit", "2048"]
    for flag, group in (("-e", env), ("-l", labels), ("-p", ports), ("-v", paths)):
        for item in group:
            words += [flag, item]
    print(" ".join([*words, "--", quote(text["Repository"])]))
    return 0


def argv(name: str) -> list[str]:
    words = shlex.split(Path(name).read_text(encoding="utf-8"))
    start = next((i for i, word in enumerate(words) if word in ("create", "run")), None)
    if start is None:
        return []
    words = [word for word in words[start + 1 :] if word != "-d"]
    if "--" in words:
        words.remove("--")
    return words


def same(first: str, second: str, wiring: bool) -> int:
    one, two = argv(first), argv(second)
    if wiring:
        # Two names an older version leaves out; the app reads neither.
        skip = ("HOST_HOSTNAME=", "HOST_CONTAINERNAME=")
        one, two = (
            [
                f"{a} {b}"
                for a, b in zip(w, w[1:], strict=False)
                if a in ("-e", "-p", "-v") and not b.startswith(skip)
            ]
            for w in (one, two)
        )
    differ = [f"{a!r} against {b!r}" for a, b in zip(one, two, strict=False) if a != b]
    if len(one) != len(two):
        differ.append(f"{len(one)} against {len(two)} words")
    say(bool(one) and not differ, "same command", "; ".join(differ[:3]) or f"{len(one)} words")
    print(f"unraid-template: {'FAIL' if FAILS else 'PASS'}")
    return 1 if FAILS else 0


def section(page: str, start: str, end: str) -> str:
    match = re.search(rf"^{re.escape(start)}\n(.*?)^{re.escape(end)}\n", page, re.M | re.S)
    return match.group(1) if match else ""


def check(xml: str, repo: Path, editor: str) -> int:
    root = load(xml)
    every = fields(root)
    docs = repo / "website" / "docs"
    page = (docs / "guides" / "installation" / "unraid.md").read_text(encoding="utf-8")
    table = (docs / "reference" / "environment-variables.md").read_text(encoding="utf-8")
    main = (repo / "src" / "houndarr" / "__main__.py").read_text(encoding="utf-8")
    entry = (repo / "entrypoint.sh").read_text(encoding="utf-8")

    parts = re.split(
        r"^### (.+)$", section(page, "## Template fields", "## First launch"), flags=re.M
    )
    headings, bodies = parts[1::2], parts[2::2]
    order = []
    for one in every:
        spot = next((i for i, h in enumerate(headings) if one["Name"] in h), None)
        say(
            spot is not None,
            f"the page explains {one['Name']}",
            headings[spot] if spot is not None else "no heading",
        )
        if spot is None:
            continue
        order.append(spot)
        opening = " ".join(bodies[spot].split())[:120]
        if one["Default"]:
            wanted = [f"Default: `{one['Default']}`", f"`{one['Target']}={one['Default']}`"]
        else:
            wanted = ["Default: empty"]
        say(
            any(w in opening for w in wanted),
            f"the page's default for {one['Name']}",
            one["Default"] or "empty",
        )
    say(
        order == sorted(order) and set(order) == set(range(len(headings))),
        "same fields in the same order",
        f"{len(every)} fields, {len(headings)} headings",
    )

    advanced = sum(one["Display"].startswith("advanced") for one in every)
    flat = " ".join(page.split())
    say(
        f"The CA template exposes {NUMBERS[len(every)]} fields" in flat,
        "number of fields on the page",
        NUMBERS[len(every)],
    )
    say(
        f"{NUMBERS[advanced]} of them under **Show more settings**" in flat,
        "number under Show more settings",
        NUMBERS[advanced],
    )

    variables = [one for one in every if one["Type"] == "Variable"]
    for one in variables:
        name = one["Target"]
        read = (
            f'envvar="{name}"' in main
            or f"${{{name}:-" in entry
            or (
                name == "TZ"
                and '"TZ"' in (repo / "src/houndarr/app.py").read_text(encoding="utf-8")
            )
        )
        say(read, f"the app reads {name}")
    rows = dict(re.findall(r"^\| `([A-Z_]+)` \| (.+?) \|", table, re.M))
    for one in variables:
        if one["Target"] in ("PUID", "PGID"):
            continue  # Unraid's own user and group, on purpose
        shown = rows.get(one["Target"], "missing")
        say(
            shown == (f"`{one['Default']}`" if one["Default"] else "_(empty)_"),
            f"the variables table's default for {one['Target']}",
            shown,
        )
    absent = set(rows) - {one["Target"] for one in variables} - NOT_FOR_UNRAID
    extra = section(page, "## Adding env vars that are not in the template", "## Support")
    named = set(re.findall(r"^- `([A-Z_]+)`", extra, re.M))
    say(
        bool(absent) and named == absent,
        "variables the template leaves out are on the page",
        ", ".join(sorted(absent)),
    )

    port = next((one["Target"] for one in every if one["Type"] == "Port"), "")
    say(
        (root.findtext("WebUI") or "") == f"http://[IP]:[PORT:{port}]",
        "the WebUI button opens the web port",
        root.findtext("WebUI") or "",
    )
    say(
        (root.findtext("Repository") or "") == "ghcr.io/av1155/houndarr:latest",
        "the template's image",
        root.findtext("Repository") or "",
    )
    if editor:
        source = Path(editor).read_text(encoding="utf-8")
        for words in ("Show more settings", "Add another Path, Port, Variable, Label or Device"):
            say(
                words in source and words in flat,
                f"Unraid's editor says {words!r}, as the page does",
            )
    print(f"unraid-template: {'FAIL (' + ', '.join(FAILS) + ')' if FAILS else 'PASS'}")
    return 1 if FAILS else 0


def main() -> int:
    if len(sys.argv) < 3:
        print(__doc__, file=sys.stderr)
        return 2
    verb, rest = sys.argv[1], sys.argv[2:]
    if verb == "check" and len(rest) in (2, 3):
        return check(rest[0], Path(rest[1]), rest[2] if len(rest) == 3 else "")
    if verb in ("same", "wiring") and len(rest) == 2:
        return same(rest[0], rest[1], verb == "wiring")
    if verb == "command":
        p = argparse.ArgumentParser(add_help=False)
        p.add_argument("xml")
        p.add_argument("--field", action="append", default=[])
        p.add_argument("--var", action="append", default=[])
        p.add_argument("--without", action="append", default=[])
        p.add_argument("--network", default="")
        p.add_argument("--name", default="")
        p.add_argument("--image", default="")
        return command(p.parse_args(rest))
    print(__doc__, file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main())
