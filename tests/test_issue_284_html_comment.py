"""Issue #284: HTML comments are markup and must survive byte-identical.

``<!-- ... -->`` was not a shield family: an inline comment inside a
paragraph reached the LLM as prose, and the en→zh punctuation pass rewrote
every comment, turning ``<!-- chapter: c1.xhtml -->`` into
``<！-- chapter： c1。xhtml -->``. The MD token rebuild also glued adjacent
comments together and dropped the blank lines around them.
"""
from __future__ import annotations

import importlib
import os
from types import SimpleNamespace

os.environ.setdefault("OMNI_TEST_FAKE_LLM", "1")

import pytest

from ol_md.extractor import extract_and_shield_md_units
from ol_md.shield import (
    _key_to_marker,
    is_untranslatable_markup,
    shield_markdown,
    unshield_markdown,
)
from ol_post.punctuation import normalize

COMMENT = "<!-- a: b.c -->"


class TestShieldHTMLComment:
    def test_comment_is_shielded_and_restored_verbatim(self):
        shielded, shield_map = shield_markdown(COMMENT)

        assert shielded == "[OL:HTMLC:0000]"
        assert shield_map == {"html_comment_0000": COMMENT}
        assert unshield_markdown(shielded, shield_map) == COMMENT

    def test_inline_comment_inside_prose_roundtrips(self):
        text = "A paragraph <!-- note: x.y --> more."
        shielded, shield_map = shield_markdown(text)

        assert "<!--" not in shielded
        assert "[OL:HTMLC:0000]" in shielded
        assert unshield_markdown(shielded, shield_map) == text

    def test_key_to_marker_uses_htmlc_type(self):
        assert _key_to_marker("html_comment_0007") == "[OL:HTMLC:0007]"

    def test_comment_only_content_is_untranslatable_markup(self):
        # Both the raw comment and its shielded form must stay out of the
        # translation queue (#282 interaction).
        assert is_untranslatable_markup(COMMENT) is True
        assert is_untranslatable_markup("[OL:HTMLC:0000]") is True

    def test_extractor_shields_inline_comment(self):
        (unit,) = extract_and_shield_md_units("Hello <!-- note: a.b --> world.")

        assert "<!--" not in unit.source_text
        assert "[OL:HTMLC:0000]" in unit.source_text
        assert unit.shield_map["html_comment_0000"] == "<!-- note: a.b -->"


class TestPunctuationKeepsComments:
    @pytest.mark.parametrize("target", ["zh", "ja"])
    def test_comment_punctuation_is_not_fullwidth(self, target):
        text = f"Hello, world. {COMMENT} Done."
        out = normalize(text, "en", target)

        assert COMMENT in out
        assert "Hello， world。" in out or "Hello、 world。" in out

    def test_multiline_comment_is_preserved(self):
        text = "<!--\nchapter: c1.xhtml\nTODO: fix\n-->"
        assert normalize(text, "en", "zh") == text


class TestFullChain:
    @pytest.mark.asyncio
    async def test_translate_md_async_keeps_comments_and_blank_lines(
        self, tmp_path, monkeypatch,
    ):
        tmd = importlib.import_module("cli.translate_md")
        from ol_pool import fake as fake_mod

        async def _translate(self, source, *args, **kwargs):
            if is_untranslatable_markup(source):
                return source
            return f"[zh] {source}"

        monkeypatch.setattr(fake_mod._FakeModelPool, "translate", _translate)
        monkeypatch.setattr(
            tmd, "resolve_config_path", lambda cfg: tmp_path / "c.yaml",
        )
        monkeypatch.setattr(
            "ol_config.loader.load_config",
            lambda cfg: (
                SimpleNamespace(
                    source_lang="en", target_lang="zh", max_md_concurrent=4,
                    enable_lqa=False, max_input_size_mb=50,
                ),
                {},
            ),
        )

        md = (
            "# Title\n\n"
            "Hello world.\n\n"
            "<!-- chapter: c1.xhtml -->\n\n"
            "<!-- TODO: fix -->\n\n"
            "A paragraph.\n"
        )
        src = tmp_path / "in.md"
        src.write_text(md, encoding="utf-8")
        out = tmp_path / "out"
        out.mkdir()

        result = await tmd._translate_md_async(src, out, None, "en", "zh")

        assert result.untranslated_units == 0
        text = (out / "in.md").read_text(encoding="utf-8")
        assert "<!-- chapter: c1.xhtml -->" in text
        assert "<!-- TODO: fix -->" in text
        assert "<！--" not in text
        assert "chapter：" not in text
        # Each comment stays its own block, separated from its neighbours.
        assert "<!-- chapter: c1.xhtml -->\n\n<!-- TODO: fix -->" in text
        assert "<!-- TODO: fix -->\n\n[zh] A paragraph。" in text
