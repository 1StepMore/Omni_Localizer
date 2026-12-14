"""OL#286 round 3: the machine-token marker must really reach the model.

The first #286 fix shielded timecodes as ``[OL:TOKEN:NNNN]`` and restored
them verbatim. A real en→zh run still produced ``00：01：23，450``. The
marker *did* reach the model -- the corruption happened after unshielding,
in the post-translation punctuation normalizer (``ol_post.punctuation``
turns ASCII ``:``/``,`` into full-width for Chinese). These tests drive the
real ``translate-md`` CLI path with the FAKE_LLM seam:

- the fake model records what it was asked to translate, so we can assert
  the marker (not the raw token) reached it;
- the produced document keeps the timecode half-width;
- a model that returns the timecode already full-width trips
  ``ShieldIntegrityError`` and falls back to the source, never silently
  shipping the mangled token;
- SRT cue shielding and machine-token shielding never claim the same span.
"""
from __future__ import annotations

import logging
import os

# Activate the FAKE_LLM seam BEFORE any ol_cli imports.
os.environ["OMNI_TEST_FAKE_LLM"] = "1"

import pytest
from typer.testing import CliRunner

from ol_cli import app
from ol_md.extractor import extract_and_shield_md_units
from ol_pool.fake import _FakeModelPool
from ol_post.punctuation import normalize

runner = CliRunner()

SOURCE = "- Timecode 00:01:23,450 appears in this subtitle line.\n"
FULL_WIDTH = "00：01：23，450"


@pytest.fixture
def seen_sources(monkeypatch) -> list[str]:
    """Record every text the fake model is asked to translate."""
    seen: list[str] = []
    original = _FakeModelPool.translate

    async def spy(self, source, *args, **kwargs):
        seen.append(source)
        return await original(self, source, *args, **kwargs)

    monkeypatch.setattr(_FakeModelPool, "translate", spy)
    return seen


def _invoke_cli(tmp_path, *extra: str):
    """Run the real ``ol translate-md`` command; return (result, output file)."""
    source = tmp_path / "only-tc.md"
    source.write_text(SOURCE, encoding="utf-8")
    out_dir = tmp_path / "out"
    result = runner.invoke(
        app,
        [
            "translate-md", str(source), "-o", str(out_dir),
            "-s", "en", "-t", "zh",
            "--no-cache", "--no-restoration", "--no-frontmatter",
            *extra,
        ],
    )
    return result, out_dir / source.name


def test_marker_reaches_model_and_output_stays_half_width(
    tmp_path, seen_sources,
):
    result, out_file = _invoke_cli(tmp_path)
    assert result.exit_code == 0, result.output

    # The model must see the marker, never the raw timecode.
    assert seen_sources, "fake model was never called"
    assert any("[OL:TOKEN:" in s for s in seen_sources), seen_sources
    assert all("00:01:23,450" not in s for s in seen_sources), seen_sources

    text = out_file.read_text(encoding="utf-8")
    assert "00:01:23,450" in text
    assert "[OL:TOKEN:" not in text
    assert FULL_WIDTH not in text


def test_full_width_model_output_falls_back_to_source(
    tmp_path, monkeypatch, caplog,
):
    """A model returning the mangled token must fail closed, not pass."""
    async def mangled(self, source, *args, **kwargs):
        return "时间码 00：01：23，450 出现在这条字幕行中。"

    monkeypatch.setattr(_FakeModelPool, "translate", mangled)
    with caplog.at_level(logging.WARNING):
        result, out_file = _invoke_cli(tmp_path, "--allow-untranslated")

    text = out_file.read_text(encoding="utf-8")
    # ShieldIntegrityError was caught and the source restored (half-width).
    assert "Timecode 00:01:23,450" in text
    assert FULL_WIDTH not in text
    assert any(
        "machine-token integrity failed" in record.message
        for record in caplog.records
    ), [record.message for record in caplog.records]
    # Every unit failed -> non-zero even with --allow-untranslated: the
    # degraded output is kept but the run is not reported as a success.
    assert result.exit_code != 0, result.output


def test_srt_cue_and_machine_token_never_shield_the_same_span():
    srt = "1\n00:00:01,000 --> 00:00:02,000\nTimecode 00:01:23,450 here.\n"
    (unit,) = extract_and_shield_md_units(srt)

    assert unit.shield_map == {
        "cue_0000": "1",
        "cue_0001": "00:00:01,000 --> 00:00:02,000",
        "token_0000": "00:01:23,450",
    }
    # The cue lines were already replaced by CUE markers, so the TOKEN pass
    # cannot claim (and occupy) the same span a second time.
    assert unit.source_text == (
        "[OL:CUE:0000]\n[OL:CUE:0001]\nTimecode [OL:TOKEN:0000] here."
    )


def test_punctuation_normalization_keeps_inline_timecode():
    assert normalize("时间码 00:01:23,450 出现。", "en", "zh") == (
        "时间码 00:01:23,450 出现。"
    )
    # Prose punctuation is still converted around the protected token.
    assert normalize("Hello, world: 00:01:23,450", "en", "zh") == (
        "Hello， world： 00:01:23,450"
    )
