"""Compare two builds of the CSS bundle, and trace every difference to the source diff.

    git diff -U20 "$RV_RANGE" -- src/houndarr | python g0-class-diff.py OLD_CSS NEW_CSS src/houndarr

The 20 lines of context keep the selector of a long rule in the diff. OLD_CSS and NEW_CSS are
app.built.css of the previous image and of the image under test. A build tool that changed can drop
a class, add one, or write the same class with other declarations. So this compares class names
first, then the declarations of every rule both bundles hold.

Prints one line per difference and what it traces to. A class counts as used when a class
attribute, a classList call or a class macro argument in src/houndarr's templates and scripts holds
the word. Last line: class-diff: PASS|FAIL. FAIL needs a look before it is a finding:
  a class is gone and still used, a new one is used and the diff doesn't name it, or a rule
  changed and the diff of the CSS files doesn't name its selector.
Exit: 0 PASS, 1 FAIL, 2 bad usage, or a control that found nothing (no known class in src/houndarr,
or no class or rule in a bundle).
"""

import re
import sys
from collections import defaultdict
from pathlib import Path

CLASS = re.compile(r"\.((?:\\.|[A-Za-z_-])(?:\\.|[\w-])*)")
USES = (
    re.compile(r"""\b\w*[cC]lass(?:Name)?\w*\s*(?:=|:|%\})\s*(["'`])(?P<text>.*?)\1""", re.S),
    re.compile(r"classList\.\w+\((?P<text>[^)]*)\)"),
)
WORD = re.compile(r"[\w:/\[\]().,%#-]+")
KNOWN = {"btn", "hidden", "flex", "dash-run-now"}

Rules = dict[str, list[str]]


def plain(name: str) -> str:
    return re.sub(r"\\(.)", r"\1", name)


def rules(css: str) -> Rules:
    """Declarations by selector, with the blocks around it (@layer, @media, a parent) in front."""
    found: Rules = defaultdict(list)
    stack: list[str] = []
    text = ""
    i = 0
    while i < len(css):
        char = css[i]
        if css.startswith("/*", i):
            i = css.index("*/", i) + 2
            continue
        if char == "\\":
            text += css[i : i + 2]
            i += 2
            continue
        if char in "\"'":
            end = i + 1
            while css[end] != char:
                end += 2 if css[end] == "\\" else 1
            text += css[i : end + 1]
            i = end + 1
            continue
        if char == "{":
            stack.append(text.strip())
            text = ""
        elif char in ";}":
            if stack and text.strip():
                found[" > ".join(stack)].append(text.strip())
            text = ""
            if char == "}":
                stack.pop()
        else:
            text += char
        i += 1
    return found


def words(text: str) -> set[str]:
    found = set(WORD.findall(text))
    return found | {word.strip(".:,()") for word in found}


def words_used(root: Path) -> set[str]:
    used: set[str] = set()
    for path in [*root.glob("templates/**/*.html"), *root.glob("static/js/*.js")]:
        text = path.read_text(encoding="utf-8")
        for pattern in USES:
            for match in pattern.finditer(text):
                used |= words(match["text"])
    return used


def main() -> int:
    if len(sys.argv) != 4:
        print(__doc__, file=sys.stderr)
        return 2
    old_css, new_css = (Path(p).read_text(encoding="utf-8") for p in sys.argv[1:3])
    used = words_used(Path(sys.argv[3]))
    diff = sys.stdin.read()
    named = words(diff)
    named_in_css = words(
        "".join(re.findall(r"^diff --git \S+\.css .*?(?=^diff --git |\Z)", diff, re.M | re.S))
    )
    old_names, new_names = ({plain(n) for n in CLASS.findall(css)} for css in (old_css, new_css))
    old_rules, new_rules = rules(old_css), rules(new_css)
    if not used >= KNOWN or not (old_names and new_names and old_rules and new_rules):
        print("class-diff: the control found nothing: wrong folder or bundle", file=sys.stderr)
        return 2
    print(f"classes: {len(old_names)} before, {len(new_names)} now; classes used: {len(used)}")
    failed = 0
    for label, only in (("gone", old_names - new_names), ("new", new_names - old_names)):
        for name in sorted(only):
            traced, in_use = name in named, name in used
            bad = in_use and (label == "gone" or not traced)
            failed += bad
            print(
                f"{'FAIL' if bad else 'ok  '}  {label} class {name}: "
                f"{'used' if in_use else 'used nowhere'}, "
                f"{'named' if traced else 'not named'} in the source diff"
            )
    changed = [s for s in old_rules if s in new_rules and old_rules[s] != new_rules[s]]
    print(f"rules: {len(old_rules)} before, {len(new_rules)} now, {len(changed)} changed")
    for selector in changed:
        parts = {plain(n) for n in CLASS.findall(selector)} | set(
            re.findall(r":root|@\w+", selector)
        )
        traced = bool(parts & named_in_css)
        failed += not traced
        print(
            f"{'ok  ' if traced else 'FAIL'}  changed rule {selector}: "
            f"{'named' if traced else 'not named'} in the source diff"
        )
        before, now = set(old_rules[selector]), set(new_rules[selector])
        print(f"      before only {sorted(before - now)[:6]}; now only {sorted(now - before)[:6]}")
    print(f"class-diff: {'FAIL' if failed else 'PASS'}")
    return int(bool(failed))


if __name__ == "__main__":
    sys.exit(main())
