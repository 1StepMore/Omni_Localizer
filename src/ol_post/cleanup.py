"""Deterministic post-translation cleanup for OL blind-review defects (#328).

Real LLM runs surfaced four defect classes that the existing repair cascade
did not cover. Every helper here is a pure string transform — no LLM call, no
network, no side effects — so it is safe to run inside the MD repair pipeline
and from the pool's response post-processing.

1. LLM reasoning / instruction residue. The model emits prose like
   ``Output only translation.`` or ``Wait — brand name: 三翼鸟 …`` before or
   inside the translation. Only *delimited* think blocks were stripped before
   (``ol_pool.router._strip_thinking_blocks``), so this prose leaked into the
   product.
2. Mixed-script tokens. A source term the model only partly translated, e.g.
   ``Three翼鸟`` for the brand ``三翼鸟``. A token that mixes Latin letters and
   CJK ideographs and is absent from the source is reverted to the source CJK
   run it came from (the brand is kept in its original form).
3. Numbered reference placeholders. OPP emits bare ``#46``-style figure /
   paragraph anchors. ``ol_md.shield.ISSUE_PATTERN`` shields them as machine
   tokens and ``unshield_markdown`` restores them verbatim, so they reached
   the product. Anchors that are standalone lines in the source are removed.
4. Flattened Markdown tables. A table unit the model returned as one cell per
   line (pipes lost). The source table's row/column skeleton is re-applied to
   the translated cells.

None of these helpers raise on odd input: a malformed table or a token that
cannot be mapped is left untouched (never silently rewritten).
"""

from __future__ import annotations

import re

# ---------------------------------------------------------------------------
# 1. LLM reasoning / instruction residue
# ---------------------------------------------------------------------------

#: A line that is *only* an instruction to emit the translation.
_RESIDUE_INSTRUCTION_LINE_RE = re.compile(
    r"^[ \t]*(?:output|return|provide|give)\s+only\s+(?:the\s+)?"
    r"(?:translated\s+)?(?:text|translation)[ \t]*\.?[ \t]*$",
    re.IGNORECASE | re.MULTILINE,
)

#: The same instruction glued to the start of a real line
#: (``Output only translation.To empower …``).
_RESIDUE_INSTRUCTION_PREFIX_RE = re.compile(
    r"^[ \t]*(?:output|return|provide)\s+only\s+(?:the\s+)?"
    r"(?:translated\s+)?(?:text|translation)\s*\.?\s*",
    re.IGNORECASE | re.MULTILINE,
)

#: Assistant preamble lines. The ``let me / I'll`` alternative additionally
#: requires a translation-related word so a legitimate sentence such as
#: "Let me know if you have questions." survives.
_RESIDUE_PREAMBLE_LINE_RE = re.compile(
    r"^[ \t]*(?:"
    r"(?:let\s+me|i['\u2019]ll|i\s+will)\b[^\n]*?"
    r"(?:translat|render|produce|output|provide|final)[^\n]*"
    r"|(?:wait|hmm|okay|alright|actually)[ \t]*[\u2014\u2013\-:,.][^\n]*"
    r")[ \t]*$",
    re.IGNORECASE | re.MULTILINE,
)


def strip_llm_residue(text: str) -> str:
    """Remove LLM meta-commentary / instruction echoes from ``text``.

    Only whole preamble lines and standalone instruction lines are dropped,
    plus a glued instruction prefix at the start of a line. Returns ``text``
    unchanged when nothing matched, so callers can rely on identity for clean
    input.
    """
    if not text:
        return text
    out = _RESIDUE_PREAMBLE_LINE_RE.sub("", text)
    out = _RESIDUE_INSTRUCTION_LINE_RE.sub("", out)
    out = _RESIDUE_INSTRUCTION_PREFIX_RE.sub("", out)
    if out == text:
        return text
    out = re.sub(r"\n{3,}", "\n\n", out)
    return out.strip()


# ---------------------------------------------------------------------------
# 2. Mixed-script tokens
# ---------------------------------------------------------------------------

_CJK_RE = re.compile(r"[\u4e00-\u9fff]")
_CJK_RUN_RE = re.compile(r"[\u4e00-\u9fff]+")
_MIXED_RUN_RE = re.compile(r"[A-Za-z0-9\u4e00-\u9fff]+")
_LATIN_RE = re.compile(r"[A-Za-z]")


def _is_mixed_run(run: str) -> bool:
    return bool(_LATIN_RE.search(run)) and bool(_CJK_RE.search(run))


def repair_mixed_script_tokens(translated: str, original: str) -> str:
    """Revert partly-translated tokens back to their source CJK form.

    A token such as ``Three翼鸟`` mixes Latin and CJK and does not occur in
    the source; its CJK portion ``翼鸟`` is a suffix of the source run that
    holds the brand. The token is replaced by that source span extended by one
    CJK character on the missing side (``三翼鸟``), so the brand stays in its
    original form.

    Why one character? A single Latin word in a mixed token typically stands
    in for a short CJK prefix/suffix; taking the whole source run would
    swallow the surrounding Chinese phrase (CJK has no word boundaries), so
    the extension is deliberately minimal and bounded.

    A mixed token is left alone when it already occurs in the source
    (``AI技术``), when its CJK portion is not found in the source, or when no
    CJK character is available to extend it.
    """
    if not translated or not original:
        return translated

    source_runs = _CJK_RUN_RE.findall(original)
    _latin_cjk_re = re.compile(
        r"^(?P<latin>[A-Za-z0-9]+)(?P<cjk>[\u4e00-\u9fff]{2,})$"
    )
    _cjk_latin_re = re.compile(
        r"^(?P<cjk>[\u4e00-\u9fff]{2,})(?P<latin>[A-Za-z0-9]+)$"
    )

    def _fix(token: str) -> str:
        if token in original:
            return token

        match = _latin_cjk_re.match(token)
        if match is not None:
            cjk = match.group("cjk")
            for run in source_runs:
                pos = run.find(cjk)
                if pos >= 0:
                    start = pos - 1 if pos > 0 else pos
                    candidate = run[start:pos + len(cjk)]
                    if len(candidate) > len(cjk):
                        return candidate
            return token

        match = _cjk_latin_re.match(token)
        if match is not None:
            cjk = match.group("cjk")
            for run in source_runs:
                pos = run.find(cjk)
                if pos >= 0:
                    end = pos + len(cjk) + 1
                    candidate = run[pos:min(end, len(run))]
                    if len(candidate) > len(cjk):
                        return candidate
            return token

        return token

    return _MIXED_RUN_RE.sub(
        lambda m: _fix(m.group(0)) if _is_mixed_run(m.group(0)) else m.group(0),
        translated,
    )


# ---------------------------------------------------------------------------
# 3. Numbered reference placeholders
# ---------------------------------------------------------------------------

#: A line that is nothing but an OPP figure/paragraph anchor (``#46``).
_BARE_REF_LINE_RE = re.compile(r"^[ \t]*(#\d{2,6})[ \t]*$", re.MULTILINE)


def strip_reference_placeholders(translated: str, original: str) -> str:
    """Drop bare ``#NN`` anchors that were standalone lines in the source.

    Only anchors present in ``original`` as their own line are removed, so a
    genuine in-prose reference (``Fixed in #1234.``) is never touched. The
    longest anchor is removed first so ``#46`` cannot partially consume
    ``#460``.
    """
    if not translated or not original:
        return translated
    anchors = sorted(
        {m.group(1) for m in _BARE_REF_LINE_RE.finditer(original)},
        key=len,
        reverse=True,
    )
    if not anchors:
        return translated
    out = translated
    for anchor in anchors:
        out = out.replace(anchor, "")
    if out == translated:
        return translated
    out = re.sub(r"[ \t]+\n", "\n", out)
    out = re.sub(r"\n{3,}", "\n\n", out)
    return out.strip()


# ---------------------------------------------------------------------------
# 4. Flattened Markdown tables
# ---------------------------------------------------------------------------

_TABLE_SEP_CELL_RE = re.compile(r"^:?-{1,}:?$")


def _parse_table(text: str) -> tuple[list[list[str]], str] | None:
    """Parse ``text`` as a Markdown table block.

    Returns ``(rows, separator_line)`` where ``rows`` excludes the separator,
    or ``None`` when ``text`` is not a table block. ``rows`` may contain the
    header row as its first element.
    """
    lines = [ln for ln in text.split("\n") if ln.strip()]
    if len(lines) < 2:
        return None
    if not all(ln.lstrip().startswith("|") for ln in lines):
        return None
    rows: list[list[str]] = []
    separator: str | None = None
    for ln in lines:
        stripped = ln.strip()
        cells = [c.strip() for c in stripped.strip("|").split("|")]
        if cells and all(_TABLE_SEP_CELL_RE.match(c) for c in cells):
            if separator is None:
                separator = stripped
            continue
        rows.append(cells)
    if separator is None or not rows:
        return None
    return rows, separator


def restore_flattened_tables(translated: str, original: str) -> str:
    """Rebuild a Markdown table the model flattened.

    ``original`` is the source unit; when it is a table and ``translated`` no
    longer parses as one, the translated cells (one per non-empty line) are
    re-laid onto the source row/column skeleton. If the cell counts do not
    match, the translation is returned unchanged (never guessed).
    """
    parsed = _parse_table(original)
    if parsed is None:
        return translated
    rows, separator = parsed
    if _parse_table(translated) is not None:
        return translated
    cells = [ln.strip() for ln in translated.split("\n") if ln.strip()]
    if len(cells) != sum(len(row) for row in rows):
        return translated
    out: list[str] = []
    index = 0
    for i, row in enumerate(rows):
        out.append("| " + " | ".join(cells[index:index + len(row)]) + " |")
        index += len(row)
        if i == 0:
            out.append(separator)
    return "\n".join(out)
