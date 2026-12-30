"""List the texts on Houndarr's pages that use a word from the code, such as "pass" or "endpoint".

    python code-words.py SOURCE

SOURCE is a checkout or an unpacked src/ parent: the worktree for the release, and for the
control the previous wording:
    mkdir -p "$RV_TMP/words-old" && git archive v1.14.0 src | tar -x -C "$RV_TMP/words-old"
Reads every template and every script of the app, comments left out, so it also reaches the
texts a page shows only in a rare state. The app's tests read the instance form and the help
page alone.

Prints each text with its file, and a last line code-words: PASS|FAIL. v1.14.0 must end in FAIL.
Exit: 0 PASS (no such text), 1 FAIL, 2 bad arguments.
"""

import html
import re
import sys
from pathlib import Path

TERMS = re.compile(
    r"\b(pass|passes|dispatch\w*|commands?|endpoints?|budgets?|backlogs?|offsets?|clamp\w*"
    r"|snapshots?|cadence|payloads?|supervisor|\w+Search)\b",
    re.IGNORECASE,
)
# "Hourly budget" is the name of the dashboard's bar; the other text is an exception's, never shown.
ALLOWED = {"Hourly budget", "Copy command failed"}
SHOWN_ATTRIBUTES = re.compile(r'\b(?:title|aria-label|placeholder|data-tip)="([^"]*)"')


def pieces(markup: str) -> list[str]:
    """Return the texts between tags, and the attributes a browser shows."""
    shown = SHOWN_ATTRIBUTES.findall(markup)
    texts = re.split(r"<[^>]*>", markup)
    return [" ".join(html.unescape(t).split()) for t in (*texts, *shown)]


def template_texts(source: str) -> list[str]:
    source = re.sub(r"\{#.*?#\}|<!--.*?-->|<(script|style)\b.*?</\1>", "", source, flags=re.DOTALL)
    return pieces(re.sub(r"\{%.*?%\}|\{\{.*?\}\}", " ", source, flags=re.DOTALL))


def script_texts(source: str) -> list[str]:
    lines = [x for x in source.splitlines() if not x.strip().startswith(("//", "*", "/*"))]
    code = "\n".join(lines)
    # A literal without a blank is a name, a selector or a class.
    literals = re.findall(r"'([^'\n]* [^'\n]*)'|\"([^\"\n]* [^\"\n]*)\"", code)
    markup = re.findall(r">([^<>;=()&|`]*[A-Za-z][^<>;=()&|`]*)</", code)
    texts = [text for literal in literals for text in pieces("".join(literal))]
    return texts + [" ".join(text.split()) for text in markup]


def main() -> int:
    root = Path(sys.argv[1]) / "src" / "houndarr" if len(sys.argv) == 2 else None
    if root is None or not root.is_dir():
        print(__doc__, file=sys.stderr)
        return 2
    texts = [(f, template_texts(f.read_text())) for f in (root / "templates").rglob("*.html")]
    scripts = [f for f in (root / "static" / "js").glob("*.js") if "htmx" not in f.name]
    texts += [(f, script_texts(f.read_text())) for f in scripts]
    found = sorted(
        {
            f"{file.relative_to(root)}: {text[:160]}"
            for file, shown in texts
            for text in shown
            if TERMS.search(text) and text not in ALLOWED
        }
    )
    for line in found:
        print(line)
    read = sum(len(shown) for _, shown in texts)
    print(f"code-words: {'FAIL' if found else 'PASS'} ({len(found)} of {read} texts)")
    return 1 if found else 0


if __name__ == "__main__":
    sys.exit(main())
