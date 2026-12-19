"""Issue #282: pure-markup MD units are not untranslated units.

An image-only paragraph shields down to ``[OL:IMG:NNNN]`` markers. The LLM
can only echo that back, so the #189 retry loop counted the unit as
untranslated and fail-closed (deleted) the whole document. The unit must stay
in the document for positional rebuild, but stay out of the LLM queue.
"""
from __future__ import annotations

import asyncio
import os

os.environ.setdefault("OMNI_TEST_FAKE_LLM", "1")

import pytest

from ol_core.dataclass import TranslationUnit
from ol_lqa.quality_gates import check_source_copy
from ol_md.pipeline import MDRepairPipeline
from ol_md.shield import is_untranslatable_markup

IMAGE_LINE_1 = "![Image 1](./sample_images/sample_image_1.png)"
IMAGE_LINE_2 = "![Image 2](./sample_images/sample_image_2.png)"


@pytest.mark.parametrize(
    "text, expected",
    [
        ("[OL:IMG:0000]\n[OL:IMG:0001]", True),
        (IMAGE_LINE_1, True),
        ("<!-- translator note -->", True),
        ("---", True),
        ("https://example.com/guide", True),
        ("[Read the docs](https://example.com/guide)", True),
        ("", True),
        ("Hello world", False),
        ("你好世界", False),
        (f"See {IMAGE_LINE_1} for details.", False),
        ("| Col A | Col B |", False),
    ],
)
def test_is_untranslatable_markup(text, expected):
    assert is_untranslatable_markup(text) is expected


def test_source_copy_ignores_markup_only_source():
    assert check_source_copy("[OL:IMG:0000]", "[OL:IMG:0000]", "en") == []
    assert check_source_copy(IMAGE_LINE_1, IMAGE_LINE_1, "en") == []


def test_source_copy_still_flags_real_english_echo():
    warnings = check_source_copy("Hello world", "Hello world", "en")
    assert warnings, "a real English source echoed back must stay SOURCE_COPY"
    assert "SOURCE_COPY" in warnings[0]


class _MarkupAwarePool:
    """Echoes markup, 'translates' prose, and records every LLM call."""

    def __init__(self):
        self.calls: list[str] = []

    async def translate(self, text, src, tgt, **kwargs):
        self.calls.append(text)
        if is_untranslatable_markup(text):
            return text
        return f"[{tgt}] {text}"


@pytest.mark.asyncio
async def test_image_only_unit_is_not_sent_to_llm():
    from cli.translate_md import _translate_md_units_concurrent

    md = (
        "# Title\n\n"
        + "\n\n".join(f"Paragraph {i}." for i in range(18))
        + f"\n\n{IMAGE_LINE_1}\n{IMAGE_LINE_2}\n"
    )
    pool = _MarkupAwarePool()
    rebuilt = await _translate_md_units_concurrent(
        md, pool, None, None, "en", "zh", asyncio.Semaphore(4), None,
    )

    assert not any(
        "[OL:IMG:" in text or "![Image" in text for text in pool.calls
    ), pool.calls
    assert rebuilt.untranslated_units == 0
    assert rebuilt.untranslated_unit_ids == []
    # 1 heading + 18 paragraphs; the image-only unit is passthrough.
    assert rebuilt.total_units == 19
    assert IMAGE_LINE_1 in rebuilt and IMAGE_LINE_2 in rebuilt
    assert "[zh] Paragraph 0." in rebuilt


@pytest.mark.asyncio
async def test_real_source_copy_still_marks_unit_untranslated():
    from cli.translate_md import _translate_one_unit

    class _EchoPool:
        async def translate(self, text, src, tgt, **kwargs):
            return text

    unit = TranslationUnit(unit_id="u0", source_text="Hello world", shield_map={})
    result = await _translate_one_unit(
        unit, _EchoPool(), None, None, "en", "zh",
        sem=asyncio.Semaphore(1), repair_pipeline=MDRepairPipeline(),
    )

    assert result.untranslated is True
    assert "SOURCE_COPY" in (result.warning or "")


@pytest.mark.asyncio
async def test_translate_md_async_keeps_image_lines_without_warn(
    tmp_path, monkeypatch,
):
    """Whole-document check: no fail-closed, image lines kept, no OL_WARN."""
    import importlib
    from types import SimpleNamespace

    tmd = importlib.import_module("cli.translate_md")
    from ol_pool import fake as fake_mod

    async def _translate(self, source, *args, **kwargs):
        if is_untranslatable_markup(source):
            return source
        return f"[zh] {source}"

    monkeypatch.setattr(fake_mod._FakeModelPool, "translate", _translate)
    monkeypatch.setattr(tmd, "resolve_config_path", lambda cfg: tmp_path / "c.yaml")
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

    src = tmp_path / "in.md"
    src.write_text(
        f"# Title\n\nHello world.\n\n{IMAGE_LINE_1}\n{IMAGE_LINE_2}\n",
        encoding="utf-8",
    )
    out = tmp_path / "out"
    out.mkdir()

    result = await tmd._translate_md_async(src, out, None, "en", "zh")

    assert result.untranslated_units == 0
    text = (out / "in.md").read_text(encoding="utf-8")
    assert IMAGE_LINE_1 in text and IMAGE_LINE_2 in text
    assert "OL_WARN: UNTRANSLATED_UNITS" not in text
