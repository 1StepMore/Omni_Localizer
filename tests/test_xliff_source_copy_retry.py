"""OL#306: SOURCE_COPY retry on the pipelined XLIFF path.

``translate-md`` re-asks the model when it echoes the source back unchanged
(#189), but ``_translate_xliff_pipelined`` used to accept the echo as a
successful translation. These tests pin the MD-equivalent behaviour on the
XLIFF pipeline: retry with a non-zero temperature + harder instruction, and
fail closed (``untranslated=True``) when every attempt still echoes.
"""
from __future__ import annotations

import asyncio

import pytest

from ol_core.dataclass import TranslationUnit


class _SequencePool:
    """Returns canned outputs in order; records the kwargs of each call."""

    def __init__(self, outputs):
        self._outputs = list(outputs)
        self.calls: list[dict] = []

    async def translate(self, text, src, tgt, **kwargs):
        self.calls.append({"text": text, **kwargs})
        if not self._outputs:
            raise AssertionError("pool called more times than the test expected")
        return self._outputs.pop(0)


def _unit(unit_id: str, source: str) -> TranslationUnit:
    return TranslationUnit(unit_id=unit_id, source_text=source, shield_map={})


@pytest.fixture(autouse=True)
def _no_retry_delay(monkeypatch):
    """The MD channel backs off 1.5s/3s; tests must not actually wait."""
    from ol_cli import _translate_xliff_pipelined

    monkeypatch.setitem(
        _translate_xliff_pipelined.__globals__,
        "_SOURCE_COPY_RETRY_BASE_DELAY",
        0.0,
    )


@pytest.mark.asyncio
async def test_first_pass_source_copy_is_retried():
    from ol_cli import _translate_xliff_pipelined

    pool = _SequencePool(["Hello world", "你好世界"])
    results = await _translate_xliff_pipelined(
        [_unit("u0", "Hello world")], pool,
        "en", "zh", sem=asyncio.Semaphore(1),
    )

    assert len(pool.calls) == 2
    # The retry must bypass the cache and carry the harder instruction.
    assert pool.calls[1]["temperature"] != 0.0
    assert pool.calls[1]["extra_instruction"]

    result = results[0]
    assert result.translated == "你好世界"
    assert result.attempts == 2
    assert result.untranslated is False
    assert result.warning is None


@pytest.mark.asyncio
async def test_first_pass_source_copy_exhausted_marks_untranslated():
    from ol_cli import _translate_xliff_pipelined

    pool = _SequencePool(["Hello world", "Hello world", "Hello world"])
    results = await _translate_xliff_pipelined(
        [_unit("u0", "Hello world")], pool,
        "en", "zh", sem=asyncio.Semaphore(1),
    )

    assert len(pool.calls) == 3
    result = results[0]
    assert result.untranslated is True
    assert result.translated == "Hello world"
    assert result.attempts == 3
    assert result.warning is not None
    assert "SOURCE_COPY after 3 attempt(s)" in result.warning
