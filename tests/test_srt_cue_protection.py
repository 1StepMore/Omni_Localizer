"""OL#274 — SRT cue index/timecode lines must survive translation.

A real en→zh run on SRT-like markdown deleted the first cue's index and
timecode lines and turned ``00:00:02,500`` into ``00：00:02，500``, while the
CLI still reported ``untranslated: 0/2`` and exited 0.

Cue index + timecode lines are now shielded as ``[OL:CUE:NNNN]`` (restored
byte-identical through the existing unshield channel) and validated after
translation. A corrupted cue goes through the existing fail-closed
(untranslated) channel, so ``--allow-untranslated`` keeps valid SRT instead
of the mangled output.
"""
from __future__ import annotations

import asyncio
from unittest.mock import AsyncMock, MagicMock

from ol_core.dataclass import TranslationUnit
from ol_md.extractor import (
    cue_integrity_warning,
    extract_and_shield_md_units,
)
from ol_post.punctuation import normalize

SRT_MD = (
    "1\n00:00:01,000 --> 00:00:02,000\nHello there.\n\n"
    "2\n00:00:02,500 --> 00:00:04,000\nSecond cue line.\n"
)

NORMAL_MD = (
    "# Title\n"
    "\n"
    "Some prose with ![Image 1](./sample_images/1.png).\n"
    "\n"
    "```python\n"
    "print('hi')\n"
    "```\n"
    "\n"
    "| a | b |\n"
    "| --- | --- |\n"
    "| c | d |\n"
)


def _pool(translator):
    async def _translate(text, src, tgt, context=None, **_kwargs):
        return translator(text)

    pool = MagicMock()
    pool.translate = AsyncMock(side_effect=_translate)
    return pool


def _translate_cues(text: str) -> str:
    """Translate only the prose, keeping the shielded cue markers."""
    return (
        text.replace("Hello there.", "你好。")
        .replace("Second cue line.", "第二条字幕。")
    )


# ---------------------------------------------------------------------------
# 1) Cue lines are shielded and restored byte-identical
# ---------------------------------------------------------------------------

def test_cue_lines_are_shielded_and_restored_byte_identical():
    units = extract_and_shield_md_units(SRT_MD)

    assert len(units) == 2
    for unit in units:
        assert "00:00:" not in unit.source_text, unit.source_text
        assert "[OL:CUE:" in unit.source_text

    assert units[0].shield_map["cue_0000"] == "1"
    assert units[0].shield_map["cue_0001"] == "00:00:01,000 --> 00:00:02,000"
    assert units[1].shield_map["cue_0000"] == "2"
    assert units[1].shield_map["cue_0001"] == "00:00:02,500 --> 00:00:04,000"


def test_two_cues_survive_translation_byte_identical():
    from cli.translate_md import _translate_md_units_concurrent

    rebuilt = asyncio.run(
        _translate_md_units_concurrent(
            SRT_MD, _pool(_translate_cues), None, None, "en", "zh",
            asyncio.Semaphore(2), None,
        )
    )

    assert rebuilt.untranslated_units == 0
    assert rebuilt.count("-->") == 2
    assert "00:00:01,000 --> 00:00:02,000" in rebuilt
    assert "00:00:02,500 --> 00:00:04,000" in rebuilt
    # Indices and the blank-line separated cue blocks survive too.
    assert "1\n00:00:01,000" in rebuilt
    assert "2\n00:00:02,500" in rebuilt
    assert "你好。" in rebuilt
    assert "第二条字幕。" in rebuilt


# ---------------------------------------------------------------------------
# 2) Full-width timecode contamination is fail-closed
# ---------------------------------------------------------------------------

def test_full_width_timecode_is_detected_as_mangled():
    unit = TranslationUnit(
        unit_id="md_2",
        source_text="[OL:CUE:0000]\n[OL:CUE:0001]\nSecond cue line.",
        shield_map={
            "cue_0000": "2",
            "cue_0001": "00:00:02,500 --> 00:00:04,000",
        },
    )
    # Markers intact, but the model also emitted a full-width timecode.
    contaminated = unit.source_text + "\n00：00:02，500 --> 00：00：04，000"

    assert cue_integrity_warning(unit.shield_map, contaminated) == (
        "OL_WARN: CUE_TIMECODE_MANGLED"
    )


def _invoke_translate_md(tmp_path, monkeypatch, *extra):
    from typer.testing import CliRunner

    from ol_cli import app
    from ol_pool import fake as fake_mod

    async def _contaminate(self, source, *args, **kwargs):
        if "Second cue line." in source:
            # Keep the markers but inject a full-width timecode: the shape a
            # model/post-pass produces when it rewrites the cue line.
            return source + "\n00：00:02，500 --> 00：00：04，000"
        return source.replace("Hello there.", "你好。")

    monkeypatch.setattr(fake_mod._FakeModelPool, "translate", _contaminate)
    monkeypatch.setenv("OMNI_TEST_FAKE_LLM", "1")

    src = tmp_path / "cue.md"
    src.write_text(SRT_MD, encoding="utf-8")
    out = tmp_path / "out"
    result = CliRunner().invoke(
        app,
        [
            "translate-md", str(src), "-s", "en", "-t", "zh",
            "-o", str(out), "--no-cache", "--no-restoration", *extra,
        ],
    )
    return result, out


def test_contaminated_cue_fails_closed_by_default(tmp_path, monkeypatch):
    result, out = _invoke_translate_md(tmp_path, monkeypatch)

    assert result.exit_code != 0, result.output
    assert not (out / "cue.md").exists(), (
        "fail-closed must remove the partial output"
    )


def test_contaminated_cue_is_kept_as_source_with_allow_untranslated(
    tmp_path, monkeypatch,
):
    result, out = _invoke_translate_md(
        tmp_path, monkeypatch, "--allow-untranslated",
    )

    assert result.exit_code == 0, result.output
    text = (out / "cue.md").read_text(encoding="utf-8")
    # The degraded unit carries the source SRT, so the timecodes stay valid
    # and half-width instead of being shipped mangled.
    assert "00:00:01,000 --> 00:00:02,000" in text
    assert "00:00:02,500 --> 00:00:04,000" in text
    assert "00：" not in text
    assert "，500" not in text


# ---------------------------------------------------------------------------
# 3) Ordinary markdown is unaffected (regression)
# ---------------------------------------------------------------------------

def test_normal_markdown_has_no_cue_shields():
    units = extract_and_shield_md_units(NORMAL_MD)

    assert units
    for unit in units:
        assert not any(k.startswith("cue_") for k in unit.shield_map)
        assert cue_integrity_warning(unit.shield_map, unit.source_text) is None
    assert any(
        value == "![Image 1](./sample_images/1.png)"
        for unit in units
        for value in unit.shield_map.values()
    )


def test_normal_markdown_still_translates_and_rebuilds():
    from cli.translate_md import _translate_md_units_concurrent

    rebuilt = asyncio.run(
        _translate_md_units_concurrent(
            NORMAL_MD, _pool(lambda text: text + "译"), None, None,
            "en", "zh", asyncio.Semaphore(2), None,
        )
    )

    assert rebuilt.untranslated_units == 0
    assert "```python\nprint('hi')\n```" in rebuilt
    assert "![Image 1](./sample_images/1.png)" in rebuilt
    assert "| a | b |" in rebuilt
    assert "| c | d |" in rebuilt
    assert "[OL:CUE:" not in rebuilt


# ---------------------------------------------------------------------------
# 4) The punctuation post-pass must not turn timecodes full-width
# ---------------------------------------------------------------------------

def test_punctuation_normalization_keeps_timecodes_half_width():
    cue = "1\n00:00:01,000 --> 00:00:02,000\n你好。\n"

    assert normalize(cue, "en", "zh") == cue
    assert normalize(cue, "en", "ja") == cue


def test_punctuation_normalization_still_rewrites_prose():
    assert normalize("Hello, world: yes.", "en", "zh") == "Hello， world： yes。"
