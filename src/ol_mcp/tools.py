"""MCP tools for Omni-Localizer.

All tools are async functions that wrap existing OL infrastructure.
Each tool returns a dict with consistent success/warnings structure for
agent-friendly error handling.

Phase 1.4 rewrite: replaced ``mcp.server.fastmcp.FastMCP`` (which has a
stdin-handshake stdio bug in this environment) with the standard
``mcp.server.Server`` + ``stdio_server()`` pattern that the minimal
test (``tests/mcp/test_minimal_stdio.py``) verified works.
"""
from __future__ import annotations

import asyncio
import inspect
import json
import logging
import os
from typing import Any, Awaitable, Callable

_logger = logging.getLogger(__name__)

from mcp.server import Server
from mcp.types import (
    CallToolRequestParams,
    CallToolResult,
    ListToolsResult,
    TextContent,
    Tool,
)
from pydantic import BaseModel, Field

from ol_mcp.auth import auth_failure_response, check_auth
from ol_mcp.metrics import (
    STATUS_AUTH_FAILED as _OL_STATUS_AUTH_FAILED,
    STATUS_ERROR as _OL_STATUS_ERROR,
    STATUS_RATE_LIMITED as _OL_STATUS_RATE_LIMITED,
    STATUS_SUCCESS as _OL_STATUS_SUCCESS,
    record_request_from_arguments,
    time_block as _ol_metrics_timer,
)
from ol_mcp.tracing import (
    set_span_status as _ol_tracing_set_status,
    start_call_tool_span as _ol_tracing_start_span,
    inject_traceparent as _ol_tracing_inject_traceparent,
)
from ol_mcp.rate_limiter import check_rate_limit, rate_limit_failure_response
from ol_mcp.task_tracker import InMemoryTaskTracker
from ol_mcp._errors import mcp_error_boundary  # noqa: F401  (re-export for submodules)


# ---------------------------------------------------------------------------
# Wave 0.2 (OL#13): Standardized MCP response helpers
# ---------------------------------------------------------------------------


def _error_response(code: str, message: str, **extra: Any) -> dict:
    """Standardized error response per cross-repo MCP response spec.

    Shape: ``{success: false, error: {code, message}}`` plus backward-compat
    top-level ``error_code`` and ``message`` fields.
    """
    from ol_mcp._errors import fix_hint_for

    fix_hint, retryable = fix_hint_for(code)
    resp: dict[str, Any] = {
        "success": False,
        "error": {
            "code": code,
            "message": message,
            "fix_hint": fix_hint,
            "retryable": retryable,
        },
        "error_code": code,
        "message": message,
    }
    resp.update(extra)
    return resp


def _success_response(content: dict) -> dict:
    """Standardized success response wrapping payload under ``content``.

    Shape: ``{success: true, content: {…}}``
    """
    return {"success": True, "content": content}


# Module-level shared executor for _resolve_async to avoid thread leaks
# and deadlocks. Wave 4 (L-C5): one executor shared across all callers
# instead of creating a new ThreadPoolExecutor(max_workers=1) per coroutine.
import concurrent.futures as _concurrent_futures
_shared_executor = _concurrent_futures.ThreadPoolExecutor(
    max_workers=4, thread_name_prefix="ol_resolve_async",
)


def _resolve_async(result):
    """Resolve a potentially async result.

    ModelPool.translate is async in production but tests mock it with a sync
    function that returns a string. This helper handles both shapes.

    Wave 4 (L-C5): uses a module-level shared ThreadPoolExecutor instead of
    creating a new one per coroutine, preventing thread leaks and deadlocks.
    """
    if asyncio.iscoroutine(result):
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            loop = None
        if loop is not None and loop.is_running():
            def _runner():
                new_loop = asyncio.new_event_loop()
                try:
                    return new_loop.run_until_complete(result)
                finally:
                    new_loop.close()
            return _shared_executor.submit(_runner).result()
        if loop is not None:
            return loop.run_until_complete(result)
        return asyncio.run(result)
    return result


# ---------------------------------------------------------------------------
# Wave 0.5 (OL#12): Async task tracker singleton
# ---------------------------------------------------------------------------

_task_tracker = InMemoryTaskTracker()


# ---------------------------------------------------------------------------
# Tool registry
# ---------------------------------------------------------------------------
#
# Phase 1.4: the SDK's ``mcp.server.fastmcp.FastMCP`` swallows the first
# JSON-RPC handshake on stdio in this environment. The minimal
# ``tests/mcp/test_minimal_stdio.py`` reference test confirmed the
# lower-level ``mcp.server.Server`` + ``stdio_server()`` pattern works
# correctly, so we use it instead. Tool implementations are unchanged;
# the dispatch happens in ``_list_tools()`` / ``_call_tool()`` below.
#
# mcp 2.x removed the ``@server.list_tools()`` / ``@server.call_tool()``
# decorators in favour of callbacks passed to ``Server(...)``. The plain
# ``_list_tools()`` / ``_call_tool()`` functions are kept as the in-process
# contract; the ``_on_*`` adapters below are the 2.x wire entry points.

# (callable, pydantic input model, description) — one entry per tool.
TOOL_REGISTRY: dict[str, tuple[Callable[..., Awaitable[str] | str], type[BaseModel], str]] = {}


def _register_tool(
    name: str,
    input_model: type[BaseModel],
    description: str,
) -> Callable[[Callable[..., Any]], Callable[..., Any]]:
    """Decorator: wrap a tool function and register it for MCP dispatch.

    The wrapped function still matches the underlying callable (so direct
    in-process callers like ``tests/test_ol_mcp.py`` work unchanged). MCP
    dispatch goes through the registry, which feeds the ``list_tools()``
    and ``call_tool()`` handlers below.
    """

    def decorator(fn: Callable[..., Any]) -> Callable[..., Any]:
        TOOL_REGISTRY[name] = (fn, input_model, description)
        return fn

    return decorator


# ---------------------------------------------------------------------------
# Input models (unchanged from Phase 1.3)
# ---------------------------------------------------------------------------


# Shared MCP auth field description (kept short — MCP surface tax).
_MCP_AUTH_DESC = "MCP auth secret (MCP_SHARED_SECRET)"


class TranslateInput(BaseModel):
    """Input for translate_md_text."""

    content: str = Field(description="Markdown text")
    source_lang: str = Field(description="Source language")
    target_lang: str = Field(description="Target language")
    glossary_path: str | None = Field(default=None, description="JSON glossary file")
    config_path: str | None = Field(default=None, description="LLM config path")
    add_frontmatter: bool = Field(default=False, description="Add YAML frontmatter")
    glossary_max_terms: int = Field(
        default=5, ge=1, le=50,
        description="Max glossary terms per unit",
    )
    no_glossary: bool = Field(
        default=False,
        description="Disable glossary injection",
    )
    no_restoration: bool = Field(
        default=False,
        description="Skip placeholder restoration",
    )
    styleguide_path: str | None = Field(
        default=None,
        description="StyleGuide JSON path (ol profile-doc)",
    )
    no_styleguide: bool = Field(
        default=False,
        description="Skip StyleGuide injection",
    )
    polish: bool = Field(
        default=False,
        description="Consistency pass after translation",
    )
    no_quality_gates: bool = Field(
        default=False,
        description="Skip quality gates; response status='skipped'",
    )
    shared_secret: str | None = Field(default=None, description=_MCP_AUTH_DESC)
    traceparent: str | None = Field(
        default=None,
        description="W3C traceparent",
    )
    async_mode: bool = Field(
        default=False,
        description="Return request_id; translate in background",
    )


class LoadGlossaryInput(BaseModel):
    """Input for load_glossary."""

    path: str = Field(description="JSON glossary file")
    config_dir: str | None = Field(default=None, description="Base dir for relative paths")
    shared_secret: str | None = Field(default=None, description=_MCP_AUTH_DESC)


class GetRelevantTermsInput(BaseModel):
    """Input for get_relevant_terms."""

    text: str = Field(description="Source text")
    glossary: dict[str, dict[str, Any]] = Field(description="Glossary dict (from load_glossary)")
    top_k: int = Field(default=5, description="Max terms to return")
    shared_secret: str | None = Field(default=None, description=_MCP_AUTH_DESC)


class SearchTMInput(BaseModel):
    """Input for search_tm."""

    source_text: str = Field(description="Text to search")
    tmx_path: str = Field(description="TMX file path")
    threshold: float = Field(default=0.85, description="Min similarity (0-1)")
    source_lang: str = Field(default="en", description="Source language")
    target_lang: str = Field(default="zh", description="Target language")
    shared_secret: str | None = Field(default=None, description=_MCP_AUTH_DESC)


class BatchTranslateInput(BaseModel):
    """Input for batch_translate_texts."""

    texts: list[str] = Field(description="Markdown texts to translate")
    source_lang: str = Field(description="Source language")
    target_lang: str = Field(description="Target language")
    glossary_path: str | None = Field(default=None, description="JSON glossary file")
    concurrency: int = Field(default=5, description="Max parallel translations")
    shared_secret: str | None = Field(default=None, description=_MCP_AUTH_DESC)


class TranslateXliffInput(BaseModel):
    """Input for translate_xliff."""

    input_path: str = Field(description="Input XLIFF path")
    output_path: str | None = Field(default=None, description="Output XLIFF path; None = overwrite source")
    source_lang: str = Field(default="zh", description="Source language")
    target_lang: str = Field(default="en", description="Target language")
    glossary_path: str | None = Field(default=None, description="JSON glossary file")
    styleguide_path: str | None = Field(
        default=None,
        description="StyleGuide JSON path (ol profile-doc)",
    )
    polish: bool = Field(
        default=False,
        description="Consistency pass after translation",
    )
    config_path: str | None = Field(default=None, description="LLM config path")
    no_quality_gates: bool = Field(
        default=False,
        description="Skip quality gates; response status='skipped'",
    )
    shared_secret: str | None = Field(default=None, description=_MCP_AUTH_DESC)
    traceparent: str | None = Field(
        default=None,
        description="W3C traceparent",
    )
    async_mode: bool = Field(
        default=False,
        description="Return request_id; translate in background",
    )


class GetTranslationStatusInput(BaseModel):
    """Input for get_translation_status."""

    request_id: str = Field(description="request_id from an async call")
    shared_secret: str | None = Field(default=None, description=_MCP_AUTH_DESC)


# ---------------------------------------------------------------------------
# Inputs for new tools (Tier 1 + Tier 2 expose plan)
# ---------------------------------------------------------------------------


class ExtractTermsInput(BaseModel):
    """Input for extract_terms."""

    texts: list[str] = Field(description="Source texts")
    top_n: int = Field(default=20, ge=1, le=100, description="Max terms to return")
    language: str | None = Field(
        default=None,
        description="Language hint: auto (None), en, zh, ja. None = detect from text.",
    )
    shared_secret: str | None = Field(default=None, description=_MCP_AUTH_DESC)


class ExtractWarningsInput(BaseModel):
    """Input for extract_warnings."""

    file_path: str = Field(description="MD or XLIFF file path")
    shared_secret: str | None = Field(default=None, description=_MCP_AUTH_DESC)


class TranslateFileInput(BaseModel):
    """Input for translate_file (Issue #37: file-based OPP→OL→ORF end-to-end)."""

    file_path: str = Field(description="Source document path (DOCX, PPTX…)")
    source_lang: str = Field(description="Source language (e.g. en, zh)")
    target_lang: str = Field(description="Target language")
    output_format: str = Field(
        default="docx", description="ORF backfill output format (docx, pptx, html)"
    )
    output_dir: str | None = Field(
        default=None, description="Output dir (default: input parent)"
    )
    pipeline: str | None = Field(
        default=None, description="Force 'md' or 'xliff' (default: auto)"
    )
    glossary_path: str | None = Field(default=None, description="JSON glossary file")
    config_path: str | None = Field(default=None, description="OL config YAML path")
    keep_temp: bool = Field(default=False, description="Keep temp files on success")
    shared_secret: str | None = Field(default=None, description="MCP auth secret")
    traceparent: str | None = Field(default=None, description="W3C traceparent")
    timeout: int = Field(
        default=300,
        ge=1,
        le=3600,
        description="Per-step subprocess timeout (s); default 300, max 3600",
    )


class TMEntry(BaseModel):
    """Single entry for add_tm_entries."""

    source: str = Field(description="Source text")
    target: str = Field(description="Target translation")
    source_lang: str = Field(description="Source language (e.g. 'en')")
    target_lang: str = Field(description="Target language (e.g. 'zh')")


class TMAddInput(BaseModel):
    """Input for add_tm_entries."""

    tmx_path: str = Field(description="TMX file path (created if missing)")
    entries: list[TMEntry] = Field(description="Translation entries to add")
    shared_secret: str | None = Field(default=None, description=_MCP_AUTH_DESC)


class ShieldMdInput(BaseModel):
    """Input for shield_md_text."""

    content: str = Field(description="Markdown text")
    shared_secret: str | None = Field(default=None, description=_MCP_AUTH_DESC)


class UnshieldMdInput(BaseModel):
    """Input for unshield_md_text."""

    content: str = Field(description="Translated markdown with [OL:...] markers")
    shield_map: dict[str, str] = Field(description="shield_map from shield_md_text")
    shared_secret: str | None = Field(default=None, description=_MCP_AUTH_DESC)


class WarningEntryDict(BaseModel):
    """Single warning entry for generate_report."""

    file_path: str = ""
    line_number: int = 0
    warning_type: str = ""
    severity: str = "medium"
    model: str = ""
    cost: float = 0.0
    source_text: str = ""
    target_text: str = ""
    reference: str = ""


class ModelCostEntryDict(BaseModel):
    """Single model cost entry for generate_report."""

    model_name: str
    prompt_tokens: int = 0
    completion_tokens: int = 0
    cost_per_1k_tokens: float = 0.0


class GenerateReportInput(BaseModel):
    """Input for generate_report."""

    output_dir: str = Field(description="Dir for report.html/report.csv")
    job_id: str = Field(description="Job id (report filenames)")
    force: bool = Field(default=False, description="Overwrite existing reports")
    warnings: list[WarningEntryDict] = Field(default_factory=list, description="Warning entries")
    model_costs: list[ModelCostEntryDict] = Field(default_factory=list, description="Model cost entries")
    config_dir: str | None = Field(default=None, description="Base dir for relative paths")
    shared_secret: str | None = Field(default=None, description=_MCP_AUTH_DESC)


class InspectConfigInput(BaseModel):
    """Input for inspect_config."""

    config_path: str | None = Field(default=None, description="YAML config path (default: OL_CONFIG_PATH or config/default.yaml)")
    shared_secret: str | None = Field(default=None, description=_MCP_AUTH_DESC)


class DisambiguateInput(BaseModel):
    """Input for disambiguate."""

    text: str = Field(description="Source text")
    glossary: dict[str, dict[str, Any]] = Field(description="Glossary dict (from load_glossary)")
    shared_secret: str | None = Field(default=None, description=_MCP_AUTH_DESC)


class VerifyTermsInput(BaseModel):
    """Input for verify_terms."""

    source: str = Field(description="Original source text")
    target: str = Field(description="Translated target text")
    glossary: dict[str, dict[str, Any]] | None = Field(
        default=None,
        description="Inline glossary dict (from load_glossary); overrides glossary_path",
    )
    glossary_path: str | None = Field(
        default=None,
        description="JSON glossary path",
    )
    confidence_threshold: float = Field(
        default=0.7,
        ge=0.0, le=1.0,
        description="Min term confidence for main checks (0-1)",
    )
    source_lang: str = Field(default="en", description="Source language")
    target_lang: str = Field(default="zh", description="Target language")
    shared_secret: str | None = Field(default=None, description="MCP auth secret")


class ProfileDocInput(BaseModel):
    """Input for profile_doc."""

    content: str = Field(description="Document content")
    source_lang: str = Field(default="en", description="Source language (e.g. 'en', 'zh')")
    config_path: str | None = Field(
        default=None,
        description="OL YAML config path",
    )
    use_cache: bool = Field(
        default=True,
        description="Use the in-process profile cache",
    )
    shared_secret: str | None = Field(default=None, description="MCP auth secret")


# ---------------------------------------------------------------------------
# Internal helpers
# ---------------------------------------------------------------------------


def _get_config_path(config_path: str | None) -> str:
    """Resolve config path: explicit param > env var > resolver default.

    The fallback MUST go through :func:`ol_config.resolver.resolve_config_path`
    rather than a cwd-relative ``config/default.yaml`` literal. The literal
    predates OL#210 and quietly re-introduced the cwd-relative default that the
    resolver's level-4 fix removed, so every ``ol_mcp.tools.*`` call made from
    outside ``Omni_Localizer/`` (e.g. the suite's tier-2 python steps, cwd =
    suite root) died with ``Config file not found: config\\default.yaml``.
    """
    if config_path:
        return config_path
    env_path = os.environ.get("OL_CONFIG_PATH")
    if env_path:
        return env_path
    # Deferred import: this module must stay free of the pydantic/litellm
    # heavy imports on the fail-fast path (see ol_config.resolver docstring).
    from ol_config.resolver import resolve_config_path

    return str(resolve_config_path(None))


# ---------------------------------------------------------------------------
# ping — no Pydantic model, no @mcp_error_boundary
# ---------------------------------------------------------------------------
#
# The signature is positional-and-optional ``auth_token=None``; the MCP
# list_tools / call_tool dispatch below wraps it in a 0-arg schema and
# forwards ``auth_token`` from the JSON-RPC arguments.

async def _ping(auth_token: str | None = None) -> str:
    """Health check endpoint. Returns module name and version."""
    # H5: token bucket rate limiter
    rate_ok, rate_err = check_rate_limit()
    if not rate_ok:
        return json.dumps(rate_limit_failure_response(), ensure_ascii=False)
    # 2026-06-18 round 16 Phase A4: MCP shared-secret auth.
    auth_ok, _ = check_auth(auth_token)
    if not auth_ok:
        return json.dumps(auth_failure_response(), ensure_ascii=False)
    from ol_mcp import __version__ as _ol_version
    return json.dumps(
        _success_response({"module": "ol", "version": _ol_version}),
        ensure_ascii=False,
    )


# Register ping separately because it has no Pydantic input model.
TOOL_REGISTRY["ping"] = (
    _ping,
    None,
    "Health check.",
)


# Backwards-compatible alias for the in-process caller contract.
# (tests/test_ol_mcp.py, tests/observability/test_mcp_health.py)
async def ping(auth_token: str | None = None) -> str:
    return await _ping(auth_token)


# ---------------------------------------------------------------------------
# MCP dispatch handlers (list_tools / call_tool)
# ---------------------------------------------------------------------------


def _tool_input_schema(input_model: type[BaseModel] | None) -> dict[str, Any]:
    """Build a JSON Schema for an MCP tool.

    For Pydantic-typed tools, derive the schema from the model. For
    ping (no model), declare a 0-arg schema with an optional
    ``auth_token`` field.
    """
    if input_model is not None:
        return input_model.model_json_schema()
    return {
        "type": "object",
        "properties": {
            "auth_token": {
                "type": "string",
                "description": _MCP_AUTH_DESC,
            },
        },
        "required": [],
    }


class _Tool(Tool):
    """``mcp.types.Tool`` with the 1.x camelCase attribute name.

    mcp 2.x renamed the model field to ``input_schema`` while keeping the
    wire alias (``inputSchema``). In-process callers read
    ``tool.inputSchema`` directly, so expose it as a read-only property.
    The serialised wire shape is unchanged.
    """

    @property
    def inputSchema(self) -> dict[str, Any]:  # noqa: N802 (MCP wire name)
        return self.input_schema


async def _list_tools() -> list[Tool]:
    """Return the list of registered OL MCP tools."""
    tools: list[Tool] = []
    for name, (_fn, input_model, description) in TOOL_REGISTRY.items():
        tools.append(
            _Tool(
                name=name,
                description=description,
                inputSchema=_tool_input_schema(input_model),
            )
        )
    return tools


async def _on_list_tools(_ctx: Any, _params: Any) -> ListToolsResult:
    """mcp 2.x callback: wrap ``_list_tools`` in a ``ListToolsResult``."""
    return ListToolsResult(tools=await _list_tools())


async def _invoke_tool(fn: Callable[..., Any], arguments: dict[str, Any]) -> list[TextContent]:
    """Call a registered tool, validating arguments against its Pydantic model.

    The wrapped function may be sync (e.g. ``batch_translate_texts``) or
    async (all others). Always returns a single TextContent whose text
    is the JSON string the function produced, matching the OL tool
    contract (``str`` out).
    """
    _fn, input_model, _desc = TOOL_REGISTRY[fn.__name__] if fn.__name__ in TOOL_REGISTRY else (None, None, None)

    if input_model is not None:
        try:
            params_obj = input_model.model_validate(arguments or {})
        except Exception as e:  # expected — return error response for invalid input
            err = json.dumps(
                _error_response("OL_INVALID_INPUT", f"Invalid arguments: {e}"),
                ensure_ascii=False,
            )
            return [TextContent(type="text", text=err)]
        result = fn(params_obj)
    else:
        # ping: pass auth_token (may be absent) as a kwarg.
        result = fn(**(arguments or {}))

    if inspect.iscoroutine(result):
        result = await result

    # Tools return JSON strings; surface verbatim.
    return [TextContent(type="text", text=str(result))]


async def _call_tool(name: str, arguments: dict[str, Any]) -> list[TextContent]:
    """Dispatch an MCP tool call by name."""
    if name not in TOOL_REGISTRY:
        record_request_from_arguments(
            name, arguments, _OL_STATUS_ERROR, 0.0,
        )
        with _ol_tracing_start_span(name, arguments) as _span:
            _ol_tracing_set_status(_span, "error", error_code="OL_UNKNOWN_TOOL")
        err = json.dumps(
            _error_response("OL_UNKNOWN_TOOL", f"Unknown tool: {name}"),
            ensure_ascii=False,
        )
        return [TextContent(type="text", text=err)]

    fn, _input_model, _desc = TOOL_REGISTRY[name]
    timer = _ol_metrics_timer()
    _traceparent_arg = (arguments or {}).get("traceparent")
    with _ol_tracing_start_span(name, arguments, traceparent=_traceparent_arg) as _span:
        result_blocks = await _invoke_tool(fn, arguments or {})
        try:
            payload = json.loads(result_blocks[0].text) if result_blocks else {}
        except Exception:  # expected — fallback payload on JSON parse failure
            payload = {}
        if name in ("translate_md_text", "translate_xliff") and isinstance(payload, dict):
            tp = _ol_tracing_inject_traceparent(_span)
            if tp is not None:
                payload["traceparent"] = tp
                result_blocks = [TextContent(
                    type="text", text=json.dumps(payload, ensure_ascii=False),
                )]
        status = _ol_classify_status(payload)
        record_request_from_arguments(
            name, arguments, status, timer.seconds(),
        )
        _ol_tracing_set_status(
            _span, status,
            error_code=payload.get("error_code") if isinstance(payload, dict) else None,
            duration_ms=timer.seconds() * 1000.0,
        )
        return result_blocks


async def _on_call_tool(
    _ctx: Any, params: CallToolRequestParams,
) -> CallToolResult:
    """mcp 2.x callback: wrap ``_call_tool`` in a ``CallToolResult``.

    Exceptions are converted to an ``isError=True`` result, matching the
    1.x ``raise_exceptions=False`` behaviour that ``server.py`` relies on.
    """
    try:
        content = await _call_tool(params.name, params.arguments or {})
        return CallToolResult(content=content, is_error=False)
    except Exception as exc:
        # e2e suite hardening gate (tests/test_no_broad_except.py) requires a
        # broad except to be visible: log it, then hand the caller the isError
        # result (1.x's raise_exceptions=False logged it too).
        _logger.exception("Unhandled error in tool %s", params.name)
        return CallToolResult(
            content=[TextContent(type="text", text=f"{type(exc).__name__}: {exc}")],
            is_error=True,
        )


mcp = Server(
    "ol-mcp",
    on_list_tools=_on_list_tools,
    on_call_tool=_on_call_tool,
)


def _ol_classify_status(payload: Any) -> str:
    if not isinstance(payload, dict):
        return _OL_STATUS_ERROR
    if payload.get("success") is True:
        return _OL_STATUS_SUCCESS
    code = payload.get("error_code")
    if code == "OL_RATE_LIMITED" or code == "RATE_LIMITED":
        return _OL_STATUS_RATE_LIMITED
    if code == "AUTH_FAILED":
        return _OL_STATUS_AUTH_FAILED
    return _OL_STATUS_ERROR


# ---------------------------------------------------------------------------
# Import tool implementations — triggers @_register_tool decorators
# ---------------------------------------------------------------------------
from ol_mcp.translate_md import translate_md_text  # noqa: E402, F401
from ol_mcp.glossary import load_glossary, get_relevant_terms  # noqa: E402, F401
from ol_mcp.tm import search_tm  # noqa: E402, F401
from ol_mcp.translate_file import translate_file  # noqa: E402, F401  (Issue #37)
from ol_mcp.extract_terms import extract_terms  # noqa: E402, F401
from ol_mcp.tm_add import add_tm_entries  # noqa: E402, F401
from ol_mcp.shield_text import shield_md_text, unshield_md_text  # noqa: E402, F401
from ol_mcp.generate_report import generate_report  # noqa: E402, F401
from ol_mcp.inspect_config import inspect_config  # noqa: E402, F401
from ol_mcp.disambiguate import disambiguate  # noqa: E402, F401
from ol_mcp.get_capabilities import get_capabilities  # noqa: E402, F401
from ol_mcp.extract_warnings import extract_warnings  # noqa: E402, F401
from ol_mcp.batch_translate import batch_translate_texts  # noqa: E402, F401
from ol_mcp.translate_xliff import translate_xliff, get_translation_status  # noqa: E402, F401
from ol_mcp.verify_terms import verify_terms  # noqa: E402, F401
from ol_mcp.profile_doc import profile_doc  # noqa: E402, F401

# Register get_capabilities (no Pydantic model — static info tool).
# Done after the import above so the symbol is bound.
TOOL_REGISTRY["get_capabilities"] = (
    get_capabilities,
    None,
    "Return OL capabilities: roles, language pairs, tools.",
)

# The TOOL_REGISTRY is now populated with all tools.

__all__ = [
    "mcp",
    "TOOL_REGISTRY",
    "_task_tracker",
    "TranslateInput",
    "LoadGlossaryInput",
    "GetRelevantTermsInput",
    "SearchTMInput",
    "BatchTranslateInput",
    "TranslateXliffInput",
    "GetTranslationStatusInput",
    "ExtractTermsInput",
    "TMAddInput",
    "TMEntry",
    "ShieldMdInput",
    "UnshieldMdInput",
    "GenerateReportInput",
    "InspectConfigInput",
    "DisambiguateInput",
    "VerifyTermsInput",
    "ProfileDocInput",
    "TranslateFileInput",  # Issue #37
    "translate_md_text",
    "load_glossary",
    "get_relevant_terms",
    "search_tm",
    "batch_translate_texts",
    "translate_xliff",
    "get_translation_status",
    "extract_terms",
    "add_tm_entries",
    "shield_md_text",
    "unshield_md_text",
    "generate_report",
    "inspect_config",
    "disambiguate",
    "verify_terms",
    "profile_doc",
    "translate_file",  # Issue #37
    "ping",
    "get_capabilities",
    "extract_warnings",
]
