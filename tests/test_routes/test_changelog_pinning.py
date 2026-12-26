"""Pin the changelog route helper functions: bullet renderer and safe URLs.

The ``_render_changelog_bullet`` Jinja filter and ``_is_safe_url``
helper in ``routes/changelog.py`` implement a small, hand-rolled
markdown vocabulary (inline code, bold, ``[text](url)`` links,
``(#issue)`` refs).  They are the only place in the codebase where
user-authored changelog text turns into raw HTML, so they sit on a
trust boundary.

These pinning tests lock the exact output shape and the URL-scheme
allowlist so any edit to the helpers cannot silently change the
rendered HTML or widen the scheme surface.
"""

from __future__ import annotations

import pytest

from houndarr.routes.changelog import (
    _empty_slot_response,
    _is_safe_url,
    _range_label,
    _render_changelog_bullet,
)

pytestmark = pytest.mark.pinning


# _is_safe_url allowlist


class TestIsSafeUrl:
    """Pin the scheme allowlist and the schemeless path."""

    @pytest.mark.parametrize(
        "url",
        [
            "http://example.com",
            "https://example.com",
            "HTTPS://EXAMPLE.COM",  # case-insensitive
            "mailto:user@example.com",
            "/relative/path",
            "#fragment-only",
        ],
    )
    def test_allowed_schemes_accepted(self, url: str) -> None:
        assert _is_safe_url(url) is True

    @pytest.mark.parametrize(
        "url",
        [
            "javascript:alert(1)",
            "JAVASCRIPT:alert(1)",
            "data:text/html,<script>",
            "vbscript:msgbox(1)",
            "file:///etc/passwd",
        ],
    )
    def test_hostile_schemes_rejected(self, url: str) -> None:
        assert _is_safe_url(url) is False

    def test_schemeless_relative_path_accepted(self) -> None:
        """A path without a colon has no scheme and is always safe."""
        assert _is_safe_url("some/relative/path") is True

    def test_schemeless_with_slash_before_colon_accepted(self) -> None:
        """If the first slash precedes the first colon, the colon is not a scheme delimiter.

        This handles the case where a relative URL happens to contain a colon
        in a later path segment (e.g. ``/page?title=foo:bar``).
        """
        assert _is_safe_url("/page?x=y:z") is True

    def test_whitespace_stripped_before_check(self) -> None:
        """Leading whitespace does not bypass the scheme allowlist."""
        assert _is_safe_url("   javascript:evil") is False
        assert _is_safe_url("   https://ok.example") is True


# _render_changelog_bullet output shape


class TestRenderChangelogBullet:
    """Pin the exact HTML emitted for each markdown vocabulary pattern."""

    def test_plain_text_is_escaped(self) -> None:
        """Ambient ``<`` and ``>`` are HTML-escaped."""
        out = str(_render_changelog_bullet("a < b & c > d"))
        assert "&lt;" in out
        assert "&gt;" in out
        assert "&amp;" in out
        assert "<script" not in out.lower()

    def test_inline_code_wrapped_in_code_tag(self) -> None:
        """Backtick-quoted text becomes ``<code class="text-brand-300">``."""
        out = str(_render_changelog_bullet("Use `ruff check` before commit."))
        assert '<code class="text-brand-300">ruff check</code>' in out

    def test_bold_wrapped_in_strong_tag(self) -> None:
        """Double-asterisk text becomes ``<strong>``."""
        out = str(_render_changelog_bullet("This is **bold** text."))
        assert "<strong>bold</strong>" in out

    def test_link_emits_anchor_with_safety_attrs(self) -> None:
        """``[text](url)`` with a safe URL becomes a hardened anchor."""
        out = str(_render_changelog_bullet("See [the docs](https://example.com/docs)."))
        assert 'href="https://example.com/docs"' in out
        assert 'target="_blank"' in out
        assert 'rel="noopener noreferrer"' in out
        assert ">the docs</a>" in out

    def test_link_with_unsafe_url_falls_back_to_raw_text(self) -> None:
        """A ``[text](javascript:...)`` link renders as the original markdown, not an anchor."""
        out = str(_render_changelog_bullet("Click [here](javascript:alert(1)) now."))
        assert "<a " not in out
        assert "javascript:alert(1)" in out
        assert "[here](" in out

    def test_issue_ref_wrapped_in_github_link(self) -> None:
        """``(#123)`` becomes a link to the GitHub issue tracker."""
        out = str(_render_changelog_bullet("Fixed the bug (#42)."))
        assert "av1155/houndarr/issues/42" in out
        assert ">#42</a>" in out
        assert 'rel="noopener noreferrer"' in out

    def test_links_with_nested_parentheses_render(self) -> None:
        """Wikipedia-style links with balanced inner parens render correctly."""
        out = str(_render_changelog_bullet("See [Bar](https://en.wikipedia.org/wiki/Foo_(bar))."))
        assert 'href="https://en.wikipedia.org/wiki/Foo_(bar)"' in out
        assert ">Bar</a>" in out

    def test_multiple_patterns_combine(self) -> None:
        """``**bold** with `code` and [link](url)`` all render in the same bullet."""
        raw = "**warning** use `ruff` per [docs](https://example.com) (#1)."
        out = str(_render_changelog_bullet(raw))
        assert "<strong>warning</strong>" in out
        assert '<code class="text-brand-300">ruff</code>' in out
        assert 'href="https://example.com"' in out
        assert ">docs</a>" in out
        assert "issues/1" in out


_LINK_ATTRS = (
    ' target="_blank" rel="noopener noreferrer" '
    'class="text-brand-300 hover:text-brand-200 underline underline-offset-2"'
)


def _ref(number: int) -> str:
    return (
        f'<a href="https://github.com/av1155/houndarr/issues/{number}"{_LINK_ATTRS}>#{number}</a>'
    )


class TestRenderChangelogBulletIssueRefs:
    """Pin which issue references link: each one in a group, none in code or a link."""

    @pytest.mark.parametrize(
        ("raw", "expected"),
        [
            pytest.param("x. (#852)", f"x. ({_ref(852)})", id="single"),
            pytest.param("(#918) (#956)", f"({_ref(918)}) ({_ref(956)})", id="adjacent"),
            pytest.param("x. (#918, #956)", f"x. ({_ref(918)}, {_ref(956)})", id="group-of-two"),
            pytest.param("(#1, #2, #3)", f"({_ref(1)}, {_ref(2)}, {_ref(3)})", id="group-of-three"),
            pytest.param(
                "**(#1, #2)**", f"<strong>({_ref(1)}, {_ref(2)})</strong>", id="group-in-bold"
            ),
            pytest.param(
                "`a` (#1, #2) `b`",
                f'<code class="text-brand-300">a</code> ({_ref(1)}, {_ref(2)}) '
                '<code class="text-brand-300">b</code>',
                id="group-between-code",
            ),
            pytest.param(
                "`(#1)` `(#1, #2)`",
                '<code class="text-brand-300">(#1)</code> '
                '<code class="text-brand-300">(#1, #2)</code>',
                id="in-code",
            ),
            pytest.param(
                "[a (#1)](u) [b (#1, #2)](u)",
                f'<a href="u"{_LINK_ATTRS}>a (#1)</a> <a href="u"{_LINK_ATTRS}>b (#1, #2)</a>',
                id="in-link-text",
            ),
            pytest.param(
                "[a](https://e.com/b(#1))",
                f'<a href="https://e.com/b(#1)"{_LINK_ATTRS}>a</a>',
                id="in-link-url",
            ),
            pytest.param(r"(\#1, #2)", "(#1, #2)", id="escaped-in-group"),
            pytest.param("PKCS#7", "PKCS#7", id="hash-in-a-word"),
            pytest.param("(see #1, #2)", "(see #1, #2)", id="other-text-in-parentheses"),
            pytest.param("(#1, #2", "(#1, #2", id="unclosed-group"),
            pytest.param("(#1 #2)", "(#1 #2)", id="group-without-comma"),
        ],
    )
    def test_issue_refs_render(self, raw: str, expected: str) -> None:
        assert str(_render_changelog_bullet(raw)) == expected


class TestRenderChangelogBulletEscapes:
    """Pin Markdown backslash escapes: the character stays, the backslash goes."""

    @pytest.mark.parametrize(
        ("raw", "expected"),
        [
            pytest.param(r"\*arr", "*arr", id="escaped-star"),
            pytest.param(r"\*\*x\*\*", "**x**", id="escaped-bold-delimiters"),
            pytest.param(r"\`x\`", "`x`", id="escaped-backticks"),
            pytest.param(r"\[x\](u)", "[x](u)", id="escaped-link-brackets"),
            pytest.param(r"\(#13)", "(#13)", id="escaped-issue-ref"),
            pytest.param(r"**bold \* star**", "<strong>bold * star</strong>", id="star-in-bold"),
            pytest.param(r"[a\]b](u)", f'<a href="u"{_LINK_ATTRS}>a]b</a>', id="bracket-in-link"),
            pytest.param(
                r"[x](https://e.com/a\_b)",
                f'<a href="https://e.com/a_b"{_LINK_ATTRS}>x</a>',
                id="escape-in-url",
            ),
            pytest.param(r"\<b\>", "&lt;b&gt;", id="escaped-angle-brackets"),
            pytest.param(r"a \& b", "a &amp; b", id="escaped-ampersand"),
            pytest.param("\\\\", "\\", id="escaped-backslash"),
            pytest.param(
                r"a\\`b`", 'a\\<code class="text-brand-300">b</code>', id="backslash-then-code"
            ),
            pytest.param(
                r"`a\*b`", '<code class="text-brand-300">a\\*b</code>', id="literal-in-code"
            ),
            pytest.param(r"\a", "\\a", id="backslash-before-letter"),
            pytest.param("end\\", "end\\", id="trailing-backslash"),
            pytest.param(
                "`<b>`", '<code class="text-brand-300">&lt;b&gt;</code>', id="html-in-code"
            ),
            pytest.param(
                "<b> `c`",
                '&lt;b&gt; <code class="text-brand-300">c</code>',
                id="html-before-code",
            ),
            pytest.param(r"<b> \*", "&lt;b&gt; *", id="html-before-escape"),
            pytest.param(
                r"[x](/a\"b)", f'<a href="/a&quot;b"{_LINK_ATTRS}>x</a>', id="escaped-quote-in-url"
            ),
            pytest.param(
                '[x](/a"b)', f'<a href="/a&quot;b"{_LINK_ATTRS}>x</a>', id="raw-quote-in-url"
            ),
            pytest.param(
                '[x](/a"b) \\*',
                f'<a href="/a&quot;b"{_LINK_ATTRS}>x</a> *',
                id="raw-quote-before-escape",
            ),
        ],
    )
    def test_escape_renders(self, raw: str, expected: str) -> None:
        assert str(_render_changelog_bullet(raw)) == expected


# _range_label


class TestRangeLabel:
    """Pin the modal subtitle logic."""

    def test_manual_open_returns_empty(self) -> None:
        """A manual open always suppresses the subtitle."""
        # Stub releases: list shape is enough, content is not inspected.
        releases = [object(), object()]  # two entries
        assert _range_label(releases, manual=True, last_seen="1.0.0") == ""  # type: ignore[arg-type]

    def test_single_release_suppresses_label(self) -> None:
        """If only one release is shown, the subtitle adds no information."""
        releases = [object()]
        assert _range_label(releases, manual=False, last_seen="1.0.0") == ""  # type: ignore[arg-type]

    def test_auto_open_with_last_seen_uses_since(self) -> None:
        """Auto-open with two+ releases and a last_seen value renders ``Since v<ver>``."""
        releases = [object(), object()]
        assert _range_label(releases, manual=False, last_seen="1.0.0") == "Since v1.0.0"  # type: ignore[arg-type]

    def test_auto_open_without_last_seen_empty(self) -> None:
        """Auto-open with no last_seen still renders empty (first-ever popup)."""
        releases = [object(), object()]
        assert _range_label(releases, manual=False, last_seen=None) == ""  # type: ignore[arg-type]


# _empty_slot_response shape


class TestEmptySlotResponse:
    """Pin the placeholder used when the popup decides not to render."""

    def test_returns_200(self) -> None:
        resp = _empty_slot_response()
        assert resp.status_code == 200

    def test_body_is_single_div_with_aria_hidden(self) -> None:
        resp = _empty_slot_response()
        body = bytes(resp.body).decode("utf-8")
        assert body == '<div id="changelog-slot" aria-hidden="true"></div>'
