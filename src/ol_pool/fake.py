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

# OL#308: a Markdown table separator row (``|---|---|`` or ``| :--- | ---: |``)
# carries no text; prefixing it would corrupt the table alignment.
_SEPARATOR_CELL_RE = re.compile(r"^:?-+:?$")


def _is_table_row(line: str) -> bool:
    return line.lstrip().startswith("|")


def _is_table_separator(line: str) -> bool:
    cells = line.strip().strip("|").split("|")
    return bool(cells) and all(
        _SEPARATOR_CELL_RE.match(cell.strip()) for cell in cells
    )


def _prefix_first_cell(line: str, prefix: str) -> str:
    """Insert ``prefix`` inside the first cell, after the leading ``|``.

    ``| Alpha Cell | Beta Cell |`` becomes
    ``| [zh] Alpha Cell | Beta Cell |``: the row keeps its leading pipe and
    column count, so downstream table parsing still sees a valid row.
    """
    return re.sub(
        r"^(\s*\|)(\s*)",
        lambda match: f"{match.group(1)}{match.group(2)}{prefix} ",
        line,
        count=1,
    )


def _echo_with_prefix(source: str, target_lang: str) -> str:
    """Echo ``source`` with ``[target_lang]`` on the first translatable line.

    Blank and placeholder-only lines are skipped so the prefix lands on the
    first line that actually carries text (OL#299). A Markdown table row
    gets the prefix on its first cell instead of before the leading ``|``
    (which would break table parsing), and separator rows are left alone
    (OL#308). When every line is blank or a placeholder the source is
    returned unchanged.
    """
    prefix = f"[{target_lang}]"
    lines = source.split("\n")
    for index, line in enumerate(lines):
        if not line.strip() or _PLACEHOLDER_LINE_RE.match(line):
            continue
        if _is_table_row(line):
            if _is_table_separator(line):
                continue
            lines[index] = _prefix_first_cell(line, prefix)
        else:
            lines[index] = f"{prefix} {line}"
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
