"""Batch quality gates must not fail open (issue #252).

Before the fix, ``BatchProcessor._collect_quality_gate_warnings`` swallowed a
raising gate invocation and returned ``[]`` — byte-identical to a clean pass —
and the LQA retry path logged its exception without leaving any trace in the
output. These tests pin the discriminating marker
``OL_GATES_NOT_RUN: ...`` on both paths, and pin that a clean pass and an
explicit opt-out stay marker-free.
"""

from __future__ import annotations

from pathlib import Path
from unittest.mock import AsyncMock, MagicMock

import pytest

from ol_batch import processor as processor_module
from ol_batch.config import BatchConfig
from ol_batch.processor import BatchProcessor
from ol_config import gates_markers
from ol_config.gates_markers import NOT_RUN_MARKER
from ol_config.schema import (
    LengthRatioGateConfig,
    LocaleGateConfig,
    QualityGateConfig,
)


def _enabled_gates() -> QualityGateConfig:
    return QualityGateConfig(
        inline_tags=False,
        terminology=False,
        length_ratio=LengthRatioGateConfig(enabled=True, min=0.1, max=20.0),
        locale=LocaleGateConfig(enabled=False),
    )


def _disabled_gates() -> QualityGateConfig:
    return QualityGateConfig(
        inline_tags=False,
        terminology=False,
        length_ratio=LengthRatioGateConfig(enabled=False),
        locale=LocaleGateConfig(enabled=False),
        source_script_check=False,
        protocol_artifact_check=False,
        invented_token_check=False,
    )


@pytest.fixture
def mock_model_pool() -> MagicMock:
    pool = MagicMock()
    pool.translate = AsyncMock(return_value="Hello beautiful world.")
    return pool


@pytest.fixture
def mock_limiter() -> MagicMock:
    limiter = MagicMock()
    limiter.translation = MagicMock()
    limiter.translation.return_value.__aenter__ = AsyncMock(return_value=None)
    limiter.translation.return_value.__aexit__ = AsyncMock(return_value=None)
    return limiter


def _make_processor(
    mock_model_pool: MagicMock,
    mock_limiter: MagicMock,
    quality_gates: QualityGateConfig | None,
    *,
    enable_lqa: bool = False,
) -> BatchProcessor:
    return BatchProcessor(
        config=BatchConfig(timeout=30.0),
        model_pool=mock_model_pool,
        limiter=mock_limiter,
        quality_gates=quality_gates,
        enable_lqa=enable_lqa,
    )


class TestGateExceptionIsNotAPass:
    """A raising gate invocation must surface, not look like zero warnings."""

    def test_gate_exception_returns_not_run_marker(self, monkeypatch):
        def _boom(**_kwargs):
            raise RuntimeError("gate blew up")

        monkeypatch.setattr(processor_module, "run_quality_gates", _boom)
        processor = _make_processor(MagicMock(), MagicMock(), _enabled_gates())

        warnings = processor._collect_quality_gate_warnings(
            Path("doc.md"), "Hello world.", "Hello world.",
        )

        assert warnings, "a gate exception must not be reported as a clean pass"
        assert warnings == [
            f"{NOT_RUN_MARKER}: quality gates raised RuntimeError: gate blew up"
        ]

    @pytest.mark.anyio
    async def test_gate_exception_marker_reaches_md_output(
        self, monkeypatch, mock_model_pool, mock_limiter, tmp_path,
    ):
        def _boom(**_kwargs):
            raise RuntimeError("gate blew up")

        monkeypatch.setattr(processor_module, "run_quality_gates", _boom)
        processor = _make_processor(mock_model_pool, mock_limiter, _enabled_gates())

        input_file = tmp_path / "input" / "doc.md"
        input_file.parent.mkdir()
        input_file.write_text("Hello world.")
        output_dir = tmp_path / "output"

        result = await processor.process_batch(
            [input_file], output_dir, detect_language=False,
        )

        assert result.succeeded
        content = (output_dir / "doc.md").read_text(encoding="utf-8")
        assert (
            "<!-- OL_GATES_NOT_RUN: quality gates raised RuntimeError: gate blew up -->"
            in content
        )

    def test_clean_pass_returns_empty_list_without_marker(self, monkeypatch):
        monkeypatch.setattr(
            processor_module, "run_quality_gates", lambda **_kwargs: [],
        )
        processor = _make_processor(MagicMock(), MagicMock(), _enabled_gates())

        warnings = processor._collect_quality_gate_warnings(
            Path("doc.md"), "Hello world.", "Hello beautiful world.",
        )

        assert warnings == []
        assert NOT_RUN_MARKER not in " ".join(warnings)

    def test_all_gates_disabled_is_opt_out_not_failure(self, monkeypatch):
        def _must_not_run(**_kwargs):  # pragma: no cover - failure path
            raise AssertionError("gates should not run when all are disabled")

        monkeypatch.setattr(processor_module, "run_quality_gates", _must_not_run)
        processor = _make_processor(MagicMock(), MagicMock(), _disabled_gates())

        warnings = processor._collect_quality_gate_warnings(
            Path("doc.md"), "Hello world.", "Hello world.",
        )

        assert warnings == []


class TestLqaExceptionLeavesATrace:
    """A raising LQA retry keeps the raw translation but stays visible."""

    @pytest.mark.anyio
    async def test_lqa_exception_records_marker_and_still_translates(
        self, monkeypatch, mock_model_pool, mock_limiter, tmp_path,
    ):
        import ol_lqa.judge

        class _ExplodingJudge:
            def __init__(self, *_args, **_kwargs):
                raise RuntimeError("judge exploded")

        monkeypatch.setattr(ol_lqa.judge, "JudgeService", _ExplodingJudge)
        processor = _make_processor(
            mock_model_pool, mock_limiter, _enabled_gates(), enable_lqa=True,
        )

        input_file = tmp_path / "input" / "doc.md"
        input_file.parent.mkdir()
        input_file.write_text("Hello world.")
        output_dir = tmp_path / "output"

        result = await processor.process_batch(
            [input_file], output_dir, detect_language=False,
        )

        assert result.succeeded, "LQA failure must not fail the translation"
        content = (output_dir / "doc.md").read_text(encoding="utf-8")
        assert (
            "OL_GATES_NOT_RUN: lqa retry raised RuntimeError: judge exploded"
            in content
        )


class TestMarkerHasOneSourceOfTruth:
    """``ol_batch`` and ``ol_mcp`` must share the constant, not copy it."""

    def test_mcp_layer_imports_the_shared_constant(self):
        from ol_mcp import gates

        assert gates.NOT_RUN_MARKER is gates_markers.NOT_RUN_MARKER
        assert str(gates.NOT_RUN_MARKER) == "OL_GATES_NOT_RUN"
