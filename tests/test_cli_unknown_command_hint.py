"""S4: unknown subcommands carry an error code + fix hint (rc=2)."""
from __future__ import annotations

from typer.testing import CliRunner

from ol_cli import OL_USAGE_ERROR, app

runner = CliRunner()


def test_unknown_command_reports_code_and_fix_hint() -> None:
    result = runner.invoke(app, ["no-such-subcommand"])
    assert result.exit_code == 2
    output = result.output + (result.stderr or "")
    assert OL_USAGE_ERROR in output
    assert "ol --help" in output
    assert "no-such-subcommand" in output


def test_cli_usage_error_code_in_error_contract() -> None:
    from ol_mcp._errors import DECLARED_ERROR_CODES, FIX_HINTS, RETRYABLE

    assert OL_USAGE_ERROR in DECLARED_ERROR_CODES
    assert OL_USAGE_ERROR in FIX_HINTS
    assert OL_USAGE_ERROR in RETRYABLE
