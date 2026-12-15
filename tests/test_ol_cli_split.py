"""Regression tests for ol_cli.py split.

Verifies that the CLI entry point, all subcommands, and backward-compatible
imports work after the module was split into cli/ subpackage.
"""
from __future__ import annotations

from typer.testing import CliRunner

runner = CliRunner()


class TestCLIEntryPoint:
    """Verify ol --help and basic CLI structure."""

    def test_help_output(self):
        """ol --help produces expected output with all subcommands."""
        from ol_cli import app
        result = runner.invoke(app, ["--help"])
        assert result.exit_code == 0
        assert "Omni-Localizer" in result.stdout
        assert "translate-md" in result.stdout
        assert "translate-xliff" in result.stdout
        assert "translate-batch" in result.stdout
        assert "extract-warnings" in result.stdout

    def test_bare_invocation_shows_help_and_exits_2(self):
        """Bare `ol` prints help and exits 2 instead of a silent rc=0 no-op (#269)."""
        from ol_cli import app
        result = runner.invoke(app, [])
        assert result.exit_code == 2
        combined = result.stdout + getattr(result, "stderr", "")
        assert "Usage" in combined
        assert "Commands" in combined
        # Substantial help text, not an empty "success".
        assert len(combined) > 500

    def test_every_command_has_help_text(self):
        """Every registered subcommand has a one-line description (#270)."""
        import typer.main
        from ol_cli import app
        group = typer.main.get_command(app)
        missing = [
            name
            for name, command in group.commands.items()
            if not (command.help or command.short_help)
        ]
        assert missing == []

    def test_version_flag(self):
        """ol --version shows version string."""
        from ol_cli import app
        result = runner.invoke(app, ["--version"])
        assert result.exit_code == 0
        assert "ol version" in result.stdout

    def test_version_subcommand(self):
        """ol version shows the same version string as --version (#266)."""
        from ol_cli import app
        flag = runner.invoke(app, ["--version"])
        subcommand = runner.invoke(app, ["version"])
        assert subcommand.exit_code == 0
        assert subcommand.stdout == flag.stdout

    def test_translate_md_help(self):
        """ol translate-md --help works."""
        from ol_cli import app
        result = runner.invoke(app, ["translate-md", "--help"])
        assert result.exit_code == 0
        assert "translate-md" in result.stdout or "translate" in result.stdout

    def test_translate_xliff_help(self):
        """ol translate-xliff --help works."""
        from ol_cli import app
        result = runner.invoke(app, ["translate-xliff", "--help"])
        assert result.exit_code == 0
        assert "translate-xliff" in result.stdout or "translate" in result.stdout

    def test_translate_batch_help(self):
        """ol translate-batch --help works."""
        from ol_cli import app
        result = runner.invoke(app, ["translate-batch", "--help"])
        assert result.exit_code == 0
        assert "translate-batch" in result.stdout or "translate" in result.stdout

    def test_extract_warnings_help(self):
        """ol extract-warnings --help works."""
        from ol_cli import app
        result = runner.invoke(app, ["extract-warnings", "--help"])
        assert result.exit_code == 0
        assert "extract-warnings" in result.stdout or "extract" in result.stdout


class TestBackwardCompatImports:
    """Verify all backward-compatible imports from ol_cli still work."""

    def test_import_app(self):
        from ol_cli import app
        assert app is not None

    def test_import_version(self):
        from ol_cli import __version__
        assert isinstance(__version__, str)
        assert len(__version__) > 0

    def test_import_exit_code(self):
        from ol_cli import ExitCode
        assert ExitCode.SUCCESS == 0

    def test_import_frontmatter_helpers(self):
        """Frontmatter helpers importable from ol_cli."""
        from ol_cli import (
            _generate_frontmatter,
            _get_ol_version,
            _validate_lang_code,
        )
        assert callable(_generate_frontmatter)
        assert callable(_get_ol_version)
        assert callable(_validate_lang_code)

    def test_import_cache_helpers(self):
        """Cache helpers importable from ol_cli."""
        from ol_cli import (
            _cache_key,
            _clear_ol_cache,
            CACHE_DIR_NAME,
        )
        assert callable(_cache_key)
        assert callable(_clear_ol_cache)
        assert isinstance(CACHE_DIR_NAME, str)

    def test_import_translate_md_helpers(self):
        """MD translation helpers importable from ol_cli."""
        from ol_cli import (
            _translate_md_async,
        )
        assert callable(_translate_md_async)

    def test_import_translate_xliff_helpers(self):
        """XLIFF translation helpers importable from ol_cli."""
        from ol_cli import (
            _translate_xliff_async,
            _translate_xliff_pipelined,
        )
        assert callable(_translate_xliff_async)
        assert callable(_translate_xliff_pipelined)

    def test_import_batch_helpers(self):
        """Batch translation helpers importable from ol_cli."""
        from ol_cli import (
            _translate_batch_async,
        )
        assert callable(_translate_batch_async)

    def test_import_cli_infrastructure(self):
        """CLI infrastructure importable from ol_cli."""
        from ol_cli import (
            validate_input_file,
            ensure_output_dir,
            output_json,
            main_entry,
        )
        assert callable(validate_input_file)
        assert callable(ensure_output_dir)
        assert callable(output_json)
        assert callable(main_entry)


class TestCLISubmoduleDirectImports:
    """Verify direct imports from cli/ submodules work."""

    def test_import_from_cli_cache(self):
        from cli.cache import _cache_key
        assert callable(_cache_key)

    def test_import_from_cli_frontmatter(self):
        from cli.frontmatter import _generate_frontmatter
        assert callable(_generate_frontmatter)

    def test_import_from_cli_translate_md(self):
        from cli.translate_md import translate_md, _translate_md_async
        assert callable(translate_md)
        assert callable(_translate_md_async)

    def test_import_from_cli_translate_xliff(self):
        from cli.translate_xliff import translate_xliff
        assert callable(translate_xliff)

    def test_import_from_cli_batch(self):
        from cli.batch import translate_batch, extract_warnings
        assert callable(translate_batch)
        assert callable(extract_warnings)
