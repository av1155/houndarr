"""Render the What's-new modal in-process with an image's own parser, filter and template.

Run inside the image, with no network:
    python whatsnew-render.py CHANGELOG|bundled LAST_SEEN RUNNING|image [--promote VERSION]

--promote renames the first "## [Unreleased]" heading to "## [VERSION] - <today>" in a copy,
so the next release's block renders before the bump. The modal HTML goes to stdout and the
summary to stderr; the last stderr line reads
    RESULT releases=<n> bullets=<n> li=<n> rendered_with_backslash=<n>
where rendered_with_backslash counts bullets whose rendered text, outside inline code, keeps a
backslash before ASCII punctuation: an escape the parser left. A backslash inside a code span,
or before a letter or a space (a Windows path, an escaped backslash so followed), is correct.
"""

import datetime
import re
import sys
from html import unescape
from html.parser import HTMLParser
from pathlib import Path

from houndarr import __version__
from houndarr.routes._templates import get_templates
from houndarr.routes.changelog import _range_label, _render_changelog_bullet
from houndarr.services import changelog as svc

BS = "\\"
CODE_SPAN = re.compile(r"<code\b[^>]*>.*?</code>", re.DOTALL)
TAG = re.compile(r"<[^>]*>")
LEFTOVER_ESCAPE = re.compile(r"\\[!-/:-@\[-`{-~]")


class _ListText(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.depth = 0
        self.code = 0
        self.items: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag == "li":
            self.depth += 1
            self.items.append("")
        elif tag == "code":
            self.code += 1
        if self.depth:
            self.items[-1] += " "

    def handle_endtag(self, tag: str) -> None:
        if tag == "li":
            self.depth -= 1
        elif tag == "code":
            self.code -= 1
        if self.depth:
            self.items[-1] += " "

    def handle_data(self, data: str) -> None:
        if self.depth and not self.code:
            self.items[-1] += data


def _promote(source: Path, version: str) -> Path:
    today = datetime.datetime.now(datetime.UTC).date().isoformat()
    text = source.read_text(encoding="utf-8")
    promoted, n = re.subn(
        r"^## \[Unreleased\]\s*$", f"## [{version}] - {today}", text, count=1, flags=re.M
    )
    if n != 1:
        sys.exit("whatsnew-render: no '## [Unreleased]' heading to promote")
    target = Path("/tmp/CHANGELOG.promoted.md")  # noqa: S108
    target.write_text(promoted, encoding="utf-8")
    return target


def main() -> int:
    args = sys.argv[1:]
    promote = None
    if "--promote" in args:
        i = args.index("--promote")
        promote = args[i + 1]
        del args[i : i + 2]
    changelog, last_seen, running = args
    err = sys.stderr
    if changelog != "bundled":
        path = Path(changelog)
        svc.CHANGELOG_PATH = _promote(path, promote) if promote else path
    svc._reset_changelog_cache()
    if running == "image":
        running = __version__

    releases = svc.releases_between(last_seen=last_seen, running=running)
    print(f"python={sys.version.split()[0]} image __version__={__version__}", file=err)
    print(f"CHANGELOG_PATH={svc.CHANGELOG_PATH} exists={svc.CHANGELOG_PATH.exists()}", file=err)
    shown = svc.should_show(last_seen=last_seen, running=running, disabled=False)
    print(f"should_show(last_seen={last_seen!r}, running={running!r})={shown}", file=err)
    print(f"releases_between -> {[r.version for r in releases]}", file=err)
    if not releases:
        print("RESULT releases=0 bullets=0 li=0 rendered_with_backslash=0", file=err)
        return 1

    html = (
        get_templates()
        .env.get_template("partials/changelog_modal.html")
        .render(
            releases=releases,
            newest=releases[0],
            older=releases[1:],
            range_label=_range_label(releases, manual=False, last_seen=last_seen),
            manual=False,
            base_path="",
        )
    )
    sys.stdout.write(html)

    bullets = 0
    rendered_bs = 0
    for rel in releases:
        raw = [b for s in rel.sections for b in s.bullets]
        bullets += len(raw)
        with_bs = [(b, str(_render_changelog_bullet(b))) for b in raw if BS in b]
        kept = [
            (b, r)
            for b, r in with_bs
            if LEFTOVER_ESCAPE.search(unescape(TAG.sub(" ", CODE_SPAN.sub(" ", r))))
        ]
        rendered_bs += len(kept)
        print(
            f"v{rel.version}: bullets={len(raw)} raw_with_backslash={len(with_bs)} "
            f"rendered_with_backslash={len(kept)}",
            file=err,
        )
        for b, r in kept:
            print(f"  RAW:      {b}", file=err)
            print(f"  RENDERED: {r}", file=err)

    parser = _ListText()
    parser.feed(html)
    texts = [re.sub(r"\s+", " ", t).strip() for t in parser.items]
    for t in texts:
        if found := LEFTOVER_ESCAPE.search(t):
            i = found.start()
            print(f"  LI TEXT: ...{t[max(0, i - 40) : i + 30]}...", file=err)
    print(
        f"RESULT releases={len(releases)} bullets={bullets} li={len(texts)} "
        f"rendered_with_backslash={rendered_bs}",
        file=err,
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
