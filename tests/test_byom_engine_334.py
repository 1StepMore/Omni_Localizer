"""BYOM engine=agent tests for translation (issue #334, M9 WP5)."""
from __future__ import annotations

import json
import os
from pathlib import Path

import pytest
from typer.testing import CliRunner

from ol_cli import app
from ol_pool import byom

runner = CliRunner()

_XLIFF = """<?xml version="1.0" encoding="utf-8"?>
<xliff version="1.2" xmlns="urn:oasis:names:tc:xliff:document:1.2">
  <file original="test" source-language="en" target-language="zh">
    <body>
      <trans-unit id="1">
        <source>Hello world</source>
        <target></target>
      </trans-unit>
    </body>
  </file>
</xliff>
"""


@pytest.fixture(autouse=True)
def _isolate_engine(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.delenv("OMNI_TEST_FAKE_LLM", raising=False)
    monkeypatch.delenv(byom.ENGINE_ENV, raising=False)
    monkeypatch.delenv(byom.PLAN_ENV, raising=False)
    monkeypatch.delenv(byom.ANSWERS_ENV, raising=False)
    for name in [k for k in os.environ if k.endswith("_API_KEY")]:
        monkeypatch.delenv(name, raising=False)
    byom.reset()
    yield
    byom.reset()


def _md(tmp_path: Path, body: str = "Hello\n") -> Path:
    path = tmp_path / "in.md"
    path.write_text(body, encoding="utf-8")
    return path


def _xliff(tmp_path: Path) -> Path:
    path = tmp_path / "in.xlf"
    path.write_text(_XLIFF, encoding="utf-8")
    return path


def _plan_lines(path: Path) -> list[dict]:
    if not path.is_file():
        return []
    return [
        json.loads(line)
        for line in path.read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]


def _write_answers(plan_path: Path, answers_path: Path, mapping: dict[str, str]) -> None:
    lines = []
    for record in _plan_lines(plan_path):
        text = mapping.get(record["req_id"], "译文：" + record["source_text"])
        lines.append(json.dumps({"req_id": record["req_id"], "text": text}, ensure_ascii=False))
    answers_path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def test_default_engine_is_agent():
    assert byom.get_engine() == byom.AGENT
    assert byom.is_agent_engine()


def test_llm_engine_without_extra_shows_install_hint(monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
    monkeypatch.setattr(byom, "litellm_available", lambda: False)
    result = runner.invoke(
        app,
        [
            "translate-md", str(_md(tmp_path)), "-o", str(tmp_path / "out"),
            "--engine", "llm", "--no-restoration", "--no-cache",
        ],
    )
    assert result.exit_code == 2, result.output
    assert "LLM engine requires the optional extra" in result.output
    assert "omni-localizer[llm]" in result.output


def test_env_var_switches_engine(monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
    plan = tmp_path / "plan.jsonl"
    answers = tmp_path / "answers.jsonl"
    monkeypatch.setenv(byom.ENGINE_ENV, "agent")
    monkeypatch.setenv(byom.PLAN_ENV, str(plan))
    monkeypatch.setenv(byom.ANSWERS_ENV, str(answers))
    assert byom.is_agent_engine()

    result = runner.invoke(
        app,
        [
            "translate-md", str(_md(tmp_path)), "-o", str(tmp_path / "out"),
            "--no-restoration", "--no-cache",
        ],
    )
    assert result.exit_code == 4, result.output
    assert "pending=" in result.output
    assert len(_plan_lines(plan)) == 1


def test_md_pending_exit_4_and_plan(tmp_path: Path):
    plan = tmp_path / "plan.jsonl"
    answers = tmp_path / "answers.jsonl"
    result = runner.invoke(
        app,
        [
            "translate-md", str(_md(tmp_path)), "-o", str(tmp_path / "out"),
            "--engine", "agent", "--plan", str(plan),
            "--answers", str(answers),
            "--no-restoration", "--no-cache",
        ],
    )
    assert result.exit_code == 4, result.output
    assert "pending=1" in result.output
    records = _plan_lines(plan)
    assert len(records) == 1
    record = records[0]
    assert record["kind"] == "translation"
    assert record["source_text"]
    assert record["params"]["source_lang"] == "en"
    assert record["params"]["target_lang"] == "zh"
    assert record["messages"]
    assert "glossary_terms" in record
    assert "tm_matches" in record
    assert record["schema"]["required"] == ["req_id", "text"]


def test_md_answer_present_happy_path(tmp_path: Path):
    plan = tmp_path / "plan.jsonl"
    answers = tmp_path / "answers.jsonl"
    md = _md(tmp_path)
    first = runner.invoke(
        app,
        [
            "translate-md", str(md), "-o", str(tmp_path / "out1"),
            "--engine", "agent", "--plan", str(plan),
            "--answers", str(answers),
            "--no-restoration", "--no-cache",
        ],
    )
    assert first.exit_code == 4, first.output
    records = _plan_lines(plan)
    assert len(records) == 1
    _write_answers(plan, answers, {records[0]["req_id"]: "你好"})

    second = runner.invoke(
        app,
        [
            "translate-md", str(md), "-o", str(tmp_path / "out2"),
            "--engine", "agent", "--plan", str(tmp_path / "plan2.jsonl"),
            "--answers", str(answers),
            "--no-restoration", "--no-cache", "--no-frontmatter",
        ],
    )
    assert second.exit_code == 0, second.output
    output = tmp_path / "out2" / "in.md"
    assert output.is_file()
    assert "你好" in output.read_text(encoding="utf-8")
    assert _plan_lines(tmp_path / "plan2.jsonl") == []


def test_md_legacy_answer_shape(tmp_path: Path):
    plan = tmp_path / "plan.jsonl"
    answers = tmp_path / "answers.jsonl"
    md = _md(tmp_path)
    first = runner.invoke(
        app,
        [
            "translate-md", str(md), "-o", str(tmp_path / "out1"),
            "--engine", "agent", "--plan", str(plan),
            "--answers", str(answers),
            "--no-restoration", "--no-cache",
        ],
    )
    assert first.exit_code == 4, first.output
    records = _plan_lines(plan)
    answers.write_text(
        json.dumps({"id": records[0]["req_id"], "translation": "你好"}, ensure_ascii=False) + "\n",
        encoding="utf-8",
    )
    second = runner.invoke(
        app,
        [
            "translate-md", str(md), "-o", str(tmp_path / "out2"),
            "--engine", "agent", "--plan", str(plan),
            "--answers", str(answers),
            "--no-restoration", "--no-cache", "--no-frontmatter",
        ],
    )
    assert second.exit_code == 0, second.output
    assert "你好" in (tmp_path / "out2" / "in.md").read_text(encoding="utf-8")


def test_xliff_pending_and_answer_happy_path(tmp_path: Path):
    plan = tmp_path / "plan.jsonl"
    answers = tmp_path / "answers.jsonl"
    xlf = _xliff(tmp_path)
    first = runner.invoke(
        app,
        [
            "translate-xliff", str(xlf), "-o", str(tmp_path / "out1"),
            "--engine", "agent", "--plan", str(plan),
            "--answers", str(answers),
            "--no-restoration", "--no-cache",
        ],
    )
    assert first.exit_code == 4, first.output
    assert "pending=1" in first.output
    records = _plan_lines(plan)
    assert len(records) == 1
    _write_answers(plan, answers, {records[0]["req_id"]: "你好世界"})

    second = runner.invoke(
        app,
        [
            "translate-xliff", str(xlf), "-o", str(tmp_path / "out2"),
            "--engine", "agent", "--plan", str(tmp_path / "plan2.jsonl"),
            "--answers", str(answers),
            "--no-restoration", "--no-cache",
        ],
    )
    assert second.exit_code == 0, second.output
    output = tmp_path / "out2" / "in.xlf"
    assert output.is_file()
    assert "你好世界" in output.read_text(encoding="utf-8")


def test_empty_answers_file_counts_as_pending(tmp_path: Path):
    plan = tmp_path / "plan.jsonl"
    answers = tmp_path / "answers.jsonl"
    answers.write_text("", encoding="utf-8")
    result = runner.invoke(
        app,
        [
            "translate-md", str(_md(tmp_path)), "-o", str(tmp_path / "out"),
            "--engine", "agent", "--plan", str(plan),
            "--answers", str(answers),
            "--no-restoration", "--no-cache",
        ],
    )
    assert result.exit_code == 4, result.output
    assert "pending=1" in result.output


def test_cli_help_lists_engine_flags():
    for cmd in ("translate-md", "translate-xliff"):
        result = runner.invoke(app, [cmd, "--help"])
        assert result.exit_code == 0
        for flag in ("--engine", "--plan", "--answers"):
            assert flag in result.output


def test_stable_req_id_is_deterministic():
    params = {"text": "Hello", "source_lang": "en", "target_lang": "zh"}
    assert byom.stable_req_id("translation", params) == byom.stable_req_id(
        "translation", dict(params)
    )
    assert byom.stable_req_id("translation", params) != byom.stable_req_id(
        "translation", {**params, "text": "Bye"}
    )
