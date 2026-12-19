"""FAKE_LLM seam — synchronous, in-process fake ModelPool.

Provides just enough surface for the OL CLI's translate and judge
call sites to run without real LLM I/O. ``translate`` returns the
source text (echo) prefixed with the target language code so a
caller can assert the result was actually processed. ``judge``
returns a fixed high-score response so the LQA pass_threshold
is satisfied.
"""

from __future__ import annotations

import re
from typing import Any

# OL#299: a line that carries nothing but shield placeholders (e.g. the
# ``[OL:CUE:NNNN]`` index/timecode markers of a subtitle unit) has no
# natural language to translate. The fake echo must leave it untouched,
# otherwise unshield restores the original cue indices into the wrong
# positions and the cue-integrity check reports CUE_COUNT_MISMATCH.
# Kept local instead of importing ``ol_md.shield.PLACEHOLDER_PATTERN`` to
# avoid a pool -> md dependency; the type charset also covers ``CODE_i``.
_PLACEHOLDER_LINE_RE = re.compile(r"^\s*(?:\[OL:[A-Za-z_]+:\d{4}\]\s*)+$")


def _echo_with_prefix(source: str, target_lang: str) -> str:
    """Echo ``source`` with ``[target_lang]`` on the first translatable line.

    Placeholder-only lines and blank lines are skipped so the prefix lands
    on the first line that actually carries text (OL#299). When every line
    is blank or a placeholder the source is returned unchanged.
    """
    lines = source.split("\n")
    for index, line in enumerate(lines):
        if line.strip() and not _PLACEHOLDER_LINE_RE.match(line):
            lines[index] = f"[{target_lang}] {line}"
            break
    return "\n".join(lines)


class _FakeModelPool:
    """Synchronous, in-process stand-in for ``ModelPool``.

    Provides just enough surface for the OL CLI's translate and judge
    call sites to run without real LLM I/O. ``translate`` returns the
    source text (echo) prefixed with the target language code so a
    caller can assert the result was actually processed. ``judge``
    returns a fixed high-score response so the LQA pass_threshold
    is satisfied.
    """

    def __init__(self) -> None:
        self._cache_enabled = False
        self._test_mode = True
        self._call_count = 0

    async def translate(
        self,
        source: str,
        source_lang: str = "",
        target_lang: str = "",
        context: dict | str | None = None,
        temperature: float = 0.0,
        glossary: Any = None,
        system_message_override: str | None = None,
        **kwargs: Any,
    ) -> str:
        self._call_count += 1
        return _echo_with_prefix(source, target_lang)

    async def judge(
        self,
        source: str,
        target: str,
        unit_id: str = "",
        source_lang: str = "",
        target_lang: str = "",
        **kwargs: Any,
    ) -> dict[str, Any]:
        return {
            "accuracy": 9.0,
            "fluency": 9.0,
            "adequacy": 9.0,
            "terminology_consistency": 9.0,
            "format_preservation": 9.0,
            "score": 9.0,
            "format_errors": [],
        }

    async def profile(
        self,
        content: str,
        source_lang: str = "",
        **kwargs: Any,
    ) -> dict[str, Any]:
        """Return a deterministic placeholder StyleGuide dict.

        Mirrors the shape of :class:`ol_style.schema.StyleGuide.to_dict()`.
        Used by ``ol_style.doc_profiler`` tests in FAKE_LLM mode.

        Real ``ModelPool`` will route this through a "profiling" role
        group in the litellm Router. The fake seam just returns a
        predictable dict so the call chain can be exercised without
        network access.
        """
        self._call_count += 1
        return {
            "tone": "neutral",
            "register": "general",
            "target_audience": "general readers",
            "key_conventions": [
                "Use clear, concise language",
                "Preserve technical terms verbatim when first introduced",
            ],
            "vocabulary": [],
            "avoid": ["obscure jargon", "ambiguous pronouns"],
            "summary": "Auto-generated profile (FAKE_LLM seam).",
            "_source_lang": source_lang,
            "_content_length": len(content),
        }

    def reset(self) -> None:
        self._call_count = 0
