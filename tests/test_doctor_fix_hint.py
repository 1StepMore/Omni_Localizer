"""`ol doctor` must say what to set, not just that something is wrong.

The FAIL line used to be the end of the story: the variable names only appeared
in a stream of ``WARNING:root:`` lines on stderr.  Now a failed
``env vars resolve`` check also prints one ``fix: export …`` line and a
``hint:`` about regenerating the config.
"""

from __future__ import annotations

from pathlib import Path

import typer
import yaml
from typer.testing import CliRunner

from cli.doctor import doctor

runner = CliRunner()


def _config_with_unset_key(tmp_path: Path) -> Path:
    """A config whose every model references one variable that is never set."""
    payload = {
        "llm_pool": {
            role: [
                {
                    "role": role,
                    "provider": "openai",
                    "model": "model-a",
                    "api_key": "${OL_DOCTOR_TEST_UNSET}",
                    "base_url": "http://127.0.0.1:9/v1",
                },
                {
                    "role": role,
                    "provider": "openai",
                    "model": "model-b",
                    "api_key": "${OL_DOCTOR_TEST_UNSET}",
                    "base_url": "http://127.0.0.1:9/v1",
                },
            ]
            for role in ("translation", "judging", "restoration")
        }
    }
    path = tmp_path / "config.yaml"
    path.write_text(yaml.safe_dump(payload), encoding="utf-8")
    return path


def _app() -> typer.Typer:
    app = typer.Typer()
    app.command()(doctor)
    return app


def test_doctor_names_the_variable_to_set(
    tmp_path: Path, monkeypatch
) -> None:
    monkeypatch.delenv("OL_DOCTOR_TEST_UNSET", raising=False)
    config = _config_with_unset_key(tmp_path)

    result = runner.invoke(_app(), ["--config", str(config)])

    assert result.exit_code != 0
    assert "[FAIL] env vars resolve" in result.output
    assert "fix: export OL_DOCTOR_TEST_UNSET=<value>" in result.output
    assert "ol init --non-interactive" in result.output
    # OL#293: config is valid here, so the "generate a valid config" hint
    # must not fire (only the env vars are unresolved).
    assert "Hint: run 'ol init' to generate a valid config/local.yaml" not in result.output


def test_doctor_passes_when_the_variable_is_set(
    tmp_path: Path, monkeypatch
) -> None:
    monkeypatch.setenv("OL_DOCTOR_TEST_UNSET", "test-key")
    config = _config_with_unset_key(tmp_path)

    result = runner.invoke(_app(), ["--config", str(config)])

    assert result.exit_code == 0, result.output
    assert "[PASS] env vars resolve" in result.output
    assert "fix: export" not in result.output
