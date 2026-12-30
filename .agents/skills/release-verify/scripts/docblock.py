"""Print one fenced code block of a documentation page, so a check runs what the page says.

    python docblock.py FILE HEADING [LANG [N]]    print the Nth (default 1) LANG block under HEADING
    python docblock.py FILE --list                list every block: line, language, heading

HEADING is the text of a Markdown heading or the value of a <TabItem>, matched whole. A block
belongs to the nearest heading, tab or <summary> above it. Without LANG any language counts.
Indented fences are dedented.
Exit: 0, 1 when the page has no such block, so a moved or renamed example fails the check, 2 bad
usage or no such page, so a mistyped path can't pass for a missing block.

proxies-config.py and sso-visit.py import blocks(), which gives each block as a dict: line, lang,
heading and body.
"""

import re
import sys
import textwrap
from pathlib import Path


def blocks(text: str) -> list[dict[str, str]]:
    found: list[dict[str, str]] = []
    section = closing = ""
    fence: dict[str, str] | None = None
    lines: list[str] = []
    for number, line in enumerate(text.splitlines(), start=1):
        mark = re.match(r"^\s*(`{3,}|~{3,})\s*([\w-]*)", line)
        if fence is not None:
            if mark and mark.group(1).startswith(closing) and not mark.group(2):
                found.append(fence | {"body": textwrap.dedent("\n".join(lines)) + "\n"})
                fence = None
            else:
                lines.append(line)
            continue
        if mark:
            fence = {"line": str(number), "lang": mark.group(2), "heading": section}
            closing, lines = mark.group(1), []
            continue
        for pattern in (
            r"^#{1,6}\s+(.*?)\s*(?:\{#[\w-]+\})?\s*$",
            r'<TabItem\s+value="([^"]+)"',
            r"<summary>(.*?)</summary>",
        ):
            title = re.search(pattern, line)
            if title:
                section = re.sub(r"</?\w+>", "", title.group(1))
                break
    return found


def main() -> int:
    if len(sys.argv) < 3:
        print(__doc__, file=sys.stderr)
        return 2
    page, heading = Path(sys.argv[1]), sys.argv[2]
    if not page.is_file():
        print(f"docblock: no page {page}", file=sys.stderr)
        return 2
    every = blocks(page.read_text(encoding="utf-8"))
    if heading == "--list":
        for block in every:
            print(f"{block['line']}\t{block['lang'] or '-'}\t{block['heading']}")
        return 0
    lang = sys.argv[3] if len(sys.argv) > 3 else ""
    number = int(sys.argv[4]) if len(sys.argv) > 4 else 1
    hits = [b for b in every if b["heading"] == heading and (not lang or b["lang"] == lang)]
    if len(hits) < number:
        print(
            f"docblock: {page} has {len(hits)} matching block(s) under {heading!r}",
            file=sys.stderr,
        )
        return 1
    sys.stdout.write(hits[number - 1]["body"])
    return 0


if __name__ == "__main__":
    sys.exit(main())
