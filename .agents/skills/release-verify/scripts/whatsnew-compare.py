"""Compare the What's-new modal's bullets, as a browser read them, with a CHANGELOG block.

    python whatsnew-compare.py CHANGELOG VERSION TEXTS_JSON [--block Unreleased]

CHANGELOG is a CHANGELOG.md path. The expected bullets come from its "## [VERSION] - " block,
or with --block Unreleased from its "## [Unreleased]" block, read the way the app's parser
reads a block (a "### " heading opens a section, "- " opens a bullet, an indented line continues
it, "---" or the next "## [" ends the block). TEXTS_JSON is whatsnew-texts.js's result after
`jq -r .`.

Pass rule: the modal shows release VERSION alone, the block's section headings in order with the
same bullet counts, and every bullet as GitHub renders the line: code, bold and link markup
removed and backslash escapes resolved outside code spans, with issue refs and links as <a>, code
spans as <code>, bold as <strong> and no other tag.

Prints one PASS or FAIL line per rule, then the differing bullets, then a last line
    whatsnew-compare: PASS|FAIL
Exit: 0 PASS; 1 FAIL; 3 FAIL where the only difference is backslash escapes shown as written in
the file; 2 bad input.
"""

import argparse
import json
import re
import sys
from dataclasses import dataclass, field
from itertools import zip_longest
from pathlib import Path
from typing import Any

ISSUES_URL = "https://github.com/av1155/houndarr/issues/"
# Markup rules copy routes/changelog.py's renderer; read any difference against that file.
CODE = re.compile(r"`([^`]+)`")
BOLD = re.compile(r"\*\*([^*]+)\*\*")
LINK = re.compile(r"\[([^\]]+)\]\(((?:[^()]|\([^)]*\))+)\)")
ISSUES = re.compile(r"\(#\d+(?:, #\d+)*\)")
SAFE_PREFIXES = ("http://", "https://", "mailto:", "/", "#")
CODE_OR_ESCAPE = re.compile(r"`[^`]+`|\\([!-/:-@\[-`{-~])")
SECTION = re.compile(r"^### (\S.*\S|\S)\s*$")
BULLET = re.compile(r"^- (.+)$")
TERMINATOR = re.compile(r"^---\s*$")
PRIVATE = 0xE000
SHOW = 25


@dataclass
class Section:
    heading: str
    bullets: list[str] = field(default_factory=list)


@dataclass
class Block:
    sections: list[Section]
    dash_lines: int
    orphans: int

    @property
    def bullets(self) -> int:
        return sum(len(s.bullets) for s in self.sections)


@dataclass
class Judge:
    failed: list[str] = field(default_factory=list)

    def rule(self, name: str, ok: bool, detail: str) -> None:
        print(f"{'PASS' if ok else 'FAIL'}  {name}: {detail}")
        if not ok:
            self.failed.append(name)


def read_block(path: Path, block: str) -> Block | None:
    """Parse one block of CHANGELOG.md, or return None when its heading is missing."""
    lines = path.read_text(encoding="utf-8").splitlines()
    unreleased = block == "Unreleased"
    start = None
    for i, raw in enumerate(lines):
        line = raw.rstrip()
        if (unreleased and line == "## [Unreleased]") or (
            not unreleased and line.startswith(f"## [{block}] - ")
        ):
            start = i + 1
            break
    if start is None:
        return None
    sections: list[Section] = []
    dash_lines = 0
    orphans = 0
    for raw in lines[start:]:
        line = raw.rstrip()
        if TERMINATOR.match(line) or line.startswith("## ["):
            break
        heading = SECTION.match(line)
        if heading:
            sections.append(Section(heading.group(1)))
            continue
        bullet = BULLET.match(line)
        if bullet:
            dash_lines += 1
            if sections:
                sections[-1].bullets.append(bullet.group(1))
            else:
                orphans += 1
            continue
        if sections and sections[-1].bullets and line.startswith("  "):
            sections[-1].bullets[-1] += " " + line.strip()
    return Block(sections, dash_lines, orphans)


def _safe(url: str) -> bool:
    low = url.strip().lower()
    if low.startswith(SAFE_PREFIXES):
        return True
    colon = low.find(":")
    if colon == -1:
        return True
    slash = low.find("/")
    return slash != -1 and slash < colon


def _norm(text: str) -> str:
    return " ".join(text.split())


def _strip(md: str) -> str:
    text = CODE.sub(r"\1", md)
    text = BOLD.sub(r"\1", text)
    text = LINK.sub(lambda m: m.group(1) if _safe(m.group(2)) else m.group(0), text)
    return _norm(text)


def as_written(md: str) -> str:
    """Text of the bullet with markup removed and backslash escapes kept."""
    return _strip(md)


def _hide_escapes(md: str) -> str:
    """Swap escaped punctuation outside code spans for characters no markup rule matches."""
    return CODE_OR_ESCAPE.sub(
        lambda m: chr(PRIVATE + ord(m.group(1))) if m.group(1) else m.group(0), md
    )


def as_github(md: str) -> str:
    """Text GitHub shows: escaped punctuation is literal and never markup, outside code spans."""
    return "".join(
        chr(ord(c) - PRIVATE) if PRIVATE <= ord(c) < PRIVATE + 128 else c
        for c in _strip(_hide_escapes(md))
    )


def expected_links(md: str) -> list[list[str]]:
    links = [[_strip(text), url] for text, url in LINK.findall(md) if _safe(url)]
    # "_" keeps the text on either side of a code span or link apart.
    text = CODE.sub("_", _hide_escapes(md))
    text = LINK.sub(lambda m: "_" if _safe(m.group(2)) else m.group(0), text)
    refs = " ".join(ISSUES.findall(text))
    issues = [[f"#{n}", f"{ISSUES_URL}{n}"] for n in re.findall(r"\d+", refs)]
    return sorted(links + issues)


def expected_codes(md: str) -> list[str]:
    return [_norm(code) for code in CODE.findall(md)]


def expected_strongs(md: str) -> list[str]:
    return [_strip(bold) for bold in BOLD.findall(CODE.sub(r"\1", md))]


def _window(shown: str, want: str, width: int = 40) -> tuple[str, str]:
    pairs = zip(shown, want, strict=False)
    i = next((k for k, (a, b) in enumerate(pairs) if a != b), min(len(shown), len(want)))
    lo = max(0, i - width)
    return shown[lo : i + width], want[lo : i + width]


def _print_capped(lines: list[str]) -> None:
    for line in lines[:SHOW]:
        print(f"      {line}")
    if len(lines) > SHOW:
        print(f"      ... {len(lines) - SHOW} more")


def _load(path: Path) -> dict[str, Any] | None:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(data, str):
            data = json.loads(data)
    except (OSError, ValueError) as exc:
        print(f"whatsnew-compare: cannot read {path}: {exc}", file=sys.stderr)
        return None
    if not isinstance(data, dict):
        print(f"whatsnew-compare: {path} holds no JSON object", file=sys.stderr)
        return None
    return data


def main() -> int:
    parser = argparse.ArgumentParser(description="Compare the modal's bullets with CHANGELOG.")
    parser.add_argument("changelog", type=Path)
    parser.add_argument("version")
    parser.add_argument("texts", type=Path)
    parser.add_argument("--block", help="Unreleased to read the [Unreleased] block")
    args = parser.parse_args()

    label = args.block or args.version
    try:
        block = read_block(args.changelog, label)
    except OSError as exc:
        print(f"whatsnew-compare: cannot read {args.changelog}: {exc}", file=sys.stderr)
        return 2
    if block is None:
        print(f"whatsnew-compare: no [{label}] block in {args.changelog}", file=sys.stderr)
        return 2
    data = _load(args.texts)
    if data is None:
        return 2

    judge = Judge()
    judge.rule(
        "block",
        block.bullets > 0 and block.dash_lines == block.bullets and block.orphans == 0,
        f"[{label}] of {args.changelog}: {len(block.sections)} sections, {block.bullets} "
        f"bullets, {block.dash_lines} '- ' lines, {block.orphans} outside a section",
    )
    if not data.get("modal"):
        judge.rule("modal", False, "no #changelog-modal in the page")
        print("whatsnew-compare: FAIL")
        return 1

    releases = data.get("releases", [])
    heading = data.get("heading")
    judge.rule(
        "release",
        releases == [args.version] and heading == f"v{args.version}",
        f"releases {releases}, heading {heading!r}, want only {args.version}",
    )

    shown_sections: list[dict[str, Any]] = data.get("sections", [])
    section_diffs = []
    for i, (want, got) in enumerate(zip_longest(block.sections, shown_sections)):
        want_h = want.heading if want else None
        got_h = got.get("h") if got else None
        want_n = len(want.bullets) if want else 0
        got_n = len(got.get("items", [])) if got else 0
        if want_h != got_h or want_n != got_n:
            section_diffs.append(
                f"section {i + 1}: block {want_h!r} x{want_n}, modal {got_h!r} x{got_n}"
            )
    judge.rule(
        "sections",
        not section_diffs,
        f"{len(block.sections)} in the block, {len(shown_sections)} in the modal",
    )
    _print_capped(section_diffs)
    judge.rule(
        "li-total",
        data.get("liTotal") == block.bullets,
        f"{data.get('liTotal')} <li> in the modal, {block.bullets} bullets in the block",
    )

    escaped: list[str] = []
    changed: list[str] = []
    link_diffs: list[str] = []
    markup_diffs: list[str] = []
    matched = 0
    for want, got in zip(block.sections, shown_sections, strict=False):
        for i, (md, item) in enumerate(zip_longest(want.bullets, got.get("items", []))):
            where = f"{want.heading} {i + 1}"
            if md is None or item is None:
                changed.append(f"{where}: {'extra <li> in the modal' if md is None else 'missing'}")
                continue
            shown = _norm(item.get("text", ""))
            github = as_github(md)
            if shown == github:
                matched += 1
            elif shown == as_written(md):
                a, b = _window(shown, github)
                escaped.append(f"{where}: shown [{a}] / GitHub [{b}]")
            else:
                a, b = _window(shown, github)
                changed.append(f"{where}: shown [{a}] / GitHub [{b}]")
            links = sorted(item.get("links", []))
            if links != expected_links(md):
                link_diffs.append(f"{where}: modal {links} / block {expected_links(md)}")
            codes = [_norm(c) for c in item.get("codes", [])]
            strongs = item.get("strongs", [])
            tags = item.get("tags", [])
            if codes != expected_codes(md) or strongs != expected_strongs(md) or tags:
                markup_diffs.append(
                    f"{where}: code {len(codes)}/{len(expected_codes(md))}, "
                    f"bold {len(strongs)}/{len(expected_strongs(md))}, other tags {tags}"
                )

    judge.rule(
        "text",
        not escaped and not changed,
        f"{matched} of {block.bullets} bullets read as GitHub renders them; {len(escaped)} show "
        f"backslash escapes as written; {len(changed)} lost, extra or changed",
    )
    _print_capped(
        [f"escape   {line}" for line in escaped] + [f"changed  {line}" for line in changed]
    )
    n_links = sum(len(expected_links(md)) for s in block.sections for md in s.bullets)
    judge.rule("links", not link_diffs, f"{n_links} expected; {len(link_diffs)} bullets differ")
    _print_capped(link_diffs)
    judge.rule("markup", not markup_diffs, f"{len(markup_diffs)} bullets differ in code or bold")
    _print_capped(markup_diffs)

    if not judge.failed:
        print("whatsnew-compare: PASS")
        return 0
    if judge.failed == ["text"] and not changed:
        print("whatsnew-compare: FAIL (backslash escapes only)")
        return 3
    print(f"whatsnew-compare: FAIL ({', '.join(judge.failed)})")
    return 1


if __name__ == "__main__":
    sys.exit(main())
