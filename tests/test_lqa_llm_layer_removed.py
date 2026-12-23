"""Regression guard: the LLM self-evaluation layer stays removed.

The judge / multi-judge / calibration / COMET modules and their MCP + CLI
wrappers were deleted on 2026-12-23. The deterministic 8-gate LQA layer and
the ``judging`` pool role stay.
"""
from __future__ import annotations

import importlib.util
import inspect

import pytest


@pytest.mark.parametrize(
    "module",
    [
        "ol_lqa.judge",
        "ol_lqa.comet",
        "ol_lqa.calibration",
        "ol_lqa.multi_judge",
        "ol_mcp.judge",
        "cli.judge_text",
    ],
)
def test_removed_module_is_not_importable(module):
    assert importlib.util.find_spec(module) is None, module


def test_mcp_registry_no_longer_exposes_judge_text():
    from ol_mcp.tools import TOOL_REGISTRY

    assert "judge_text" not in TOOL_REGISTRY
    assert len(TOOL_REGISTRY) == 20, len(TOOL_REGISTRY)


def test_cli_no_longer_registers_judge_text():
    import typer.main

    from ol_cli import app

    commands = typer.main.get_command(app).commands
    assert "judge-text" not in commands
    assert len(commands) == 21, len(commands)


def test_deterministic_gates_keep_their_eight_switches():
    from ol_lqa.quality_gates import run_quality_gates

    enabled = [
        p for p in inspect.signature(run_quality_gates).parameters
        if p.endswith("_enabled")
    ]
    assert len(enabled) == 8, enabled
