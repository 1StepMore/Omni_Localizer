"""Lazy handle to structlog.

``structlog.dev`` pulls in the whole rendering stack (``rich.pretty``,
``structlog.processors``, ``structlog.tracebacks``) at import time. A CLI
that only prints ``--help`` should not pay for that, so the logging package
imports structlog through this module only when logging is actually used.
"""
from __future__ import annotations

from typing import Any

_structlog: Any = None


def get_structlog() -> Any:
    """Return the structlog module, importing it on first use."""
    global _structlog
    if _structlog is None:
        import structlog

        _structlog = structlog
    return _structlog
