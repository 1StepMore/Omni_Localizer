"""Omni-Localizer CLI - Typer-based command line interface."""
from __future__ import annotations

import re as _re
import sys

import typer
from typer.core import TyperGroup

try:
    from typer._click.exceptions import UsageError as _TyperUsageError
except ImportError:  # older typer uses click directly
    from click.exceptions import UsageError as _TyperUsageError

from importlib.metadata import version as _pkg_version
from ol_logging.core import get_logger, init_logger

__version__ = _pkg_version("omni-localizer")

# Initialize logging
init_logger()
logger = get_logger("cli")


def _validate_lang_code(code: str) -> str:
    if not _re.match(r"^[a-z]{2}(-[A-Z]{2})?$", code):
        raise ValueError(f"Invalid language code: {code}")
    return code


def _get_ol_version() -> str:
    return __version__


# Global interrupt flag for graceful shutdown
_interrupted = False


def _sigint_handler(signum, frame):
    global _interrupted
    _interrupted = True
    typer.echo("\nReceived Ctrl+C - finishing in-flight files, no new starts...")


# Stable error code for CLI usage errors (mirrors FIX_HINTS/RETRYABLE in
# ol_mcp/_errors.py; kept local so `ol` startup does not import the MCP stack).
OL_USAGE_ERROR = "OL_USAGE_ERROR"


class _OLTyperGroup(TyperGroup):
    """TyperGroup that adds a machine-readable error code + fix hint to
    unknown subcommands (click's default prints only usage text)."""

    def resolve_command(self, ctx, args):
        try:
            return super().resolve_command(ctx, args)
        except _TyperUsageError as exc:
            command_name = args[0] if args else ""
            message = (
                f"{exc.message}\n"
                f"error_code: {OL_USAGE_ERROR}\n"
                f"fix_hint: unknown command '{command_name}'; "
                f"run 'ol --help' to list commands"
            )
            raise type(exc)(message, ctx=ctx) from exc


app = typer.Typer(
    name="ol",
    help="Omni-Localizer: AI-native localization pipeline with automated quality control.",
    add_completion=False,
    # Bare `ol` must not look like a successful no-op: print help and exit 2
    # (same shape as `orf` / `autoinfo`), so agents notice nothing ran.
    no_args_is_help=True,
    cls=_OLTyperGroup,
)


# ---------------------------------------------------------------------------
# Import cli package — triggers submodule loading.
# After this import, all public (+ private, via explicit re-exports) names
# from cli._shared, cli.cache, cli.frontmatter, cli.translate_md,
# cli.translate_xliff, and cli.batch are available on this module.
#
# Robustness: 'cli' is a common top-level name; a polluted PYTHONPATH (e.g.
# another package shipping its own cli.py) can shadow OL's src/cli/ package
# and make `from cli import *` import the wrong module. Ensure we import
# OL's own cli package: if `import cli` resolved to a different file, drop
# the shadowing module and re-import with OL's src/ dir prepended.
# ---------------------------------------------------------------------------
import os as _os
import sys as _sys
import importlib as _importlib

_ol_src = _os.path.dirname(_os.path.abspath(__file__))
import cli as _cli  # noqa: E402

if not _os.path.dirname(_cli.__file__).startswith(_ol_src):
    # Prepend OL's src unconditionally so the re-import resolves to OL's
    # cli even when a shadowing entry sits earlier on sys.path.
    if _ol_src in _sys.path:
        _sys.path.remove(_ol_src)
    _sys.path.insert(0, _ol_src)
    # Drop the shadowing package AND any of its submodules from the import
    # cache, then re-import so `cli` and all `cli.*` resolve to OL's own.
    for _name in [k for k in _sys.modules if k == "cli" or k.startswith("cli.")]:
        _sys.modules.pop(_name, None)
    _cli = _importlib.import_module("cli")
    for _name in getattr(_cli, "__all__", ()):
        globals()[_name] = getattr(_cli, _name)
else:
    from cli import *  # noqa: E402, F401, F403

# Explicit private-name re-exports for backward compat
# (cli.translate_md etc. already use cli._shared, so no circular import)
from cli._shared import (  # noqa: E402,F401
    ExitCode,
    _apply_fake_llm_seam,
    ensure_output_dir,
    output_json,
    validate_input_file,
)
from cli.cache import (  # noqa: E402,F401
    CACHE_DIR_NAME,
    _cache_key,
    _clear_ol_cache,
)
from cli.frontmatter import (  # noqa: E402,F401
    _build_xliff_header_note,
    _escape_xml,
    _generate_frontmatter,
    _generate_skip_frontmatter,
    _get_ol_version,
    _validate_lang_code,
)
from cli.translate_md import (  # noqa: E402,F401
    _translate_md_async,
    _translate_units_concurrent,
    translate_md,
)
from cli.translate_xliff import (  # noqa: E402,F401
    _translate_xliff_async,
    _translate_xliff_pipelined,
    translate_xliff,
)
from cli.batch import (  # noqa: E402,F401
    _translate_batch_async,
    extract_warnings,
    translate_batch,
)
from cli.capabilities import capabilities  # noqa: E402,F401
from cli.shield_md import shield_md  # noqa: E402,F401
from cli.unshield_md import unshield_md  # noqa: E402,F401
from cli.extract_terms import extract_terms  # noqa: E402,F401
from cli.add_tm_entries import add_tm_entries  # noqa: E402,F401
from cli.disambiguate import disambiguate  # noqa: E402,F401
from cli.generate_report import generate_report  # noqa: E402,F401
from cli.inspect_config import inspect_config  # noqa: E402,F401
from cli.init import init  # noqa: E402,F401
from cli.doctor import doctor  # noqa: E402,F401
from cli.load_glossary import load_glossary  # noqa: E402,F401
from cli.search_tm import search_tm  # noqa: E402,F401
from cli.translation_status import translation_status  # noqa: E402,F401
from cli.ping import ping  # noqa: E402,F401
from cli.verify_terms import verify_terms  # noqa: E402,F401
from cli.profile_doc import profile_doc  # noqa: E402,F401
from cli.version import version  # noqa: E402,F401

# ---------------------------------------------------------------------------
# Register CLI commands with typer app
#
# B3 (#311): the default surface is thin. Only the translate entry points and
# the MCP-diagnostic commands stay visible in `ol --help`; every other command
# remains registered and callable (existing scripts/tests keep working) but is
# hidden (Click's `hidden=True`). Keep this list in sync with the B3 contract.
# ---------------------------------------------------------------------------
app.command(help="Translate a Markdown file (input MD -> translated MD in the output directory).")(translate_md)
app.command(help="Translate an XLIFF file (writes <target> elements to the output file).")(translate_xliff)
app.command(help="Translate every document in a directory (batch MD/XLIFF -> output directory).")(translate_batch)
app.command(help="Extract OL warning markers from an MD or XLIFF file as structured entries.")(extract_warnings)
app.command()(capabilities)
app.command()(doctor)
app.command()(ping)
app.command()(inspect_config)
app.command()(version)
# Hidden from `ol --help` (still registered/callable) — B3 thin surface.
app.command(hidden=True)(shield_md)
app.command(hidden=True)(unshield_md)
app.command(hidden=True)(extract_terms)
app.command(hidden=True)(add_tm_entries)
app.command(hidden=True)(disambiguate)
app.command(hidden=True)(generate_report)
app.command(hidden=True)(init)
app.command(hidden=True)(load_glossary)
app.command(hidden=True)(search_tm)
app.command(hidden=True)(translation_status)
app.command(hidden=True)(verify_terms)
app.command(hidden=True)(profile_doc)


# ---------------------------------------------------------------------------
# Main callback + entry point
# ---------------------------------------------------------------------------

@app.callback(invoke_without_command=True)
def main(
    version: bool | None = typer.Option(None, "--version", is_eager=True, help="Show version"),
) -> None:
    if version:
        typer.echo(f"ol version {__version__}")
        raise typer.Exit()


def main_entry() -> int:
    from cli._shared import _setup_signal_handler
    _setup_signal_handler()
    app()
    return ExitCode.SUCCESS


if __name__ == "__main__":
    sys.exit(main_entry())
