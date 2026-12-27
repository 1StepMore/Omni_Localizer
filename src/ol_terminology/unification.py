"""Post-translation glossary unification (no LLM, no network).

The glossary is injected into the translation prompt, but an LLM can still
render the same source term inconsistently across a document (the blind-review
sample mixed ``Meridian Robotics`` and ``子午线机器人公司``, ``千克`` and
``公斤``, and used ``触达`` where the glossary term was ``可达范围``). This
module enforces the glossary *after* translation: every non-canonical
rendering listed in the glossary — and the source term itself when it leaks
untranslated into the target — is rewritten to the canonical (first) target.

Accepted glossary shapes are the same two the rest of the package understands:

* the v1 dataclass ``ol_terminology.glossary_class.Glossary``
  (``terms: dict[str, list[str]]``), and
* the legacy ``dict[str, dict]`` with ``translation`` / ``variants``.

Pure string transform: no I/O, no LLM call, no side effects.
"""

from __future__ import annotations

import re
from collections.abc import Iterator
from typing import Any

_CJK_RE = re.compile(r"[\u4e00-\u9fff]")

# Same fence shape the shield / punctuation pass protect: code blocks must
# never be rewritten by a glossary term that happens to be an identifier.
_FENCE_RE = re.compile(r"```[\w]*\n[\s\S]*?```")


def _has_cjk(text: str) -> bool:
    return bool(_CJK_RE.search(text))


def _iter_entries(glossary: Any) -> Iterator[tuple[str, list[str]]]:
    """Yield ``(source, [canonical, *variants])`` for any supported glossary."""
    if glossary is None:
        return

    # v1 dataclass: Glossary.terms -> dict[str, list[str]]
    if hasattr(glossary, "terms") and hasattr(glossary, "find_relevant"):
        for source, targets in glossary.terms.items():
            yield source, [t for t in (targets or []) if t]
        return

    # legacy dict[str, dict]
    if isinstance(glossary, dict):
        for source, meta in glossary.items():
            if isinstance(meta, dict):
                primary = meta.get("translation") or ""
                variants = meta.get("variants") or {}
                targets = ([primary] if primary else []) + [
                    v for v in variants.values() if v
                ]
            elif isinstance(meta, (list, tuple)):
                targets = [str(t) for t in meta if t]
            else:
                targets = [str(meta)] if meta else []
            yield source, [t for t in targets if t]


def _replace_term(text: str, old: str, new: str) -> str:
    """Replace whole occurrences of ``old`` with ``new``.

    Latin terms are matched on word boundaries so ``API`` cannot consume the
    ``api`` inside ``rapid``; CJK terms use substring matching (no word
    boundaries in Chinese text).
    """
    if not old:
        return text
    if _has_cjk(old):
        return text.replace(old, new)
    pattern = re.compile(
        r"(?<![A-Za-z0-9_])" + re.escape(old) + r"(?![A-Za-z0-9_])"
    )
    return pattern.sub(lambda _m: new, text)


def unify_glossary_terms(text: str, glossary: Any) -> str:
    """Rewrite non-canonical glossary renderings to the canonical target.

    For each glossary entry the first target is canonical. Every other listed
    target (variant) and the source term itself — when it appears untranslated
    in ``text`` — is replaced by the canonical form. Longest source/variant
    strings are replaced first so a short one cannot partially consume a
    longer one.

    Returns ``text`` unchanged when the glossary is empty or carries no
    usable mapping.
    """
    if not text or glossary is None:
        return text

    pairs: list[tuple[str, str]] = []
    for source, targets in _iter_entries(glossary):
        if not targets:
            continue
        canonical = targets[0]
        if not canonical:
            continue
        for variant in targets[1:]:
            if variant and variant != canonical:
                pairs.append((variant, canonical))
        if source and source != canonical:
            pairs.append((source, canonical))

    if not pairs:
        return text

    # Longest first: ``Meridian Robotics`` before ``Meridian``.
    pairs.sort(key=lambda pair: len(pair[0]), reverse=True)

    def _apply(segment: str) -> str:
        for old, new in pairs:
            segment = _replace_term(segment, old, new)
        return segment

    # Fenced code blocks are preserved verbatim.
    parts = _FENCE_RE.split(text)
    fences = _FENCE_RE.findall(text)
    out_parts: list[str] = []
    for i, gap in enumerate(parts):
        out_parts.append(_apply(gap))
        if i < len(fences):
            out_parts.append(fences[i])
    return "".join(out_parts)
