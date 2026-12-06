"""Namespaced quality-gate markers shared by every gate caller (issue #252).

The OL#56 gates are best-effort: a gate that *warns* must never fail the
translation, so its ``OL_WARN: <CODE>`` strings flow into the caller's
``warnings`` unchanged. But a gate pass that never *executed* used to leave
``warnings`` empty — byte-identical to "the gates ran and everything
passed". ``ol_mcp/gates.py`` closed that gap for the MCP tools (issue #115);
``ol_batch`` kept swallowing gate exceptions into a log line and returning
``[]`` (issue #252).

This module owns the single spelling of those markers so the MCP layer and
the batch processor cannot drift apart. It lives in ``ol_config`` because
both layers already depend on that neutral package — ``ol_batch`` must not
import ``ol_mcp``, whose dependency set is much heavier.

Distinguish three outcomes, never collapse them:

* no marker and no warnings — the gates ran and found nothing;
* ``OL_GATES_NOT_RUN: <reason>`` — the caller asked for gates and they
  never ran (config missing, config invalid, or the invocation raised);
* ``OL_GATES_SKIPPED: <reason>`` — the caller explicitly opted out.
"""

from __future__ import annotations

# Namespaced ``warnings`` markers, so a caller can filter for them without
# matching on free text. Kept distinct from each other so an explicit
# opt-out never reads like a failure.
NOT_RUN_MARKER = "OL_GATES_NOT_RUN"
SKIPPED_MARKER = "OL_GATES_SKIPPED"


def not_run_warning(reason: str) -> str:
    """The ``warnings`` entry for a gate pass that never executed."""
    return f"{NOT_RUN_MARKER}: {reason}"
