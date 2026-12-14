"""OL#288: inline code / links in MD units must be shielded before translation.

``extract_and_shield_md_units`` only shielded images, SRT cue lines and
machine tokens, so a real en→zh run turned `` `code` `` into `` `代码` `` and
left link URLs at the mercy of the model. Unit bodies now go through the same
``shield_markdown`` rules as ``ol_buses.md_bus.extract_translatable_tokens``,
and the MD unit pipeline restores them strictly: a dropped marker fails the
unit closed to its source text instead of silently shipping a rewritten
inline code span.
"""
from __future__ import annotations

import logging
import os
import re

# Activate the FAKE_LLM seam BEFORE any ol_cli imports.
os.environ["OMNI_TEST_FAKE_LLM"] = "1"

import pytest
from typer.testing import CliRunner

from ol_cli import app
from ol_md.extractor import extract_and_shield_md_units
from ol_md.shield import ShieldIntegrityError, unshield_markdown
from ol_pool.fake import _FakeModelPool

runner = CliRunner()

SOURCE = "Keep `code` and [links](https://example.com) intact.\n"


def _invoke_translate_md(tmp_path, *extra: str):
    """Run the real ``ol translate-md`` command; return (result, output file)."""
    source = tmp_path / "inline.md"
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


class TestExtractorShieldsInlineCodeAndLinks:
    def test_inline_code_and_link_never_reach_the_model_raw(self):
        (unit,) = extract_and_shield_md_units(SOURCE)

        assert "`code`" not in unit.source_text
        assert "[links](https://example.com)" not in unit.source_text
        assert "[OL:CODE_i:0000]" in unit.source_text
        assert "[OL:LINK:0000]" in unit.source_text
        assert unit.shield_map["inline_code_0000"] == "`code`"
        assert unit.shield_map["link_0000"] == "[links](https://example.com)"

    def test_marker_count_matches_map_entries(self):
        (unit,) = extract_and_shield_md_units(SOURCE)

        markers = re.findall(r"\[OL:[A-Za-z_]+:\d{4}\]", unit.source_text)
        assert len(markers) == len(unit.shield_map)

    def test_unshield_restores_them_verbatim(self):
        (unit,) = extract_and_shield_md_units(SOURCE)

        assert unshield_markdown(unit.source_text, unit.shield_map) == SOURCE.strip()


class TestStrictRestore:
    def test_dropped_inline_code_marker_raises_in_strict_mode(self):
        with pytest.raises(ShieldIntegrityError):
            unshield_markdown(
                "Keep `代码` intact.",
                {"inline_code_0000": "code"},
                strict=True,
            )

    def test_duplicated_marker_raises_in_strict_mode(self):
        with pytest.raises(ShieldIntegrityError):
            unshield_markdown(
                "[OL:CODE_i:0000] [OL:CODE_i:0000]",
                {"inline_code_0000": "code"},
                strict=True,
            )

    def test_legacy_mode_still_appends_with_warning(self):
        restored = unshield_markdown(
            "Keep `代码` intact.", {"inline_code_0000": "code"},
        )

        assert "OL_WARN:missing_shields" in restored
        assert "code" in restored


class TestTranslateMdCli:
    def test_inline_code_and_url_survive_the_cli(self, tmp_path):
        result, out_file = _invoke_translate_md(tmp_path)

        assert result.exit_code == 0, result.output
        text = out_file.read_text(encoding="utf-8")
        assert "`code`" in text
        assert "https://example.com" in text
        assert "[OL:" not in text

    def test_translated_inline_code_fails_closed_to_source(
        self, tmp_path, monkeypatch, caplog,
    ):
        async def mangled(self, source, *args, **kwargs):
            return source.replace("[OL:CODE_i:0000]", "`代码`")

        monkeypatch.setattr(_FakeModelPool, "translate", mangled)
        with caplog.at_level(logging.WARNING):
            result, out_file = _invoke_translate_md(
                tmp_path, "--allow-untranslated",
            )

        text = out_file.read_text(encoding="utf-8")
        assert "`code`" in text
        assert "https://example.com" in text
        assert "`代码`" not in text
        assert any(
            "integrity failed" in record.message for record in caplog.records
        ), [record.message for record in caplog.records]
        assert result.exit_code != 0, result.output
