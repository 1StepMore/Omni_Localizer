"""BYOM agent engine for translation (issue #334, M9 WP5).

``engine=agent`` (default, issue #336) has the harness write the answers: every
translation request is
hashed into a stable ``req_id``, looked up in the answers JSONL, and if it is
missing a material-pack line is appended to the plan JSONL and a
:class:`ByomPendingError` is raised so the CLI can print ``pending=N`` and
exit 4. ``engine=llm`` selects the model-pool path (optional extra ``[llm]``).

Env vars (CLI flags ``--engine`` / ``--plan`` / ``--answers`` win):

- ``OL_LLM_ENGINE``  — ``agent`` (default) or ``llm``
- ``OL_LLM_PLAN``    — plan JSONL path (one JSON line per pending request)
- ``OL_LLM_ANSWERS`` — answers JSONL path (``{req_id, text}`` lines)
"""
from __future__ import annotations

import hashlib
import importlib.util
import json
import os
import sys
import threading
from pathlib import Path
from typing import Any

from ol_logging.core import get_logger

logger = get_logger("pool")

ENGINE_ENV = "OL_LLM_ENGINE"
PLAN_ENV = "OL_LLM_PLAN"
ANSWERS_ENV = "OL_LLM_ANSWERS"

AGENT = "agent"
LLM = "llm"

LLM_EXTRA_MESSAGE = (
    'LLM engine requires the optional extra: pip install "omni-localizer[llm]"'
)

_TRANSLATION_SCHEMA: dict[str, Any] = {
    "type": "object",
    "required": ["req_id", "text"],
    "properties": {
        "req_id": {"type": "string"},
        "text": {"type": "string"},
    },
}


class ByomPendingError(Exception):
    """Raised when engine=agent has no answer for a translation request."""

    def __init__(self, message: str, req_ids: list[str] | None = None) -> None:
        super().__init__(message)
        self.req_ids: list[str] = list(req_ids or [])


class _AgentState:
    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.answers_by_id: dict[str, str] = {}
        self.answers_loaded_from: str | None = None
        self.answers_loaded = False
        self.pending_ids: set[str] = set()
        self.emitted_plan_ids: set[str] = set()


_configured_engine: str | None = None
_plan_path: str | None = None
_answers_path: str | None = None
_state = _AgentState()


def configure(
    engine: str | None = None,
    plan_path: str | None = None,
    answers_path: str | None = None,
) -> None:
    """Set the active engine + plan/answers paths and reset run state.

    Called by the CLI entry points for every invocation (so a long-lived
    process / test runner never leaks a previous run's answers or plan).
    """
    global _configured_engine, _plan_path, _answers_path, _state
    _configured_engine = (engine or "").strip().lower() or None
    _plan_path = str(plan_path) if plan_path else None
    _answers_path = str(answers_path) if answers_path else None
    _state = _AgentState()


def reset() -> None:
    configure(None, None, None)


def normalize_engine(value: str | None) -> str:
    raw = (value or "").strip().lower()
    if not raw:
        return AGENT
    if raw not in (LLM, AGENT):
        raise ValueError(
            f"Unknown engine {value!r}: expected '{LLM}' or '{AGENT}'"
        )
    return raw


def get_engine() -> str:
    if _configured_engine is not None:
        return _configured_engine
    try:
        return normalize_engine(os.environ.get(ENGINE_ENV, AGENT))
    except ValueError:
        return AGENT


def litellm_available() -> bool:
    """Return True when ``litellm`` is installed (or already loaded/stubbed)."""
    if "litellm" in sys.modules:
        return sys.modules["litellm"] is not None
    try:
        return importlib.util.find_spec("litellm") is not None
    except (ImportError, ValueError):
        return False


def is_agent_engine() -> bool:
    return get_engine() == AGENT


def get_plan_path() -> str | None:
    if _plan_path:
        return _plan_path
    env = os.environ.get(PLAN_ENV)
    return env or None


def get_answers_path() -> str | None:
    if _answers_path:
        return _answers_path
    env = os.environ.get(ANSWERS_ENV)
    return env or None


def pending_count() -> int:
    return len(_state.pending_ids)


def pending_req_ids() -> list[str]:
    return sorted(_state.pending_ids)


def clear_pending() -> None:
    _state.pending_ids.clear()


def stable_req_id(kind: str, params: Any) -> str:
    """Stable request id from the request material (hash of canonical JSON)."""
    canonical = json.dumps(
        {"kind": kind, "params": params},
        sort_keys=True,
        ensure_ascii=False,
        separators=(",", ":"),
        default=str,
    )
    digest = hashlib.sha256(canonical.encode("utf-8")).hexdigest()
    return digest[:16]


def _load_answers(answers_path: str | None) -> dict[str, str]:
    if not answers_path:
        return {}
    with _state.lock:
        if (
            _state.answers_loaded
            and _state.answers_loaded_from == answers_path
        ):
            return _state.answers_by_id
        loaded: dict[str, str] = {}
        path = Path(answers_path)
        if path.is_file():
            try:
                lines = path.read_text(encoding="utf-8").splitlines()
            except OSError as exc:
                logger.warning("BYOM answers file unreadable: %s", exc)
                lines = []
            for lineno, line in enumerate(lines, start=1):
                stripped = line.strip()
                if not stripped:
                    continue
                try:
                    record = json.loads(stripped)
                except json.JSONDecodeError as exc:
                    logger.warning(
                        "BYOM answers line %d is not valid JSON: %s",
                        lineno, exc,
                    )
                    continue
                if not isinstance(record, dict):
                    continue
                req_id = record.get("req_id") or record.get("id")
                text = record.get("text")
                if text is None:
                    text = record.get("translation")
                if not isinstance(req_id, str) or not isinstance(text, str):
                    logger.warning(
                        "BYOM answers line %d lacks string req_id/text; skipped",
                        lineno,
                    )
                    continue
                loaded[req_id] = text
        _state.answers_by_id = loaded
        _state.answers_loaded_from = answers_path
        _state.answers_loaded = True
        return loaded


def _glossary_hits(glossary: Any, text: str) -> list[dict[str, Any]]:
    if glossary is None:
        return []
    try:
        if hasattr(glossary, "find_relevant"):
            matched = glossary.find_relevant(text, max_terms=5)
            return [
                {"source": src, "targets": list(tgts)}
                for src, tgts in matched
            ]
    except Exception as exc:  # expected — material pack is best-effort
        logger.debug("BYOM glossary material extraction failed: %s", exc)
    return []


def _write_plan_line(record: dict[str, Any]) -> None:
    plan_path = get_plan_path()
    if not plan_path:
        logger.warning(
            "BYOM pending request %s but no plan path configured "
            "(set --plan or OL_LLM_PLAN)",
            record.get("req_id"),
        )
        return
    req_id = record["req_id"]
    with _state.lock:
        if req_id in _state.emitted_plan_ids:
            return
        path = Path(plan_path)
        try:
            if path.parent and str(path.parent) not in ("", "."):
                path.parent.mkdir(parents=True, exist_ok=True)
            with path.open("a", encoding="utf-8") as handle:
                handle.write(
                    json.dumps(record, ensure_ascii=False) + "\n",
                )
        except OSError as exc:
            logger.warning("BYOM plan write failed: %s", exc)
            return
        _state.emitted_plan_ids.add(req_id)


def resolve_translation(
    *,
    text: str,
    source_lang: str,
    target_lang: str,
    messages: list[dict[str, str]],
    context: dict[str, Any] | str | None = None,
    glossary: Any = None,
    temperature: float = 0.0,
    extra_instruction: str | None = None,
    system_message_override: str | None = None,
) -> str:
    """Return the harness answer for a translation request, or plan + pending."""
    id_params: dict[str, Any] = {
        "source_lang": source_lang,
        "target_lang": target_lang,
        "temperature": temperature,
        "text": text,
        "messages": messages,
        "extra_instruction": extra_instruction or "",
        "system_message_override": system_message_override or "",
    }
    req_id = stable_req_id("translation", id_params)

    answers = _load_answers(get_answers_path())
    answer = answers.get(req_id)
    if answer is not None:
        logger.info(
            "byom_agent_answer req_id=%s kind=translation provenance=harness",
            req_id,
        )
        return answer

    tm_matches: list[Any] = []
    if isinstance(context, dict):
        raw_tm = context.get("tm_matches")
        if isinstance(raw_tm, list):
            tm_matches = raw_tm
    glossary_terms = _glossary_hits(glossary, text)
    if not glossary_terms and isinstance(context, dict):
        raw_glossary = context.get("glossary_terms")
        if isinstance(raw_glossary, list):
            glossary_terms = raw_glossary

    material: dict[str, Any] = {
        "req_id": req_id,
        "kind": "translation",
        "params": {
            "source_lang": source_lang,
            "target_lang": target_lang,
            "temperature": temperature,
        },
        "source_text": text,
        "source_lang": source_lang,
        "target_lang": target_lang,
        "messages": messages,
        "glossary_terms": glossary_terms,
        "tm_matches": tm_matches,
        "schema": _TRANSLATION_SCHEMA,
        "response_format": {"req_id": req_id, "text": "<translation>"},
    }

    with _state.lock:
        _state.pending_ids.add(req_id)
        pending = sorted(_state.pending_ids)
    _write_plan_line(material)
    raise ByomPendingError(
        f"BYOM engine=agent: missing answer for request {req_id} "
        f"(pending={len(pending)})",
        req_ids=pending,
    )
