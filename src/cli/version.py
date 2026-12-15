"""Version utilities for OL CLI."""
from __future__ import annotations

import typer


def _print_version() -> None:
    """Print the OL version in the canonical `ol version X.Y.Z` form."""
    from ol_cli import __version__

    typer.echo(f"ol version {__version__}")


def version_callback(value: bool) -> None:
    """Handle --version flag."""
    if value:
        _print_version()
        raise typer.Exit()


def version() -> None:
    """Show the installed OL version."""
    _print_version()
