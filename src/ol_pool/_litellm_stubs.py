"""FAKE_LLM stubs and lazy litellm binding for :mod:`ol_pool.router`.

Extracted from ``router.py`` (B3 / #312) so the router stays focused on the
translation orchestration. This module owns:

* the local ``_Stub*`` exception classes used when ``OMNI_TEST_FAKE_LLM=1``
  (so ``except Timeout:`` clauses stay valid without importing litellm),
* the PEP 562 lazy-name resolver that materializes litellm names on first
  attribute access in real mode,
* the stub binding shared by the import-time fake branch and the lazy path.

The helpers are deliberately stateless: they receive the *router module's*
namespace (and the caller's ready flag), so ``ol_pool.router`` remains the
single owner of ``_litellm_ready`` and every existing patch point
(``ol_pool.router.Router``, ``ol_pool.router.litellm``, ``_Stub*``) keeps
working unchanged.
"""
from __future__ import annotations

import os
from typing import Any, Callable


class _StubLitellmError(Exception):
    """Base stub for litellm exception classes when OMNI_TEST_FAKE_LLM=1."""


class _StubTimeout(_StubLitellmError):
    pass


class _StubAuthenticationError(_StubLitellmError):
    pass


class _StubRateLimitError(_StubLitellmError):
    pass


class _StubRouterRateLimitError(_StubLitellmError):
    pass


class _StubAPIConnectionError(_StubLitellmError):
    pass


class _StubInternalServerError(_StubLitellmError):
    pass


class _StubServiceUnavailableError(_StubLitellmError):
    pass


# OL#223: litellm is LAZY. Importing it at module top level made the MCP
# server pay a ~50s litellm import before it could even answer
# `initialize`/`ping`/`get_capabilities` (import chain
# ol_mcp.tools -> ol_pool.router -> litellm). Instead, the
# names in LAZY_LITELLM_NAMES are materialized on first attribute access
# through the module-level __getattr__ (PEP 562) in router.py: LOAD_GLOBAL
# misses inside router functions (e.g. `except Timeout as e:`) and
# `from ol_pool.router import X` in other modules both route through
# __getattr__, so every existing module-level NAME REFERENCE keeps working
# unchanged — it just imports litellm on first touch.
LAZY_LITELLM_NAMES = frozenset({
    "litellm",
    "APIConnectionError",
    "AuthenticationError",
    "InternalServerError",
    "RateLimitError",
    "ServiceUnavailableError",
    "Timeout",
    "RouterRateLimitError",
    "Router",
})

#: Sentinel for "name not bound yet" (a plain ``None`` is a legitimate stub
#: value, so ``namespace.get(name)`` alone cannot tell them apart).
MISSING: Any = object()


def bind_stub_names(namespace: dict[str, Any]) -> None:
    """Bind the FAKE_LLM stub classes into ``namespace``. Idempotent.

    Shared by the import-time fake branch and by :func:`ensure_litellm` so
    the names are always resolvable no matter when the fake mode was turned
    on (Omni_Localizer#225).
    """
    namespace.update({
        "AuthenticationError": _StubAuthenticationError,
        "RateLimitError": _StubRateLimitError,
        "Timeout": _StubTimeout,
        "RouterRateLimitError": _StubRouterRateLimitError,
        "APIConnectionError": _StubAPIConnectionError,
        "InternalServerError": _StubInternalServerError,
        "ServiceUnavailableError": _StubServiceUnavailableError,
        "Router": None,
        # Direct-call seam for intra-role 429 failover (_direct_acompletion).
        # Tests replace this module attribute with a fake exposing acompletion().
        "litellm": None,
    })


def ensure_litellm(namespace: dict[str, Any], ready: bool) -> bool:
    """Import litellm on first use (OL#223 lazy loading). Idempotent.

    Returns the new ready flag (the caller owns the flag itself).

    In FAKE_LLM mode the stub classes are bound into ``namespace`` and this
    never imports litellm — the binding has to happen HERE (not only in the
    import-time branch) because the module may have been imported in real
    mode and only later run under ``OMNI_TEST_FAKE_LLM=1``
    (Omni_Localizer#225: ``__getattr__`` then hit ``KeyError`` because
    nothing ever put the names into ``globals()``).
    In real mode this performs the import that used to sit at module top
    level, including ``litellm.disable_model_name_normalization = True`` —
    which MUST run before Router init so litellm does not lowercase model
    names (e.g. "openai/MiniMax-M2.7" stays uppercase so MiniMax API
    accepts it).
    """
    if ready:
        return True
    if os.environ.get("OMNI_TEST_FAKE_LLM") == "1":
        bind_stub_names(namespace)
        return True
    try:
        import litellm  # noqa: PLC0415
        from litellm.exceptions import (  # noqa: PLC0415
            APIConnectionError,
            AuthenticationError,
            InternalServerError,
            RateLimitError,
            ServiceUnavailableError,
            Timeout,
        )
        from litellm.types.router import RouterRateLimitError  # noqa: PLC0415
        # Must be set before Router init — prevents litellm from lowercasing model names
        # (e.g. "openai/MiniMax-M2.7" stays uppercase so MiniMax API accepts it)
        litellm.disable_model_name_normalization = True
        from litellm import Router  # noqa: PLC0415
    except (ImportError, ValueError) as exc:
        raise RuntimeError(
            'LLM engine requires the optional extra: '
            'pip install "omni-localizer[llm]"'
        ) from exc
    namespace.update({
        "litellm": litellm,
        "APIConnectionError": APIConnectionError,
        "AuthenticationError": AuthenticationError,
        "InternalServerError": InternalServerError,
        "RateLimitError": RateLimitError,
        "ServiceUnavailableError": ServiceUnavailableError,
        "Timeout": Timeout,
        "RouterRateLimitError": RouterRateLimitError,
        "Router": Router,
    })
    return True


def resolve_lazy_name(
    name: str,
    namespace: dict[str, Any],
    ensure: Callable[[], None],
) -> Any:
    """PEP 562 resolver backing ``ol_pool.router.__getattr__``.

    ``ensure`` is the router's ``_ensure_litellm`` wrapper, so the ready flag
    stays owned by the router module.
    """
    if name in LAZY_LITELLM_NAMES:
        ensure()
        bound = namespace.get(name, MISSING)
        if bound is MISSING:
            # Late-bound namespace (Omni_Localizer#225): never raise
            # KeyError out of a module __getattr__ — fall back to the
            # stub binding, then give up as AttributeError.
            bind_stub_names(namespace)
            bound = namespace.get(name, MISSING)
        if bound is MISSING:
            raise AttributeError(
                f"module {namespace.get('__name__', __name__)!r} "
                f"has no attribute {name!r}"
            )
        return bound
    raise AttributeError(
        f"module {namespace.get('__name__', __name__)!r} "
        f"has no attribute {name!r}"
    )
