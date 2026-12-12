"""Glossary loading and relevance-based term retrieval.

Supports two JSON glossary shapes (Issue #7 — auto-conversion):

* **Legacy** (the original OL format)::
      {"term": {"translation": "...", "variants": {...}, "confidence": 0.9}}

* **v1** (the newer PR12 ``Glossary`` dataclass format — also produced by the
  ``Glossary.load()`` writer and the ``ol_terminology`` Pydantic schema)::

      {"terms": [{"source": "API", "targets": ["应用程序接口", "API"]}]}

Before the fix, passing a v1 file to the legacy loaders produced a single
garbage entry ``{"terms": {"translation": "[{'source': 'API', ...}]"}}`` —
the whole list was stringified. The user's terms were silently dropped.

The fix detects v1 shape (``isinstance(raw.get("terms"), list)``) and
auto-converts to the legacy dict form, emitting a deprecation warning so
users can migrate.
"""
import re
from pathlib import Path
from typing import Any

import logging

logger = logging.getLogger(__name__)


def _parse_glossary_dict(raw: dict[str, Any]) -> dict[str, dict[str, Any]]:
    """Normalize a glossary dict (legacy or v1) into the legacy shape.

    Args:
        raw: Parsed JSON dict. Either legacy ``{term: {translation, ...}}``
            or v1 ``{"terms": [{source, targets}]}``.

    Returns:
        Legacy-shaped dict ``{term: {translation, variants, confidence}}``.
    """
    if isinstance(raw.get("terms"), list):
        logger.warning(
            "Glossary v1 format (with 'terms' list) is auto-converted to legacy. "
            "Migrate to legacy format: {\"term\": {\"translation\": \"...\"}}."
        )
        glossary: dict[str, dict[str, Any]] = {}
        for entry in raw["terms"]:
            if not isinstance(entry, dict) or "source" not in entry:
                # Silently skip malformed entries (consistent with old behavior).
                continue
            source = entry["source"]
            targets = entry.get("targets") or []
            if not targets:
                continue
            # First target is the primary translation; the rest are variants.
            primary = targets[0]
            variants = {t: t for t in targets[1:]} if len(targets) > 1 else {}
            glossary[source] = {
                "translation": primary,
                "variants": variants,
                "confidence": 1.0,
            }
        return glossary

    glossary = {}
    for term, data in raw.items():
        if isinstance(data, dict):
            glossary[term] = {
                "translation": data.get("translation", ""),
                "variants": data.get("variants", {}),
                "confidence": data.get("confidence", 1.0),
            }
        else:
            # Defensive: handle non-dict values (e.g. flat string entries).
            glossary[term] = {
                "translation": str(data),
                "variants": {},
                "confidence": 1.0,
            }
    return glossary


def load_glossary(path: Path) -> dict[str, dict[str, Any]]:
    """Load and parse a JSON glossary file.

    Args:
        path: Path to the JSON glossary file.

    Returns:
        Dictionary mapping terms to their metadata:
        {
            "term": {
                "translation": str,
                "variants": dict[str, str],
                "confidence": float
            }
        }

    Raises:
        FileNotFoundError: If glossary file does not exist.
        ValueError: If JSON is malformed.
    """
    if not path.exists():
        logger.warning(f"Glossary file not found: {path}, returning empty dict")
        return {}

    import json

    try:
        with open(path, encoding="utf-8") as f:
            raw = json.load(f)
    except json.JSONDecodeError as e:
        logger.error(f"Failed to parse glossary JSON at {path}: {e}")
        raise ValueError(f"Malformed glossary JSON: {e}") from e

    glossary = _parse_glossary_dict(raw)

    logger.info(f"Loaded {len(glossary)} terms from glossary: {path}")
    return glossary


def load_glossary_from_path(path: str | Path, config_dir: Path | None = None) -> dict[str, dict[str, Any]]:
    """Load a JSON glossary file from a path, with optional config directory for relative paths.

    Args:
        path: Path to the JSON glossary file (str or Path).
        config_dir: Optional base directory for resolving relative paths.

    Returns:
        Dictionary mapping terms to their metadata (same format as load_glossary).

    Raises:
        FileNotFoundError: If glossary file does not exist.
        ValueError: If JSON is malformed.
    """
    import json

    path = Path(path)

    # Resolve relative paths: use config_dir if provided, otherwise CWD
    if not path.is_absolute():
        base_dir = config_dir if config_dir is not None else Path.cwd()
        path = base_dir / path

    if not path.exists():
        raise FileNotFoundError(f"Glossary file not found: {path}")

    try:
        with open(path, encoding="utf-8") as f:
            raw = json.load(f)
    except json.JSONDecodeError as e:
        raise ValueError(f"Malformed glossary JSON: {e}") from e

    glossary = _parse_glossary_dict(raw)

    logger.info(f"Loaded {len(glossary)} terms from glossary: {path}")
    return glossary


def get_relevant_terms(
    text: str,
    glossary: dict[str, dict[str, Any]],
    top_k: int = 5,
) -> list[dict[str, Any]]:
    """Select top-k terms from glossary relevant to the given text.

    Selection is based on:
    - Exact substring matches in text
    - Case-insensitive matches
    - Confidence scores for ties

    Args:
        text: The source text to match against.
        top_k: Maximum number of terms to return.
        glossary: Dictionary of glossary terms.

    Returns:
        List of term dictionaries with term, translation, confidence.
        Returns up to top_k terms, sorted by relevance (exact match > partial > confidence).
    """
    if not text or not glossary:
        return []

    text_lower = text.lower()
    scored: list[tuple[float, dict[str, Any]]] = []

    for term, meta in glossary.items():
        score = 0.0

        if term in text:
            score = 3.0
        elif term.lower() in text_lower:
            score = 2.0
        else:
            for variant in meta.get("variants", {}).values():
                if variant and variant in text:
                    score = max(score, 1.5)
                    break

        if score > 0:
            score += meta.get("confidence", 1.0) * 0.1
            scored.append((score, {"term": term, **meta}))

    scored.sort(key=lambda x: x[0], reverse=True)
    results = [term for _, term in scored[:top_k]]

    return results


# ---------------------------------------------------------------------------
# Built-in deterministic terminology (Issue #278)
# ---------------------------------------------------------------------------
# ``config/default.yaml`` ships ``glossary_path: null``, so a fresh install has
# no glossary at all. Ambiguous abbreviations then fall through to the LLM: in
# the #278 report ``Q1`` became 「问题1」 (Question 1) while ``Q2``/``Q3`` in the
# same table became quarters. These rules are deliberately deterministic and
# live in the terminology layer instead of relying on prompt luck.
#
# Two behaviours, both safe:
#   * financial/quarter context  -> expand to the target-language quarter name;
#   * no such context            -> pin the abbreviation to itself so the LLM
#                                   does not invent a meaning ("Q1" stays Q1).

_QUARTER_ABBREV_RE = re.compile(r"(?<![A-Za-z0-9])Q([1-4])(?![A-Za-z0-9])", re.IGNORECASE)

# Words that make a bare Q1..Q4 unambiguously a fiscal quarter (EN + ZH).
_QUARTER_CONTEXT_MARKERS: tuple[str, ...] = (
    "季度", "收入", "营收", "增长", "财务", "财报", "净利", "同比", "环比", "摘要",
    "quarter", "quarterly", "revenue", "growth", "financial", "fiscal",
    "earnings", "income", "profit", "sales", "yoy", "qoq",
)

# A currency amount or percentage next to the abbreviation is enough context
# even when the table header lives in a different trans-unit.
_FINANCIAL_VALUE_RE = re.compile(
    r"[¥$€£]\s?\d"
    r"|\d+(?:\.\d+)?\s*(?:%|％|万美元|亿美元|万元|亿元|美元|元|million|billion)"
    r"|[+-]\d+(?:\.\d+)?\s*%",
    re.IGNORECASE,
)

_QUARTER_TARGETS: dict[str, dict[int, str]] = {
    "zh": {1: "第一季度", 2: "第二季度", 3: "第三季度", 4: "第四季度"},
    "en": {1: "first quarter", 2: "second quarter", 3: "third quarter", 4: "fourth quarter"},
}


def _language_key(target_lang: str | None) -> str:
    """Normalize ``zh-CN``/``en_US`` style codes to a bare language key."""
    return (target_lang or "").strip().lower().replace("_", "-").split("-", 1)[0]


def has_quarter_context(text: str) -> bool:
    """Return True when ``text`` looks like a financial/quarter table excerpt."""
    if not text:
        return False
    lowered = text.lower()
    if any(marker in lowered for marker in _QUARTER_CONTEXT_MARKERS):
        return True
    return bool(_FINANCIAL_VALUE_RE.search(text))


def resolve_quarter_terms(
    text: str, target_lang: str = "zh",
) -> dict[str, dict[str, Any]]:
    """Resolve ``Q1``..``Q4`` deterministically for ``text`` (Issue #278).

    In a financial/quarter context the abbreviations expand to quarter names
    in ``target_lang`` (Chinese and English are built in; other languages keep
    the abbreviation). Without such context the abbreviation is pinned to
    itself, which still prevents the "Q1 -> Question 1" mistranslation.

    Returns the same legacy glossary shape as :func:`load_glossary`, or an
    empty dict when ``text`` contains no ``Q1``..``Q4`` token.
    """
    if not text:
        return {}

    numbers = sorted({int(m.group(1)) for m in _QUARTER_ABBREV_RE.finditer(text)})
    if not numbers:
        return {}

    expand = has_quarter_context(text)
    lang = _language_key(target_lang)
    targets = _QUARTER_TARGETS.get(lang, {})

    glossary: dict[str, dict[str, Any]] = {}
    for number in numbers:
        if expand:
            translation = targets.get(number, f"Q{number}")
        else:
            translation = f"Q{number}"
        glossary[f"Q{number}"] = {
            "translation": translation,
            "variants": {},
            "confidence": 1.0,
        }
    return glossary


def inject_builtin_terms(
    prompt: str,
    text: str,
    target_lang: str = "zh",
    existing_terms: dict[str, Any] | None = None,
) -> str:
    """Append built-in terminology hints for ``text`` to ``prompt``.

    The user's own glossary always wins: a source term already present in
    ``existing_terms`` is not repeated. Returns ``prompt`` unchanged when
    there is nothing to add.
    """
    glossary = resolve_quarter_terms(text, target_lang=target_lang)
    if existing_terms:
        for term in existing_terms:
            glossary.pop(term, None)
    if not glossary:
        return prompt

    terms = get_relevant_terms(text, glossary, top_k=len(glossary))
    if not terms:
        return prompt

    rendered = ", ".join(f"{t['term']}→{t['translation']}" for t in terms)
    return f"{prompt}\n\nUse these terms: {rendered}"