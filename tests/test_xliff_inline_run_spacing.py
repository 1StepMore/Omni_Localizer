"""Issue #314: inline runs must be separated in space-delimited targets.

The real haier zh->en document wraps every source run in ``bx``/``ex``. The
LLM translates each run on its own, so restoring the tags yields
``Chapter<ex/><bx/>Two:`` and the DOCX ends up as
``ChapterTwo:Haier'sGlobal Brand Building``.  ``ensure_inline_run_spacing``
adds the missing separator at run boundaries for target languages that use
word spaces, and leaves CJK targets untouched.
"""
from __future__ import annotations

import re
from pathlib import Path

import pytest

from ol_buses.xliff_bus import write_target_back
from ol_buses.xliff_shield import ensure_inline_run_spacing
from ol_core.dataclass import ChannelType, TranslationContext, TranslationUnit

_SOURCE = (
    '<bx id="1" type="bold"/>第二<ex id="1"/>'
    '<bx id="2" type="bold"/>章<ex id="2"/>'
    '<bx id="3" type="bold"/>海尔的<ex id="3"/>'
    '<bx id="4" type="bold"/>全球创牌<ex id="4"/>'
)
_TARGET = (
    '<bx id="1" type="bold"/>Chapter<ex id="1"/>'
    '<bx id="2" type="bold"/>Two:<ex id="2"/>'
    '<bx id="3" type="bold"/>Haier\'s<ex id="3"/>'
    '<bx id="4" type="bold"/>Global Brand Building<ex id="4"/>'
)
_SPACED_TARGET = (
    '<bx id="1" type="bold"/>Chapter <ex id="1"/>'
    '<bx id="2" type="bold"/>Two: <ex id="2"/>'
    '<bx id="3" type="bold"/>Haier\'s <ex id="3"/>'
    '<bx id="4" type="bold"/>Global Brand Building<ex id="4"/>'
)
_SHIELD_MAP = {
    "bx_1": '<bx id="1" type="bold"/>',
    "ex_1": '<ex id="1"/>',
    "bx_2": '<bx id="2" type="bold"/>',
    "ex_2": '<ex id="2"/>',
    "bx_3": '<bx id="3" type="bold"/>',
    "ex_3": '<ex id="3"/>',
    "bx_4": '<bx id="4" type="bold"/>',
    "ex_4": '<ex id="4"/>',
}
_EXPECTED_PLAIN = "Chapter Two: Haier's Global Brand Building"

_TAG_RE = re.compile(r"<[^>]+>")
_TARGET_RE = re.compile(r"<target>(.*?)</target>", re.DOTALL)

_MINIMAL_XLIFF = """\
<?xml version="1.0" encoding="utf-8"?>
<xliff version="1.2" xmlns="urn:oasis:names:tc:xliff:document:1.2">
  <file original="test.docx" source-language="zh" target-language="en">
    <body>
      <trans-unit id="2">
        <source>{source}</source>
        <target></target>
      </trans-unit>
    </body>
  </file>
</xliff>
""".format(source=_SOURCE)


def _plain(text: str) -> str:
    """Visible text with inline markup stripped (what the DOCX reader sees)."""
    return _TAG_RE.sub("", text)


class TestEnsureInlineRunSpacing:
    def test_real_haier_runs_are_separated(self):
        spaced = ensure_inline_run_spacing(_TARGET, "en")

        assert spaced == _SPACED_TARGET
        assert _plain(spaced) == _EXPECTED_PLAIN

    @pytest.mark.parametrize("lang", ["zh", "zh-CN", "zh_Hans", "ja", "ko"])
    def test_cjk_targets_are_untouched(self, lang):
        """CJK does not use word spaces: never inject one."""
        assert ensure_inline_run_spacing(_TARGET, lang) == _TARGET

    def test_no_target_language_keeps_old_behaviour(self):
        assert ensure_inline_run_spacing(_TARGET, None) == _TARGET

    def test_already_separated_text_is_idempotent(self):
        assert ensure_inline_run_spacing(_SPACED_TARGET, "en") == _SPACED_TARGET

    def test_no_space_before_closing_punctuation(self):
        text = '<bx id="1"/>Hello<ex id="1"/><bx id="2"/>!<ex id="2"/>'
        assert ensure_inline_run_spacing(text, "en") == text

    def test_text_without_tags_is_unchanged(self):
        assert ensure_inline_run_spacing("plain text", "en") == "plain text"


class TestWriteTargetBackRunSpacing:
    def _ctx(self) -> TranslationContext:
        return TranslationContext(
            file_path="/tmp/test.xliff",
            channel_type=ChannelType.XLIFF,
            original_full_text=_MINIMAL_XLIFF,
            units=[
                TranslationUnit(
                    unit_id="2",
                    source_text=_SOURCE,
                    target_text=_TARGET,
                    shield_map=_SHIELD_MAP,
                    metadata={},
                ),
            ],
        )

    def _written_target(self, tmp_path: Path, **kwargs) -> str:
        out = tmp_path / "out.xlf"
        write_target_back(self._ctx(), str(out), **kwargs)
        match = _TARGET_RE.search(out.read_text(encoding="utf-8"))
        assert match is not None, "<target> not found in output"
        return match.group(1)

    def test_write_target_back_separates_runs_for_en(self, tmp_path):
        target = self._written_target(tmp_path, target_lang="en")
        assert _plain(target) == _EXPECTED_PLAIN

    def test_write_target_back_without_lang_is_unchanged(self, tmp_path):
        """Backward compatibility: no target_lang -> byte-for-byte old output."""
        target = self._written_target(tmp_path)
        assert _plain(target) == "ChapterTwo:Haier'sGlobal Brand Building"

    def test_write_target_back_keeps_cjk_target_together(self, tmp_path):
        target = self._written_target(tmp_path, target_lang="zh")
        assert _plain(target) == "ChapterTwo:Haier'sGlobal Brand Building"
