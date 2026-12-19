"""OL#299: the FAKE_LLM echo must not rewrite shield-placeholder lines.

A unit whose leading lines are ``[OL:...]`` markers (subtitle cue index +
timecode, HTML comments, images) used to get the ``[target_lang]`` prefix
on its very first line. Unshield then restored the originals into the
wrong order and ``cue_integrity_warning()`` reported CUE_COUNT_MISMATCH
(e2e#507 false red). The prefix belongs on the first line that actually
carries text.
"""
from __future__ import annotations

import asyncio

from ol_pool.fake import _FakeModelPool


def _translate(source: str, target_lang: str = "zh") -> str:
    pool = _FakeModelPool()
    return asyncio.run(pool.translate(source, source_lang="en", target_lang=target_lang))


class TestFakeEchoPlaceholderLines:
    def test_cue_unit_prefix_lands_on_text_line(self):
        source = "[OL:CUE:0000]\n[OL:CUE:0001]\nHello there."
        assert _translate(source) == (
            "[OL:CUE:0000]\n[OL:CUE:0001]\n[zh] Hello there."
        )

    def test_plain_single_line_is_unchanged_behaviour(self):
        assert _translate("Hello") == "[zh] Hello"

    def test_html_comment_placeholder_line_stays_untouched(self):
        source = "[OL:HTMLC:0000]\nA paragraph."
        assert _translate(source) == "[OL:HTMLC:0000]\n[zh] A paragraph."

    def test_all_placeholder_lines_return_source_verbatim(self):
        source = "[OL:CUE:0000]\n[OL:CUE:0001]\n"
        assert _translate(source) == source

    def test_blank_lines_before_text_are_preserved(self):
        assert _translate("\n\nHello") == "\n\n[zh] Hello"
