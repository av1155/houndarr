"""Invariant: every color class Python or JavaScript sets reaches the image's CSS.

The Dockerfile's css-build stage copies only ``static/css/`` and
``templates/``, so Tailwind compiles ``app.built.css`` from those alone.  A
class that only Python or JavaScript writes is left out of the image unless
input.css safelists it with ``@source inline``.  A local build scans the whole
checkout, so the gap never shows in development (#939).

Color utilities with a shade are the classes code picks at run time, such as
a success or error tone, so the scan covers that family.
"""

from __future__ import annotations

import ast
import re
from pathlib import Path

import pytest

_PACKAGE = Path(__file__).resolve().parents[2] / "src" / "houndarr"
_INPUT_CSS = _PACKAGE / "static" / "css" / "input.css"

# A class token ends at anything that cannot continue a Tailwind class.
_BEFORE = r"(?<![\w:/\[-])"
_AFTER = r"(?![\w/\]-])"
_COLOR_CLASS = re.compile(
    _BEFORE + r"("
    r"(?:[a-z0-9-]+:)*"
    r"(?:text|bg|border(?:-[trblxyse])?|ring(?:-offset)?|fill|stroke|from|via|to|outline"
    r"|divide|decoration|accent|caret|placeholder|shadow)"
    r"-[a-z]+-(?:50|[1-9]00|950)(?:/\d{1,3})?"
    r")" + _AFTER
)
_INLINE_SOURCE = re.compile(r'@source\s+inline\("([^"]+)"\)')


def _python_strings(path: Path) -> list[str]:
    tree = ast.parse(path.read_text(), filename=str(path))
    return [
        node.value
        for node in ast.walk(tree)
        if isinstance(node, ast.Constant) and isinstance(node.value, str)
    ]


@pytest.fixture(scope="module")
def classes_in_code() -> dict[str, set[str]]:
    """Map each color class in Python string literals and JS sources to its files."""
    found: dict[str, set[str]] = {}
    sources: list[tuple[Path, list[str]]] = [
        (path, _python_strings(path)) for path in sorted(_PACKAGE.rglob("*.py"))
    ]
    sources += [
        (path, [path.read_text()])
        for path in sorted((_PACKAGE / "static" / "js").glob("*.js"))
        if not path.name.endswith(".min.js")
    ]
    for path, texts in sources:
        for text in texts:
            for match in _COLOR_CLASS.finditer(text):
                found.setdefault(match.group(1), set()).add(str(path.relative_to(_PACKAGE)))
    return found


@pytest.fixture(scope="module")
def templates() -> str:
    return "\n".join(path.read_text() for path in sorted((_PACKAGE / "templates").rglob("*.html")))


@pytest.fixture(scope="module")
def safelist() -> set[str]:
    return set(_INLINE_SOURCE.findall(_INPUT_CSS.read_text()))


def _scanned_by_the_image_build(css_class: str, templates: str, safelist: set[str]) -> bool:
    if css_class in safelist:
        return True
    return re.search(_BEFORE + re.escape(css_class) + _AFTER, templates) is not None


def test_the_scan_finds_the_connection_status_colors(
    classes_in_code: dict[str, set[str]],
) -> None:
    """Guards the scan itself: a regex that matched nothing would pass the gate below."""
    assert "routes/settings/_helpers.py" in classes_in_code["text-green-400"]
    assert "static/js/settings.js" in classes_in_code["text-red-400"]


def test_every_color_class_set_in_code_reaches_the_image_css(
    classes_in_code: dict[str, set[str]], templates: str, safelist: set[str]
) -> None:
    missing = {
        css_class: sorted(files)
        for css_class, files in classes_in_code.items()
        if not _scanned_by_the_image_build(css_class, templates, safelist)
    }
    assert not missing, (
        "These classes appear in no template, so the Docker CSS build leaves them out; "
        f'add each to input.css as @source inline("..."): {missing}'
    )
