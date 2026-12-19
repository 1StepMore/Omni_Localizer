import re
from collections.abc import Iterator

from ol_core.dataclass import TranslationUnit

# OL#215: markdown image syntax must never reach the LLM. Inline
# ``![alt](url)`` and reference-style ``![alt][id]`` images are replaced
# with the module's standard ``[OL:IMG:NNNN]`` markers (same format
# ol_md.shield emits, keys ``image_NNNN`` so unshield_markdown restores
# them byte-identical). Links stay translatable, so the full
# shield_markdown pass is not used here — only images.
_MD_IMAGE_RE = re.compile(r"!\[[^\]]*\]\([^)]+\)|!\[[^\]]*\]\[[^\]]*\]")


# OL#274: SRT cue structure (index line + timecode line) is structural, not
# prose. Handed to the LLM, it gets dropped or rewritten (a real en→zh run
# deleted the first cue's index+timecode and turned ``00:00:02,500`` into
# ``00：00：02，500``), which silently produces invalid SRT. Both lines are
# shielded with ``[OL:CUE:NNNN]`` markers (keys ``cue_NNNN``) so the existing
# ``unshield_markdown`` channel restores them byte-identical.
_SRT_TIMECODE_RE = re.compile(
    r"^\d{2}:\d{2}:\d{2}[,.]\d{3}\s*-->\s*\d{2}:\d{2}:\d{2}[,.]\d{3}(?:[ \t].*)?$"
)
_SRT_INDEX_RE = re.compile(r"^\d{1,4}$")
# Tolerant shape used only to *detect* a mangled timecode: full-width colon /
# comma (or other arrow spellings) still reads as an attempted timecode, so a
# line that matches this but not ``_SRT_TIMECODE_RE`` is flagged as corrupted.
_SRT_TIMECODE_LIKE_RE = re.compile(
    r"^\s*\d{2}\s*[:：]\s*\d{2}\s*[:：]\s*\d{2}\s*[,，.]\s*\d{3}"
    r"\s*(?:-+>|→|=>|＞)\s*"
    r"\d{2}\s*[:：]\s*\d{2}\s*[:：]\s*\d{2}\s*[,，.]\s*\d{3}"
)
_CUE_MARKER_PREFIX = "[OL:CUE:"


def _strip_cr(line: str) -> tuple[str, str]:
    """Split a trailing ``\\r`` off ``line`` (preserved for byte-identical output)."""
    if line.endswith("\r"):
        return line[:-1], "\r"
    return line, ""


def _shield_srt_cues_in_content(content: str) -> tuple[str, dict[str, str]]:
    """Replace SRT cue index + timecode lines with ``[OL:CUE:NNNN]`` markers.

    A line is a cue index only when the *next* line is a timecode, so a plain
    numeric line in prose is left alone. Returns ``(shielded_content,
    shield_map)``; keys restart at ``cue_0000`` per unit because each unit is
    unshielded with its own map.
    """
    shield_map: dict[str, str] = {}
    lines = content.split("\n")
    counter = 0
    for i, raw in enumerate(lines):
        line, cr = _strip_cr(raw)
        next_line = ""
        if i + 1 < len(lines):
            next_line, _ = _strip_cr(lines[i + 1])
        is_timecode = bool(_SRT_TIMECODE_RE.match(line))
        is_index = bool(_SRT_INDEX_RE.match(line)) and bool(
            _SRT_TIMECODE_RE.match(next_line)
        )
        if not (is_timecode or is_index):
            continue
        marker = f"{_CUE_MARKER_PREFIX}{counter:04d}]"
        shield_map[f"cue_{counter:04d}"] = line
        lines[i] = marker + cr
        counter += 1
    return "\n".join(lines), shield_map


def cue_integrity_warning(
    shield_map: dict[str, str], translated_text: str,
) -> str | None:
    """Return an ``OL_WARN`` code when a translated SRT cue is corrupted.

    ``translated_text`` is the still-shielded unit output (cue markers intact).
    The source cue structure is recorded in ``shield_map``. Fails when:

    - a cue marker was dropped or duplicated (cue count changed), or
    - a timecode-like line is no longer a valid half-width timecode
      (full-width ``：``/``，`` contamination), or
    - the number of timecode / index lines changed.
    """
    cue_keys = [k for k in shield_map if k.startswith("cue_")]
    if not cue_keys:
        return None

    # Marker integrity first: unshield_markdown would re-append missing
    # originals, hiding a dropped cue from the line counts below.
    for key in cue_keys:
        index = int(key.rsplit("_", 1)[1])
        marker = f"{_CUE_MARKER_PREFIX}{index:04d}]"
        if translated_text.count(marker) != 1:
            return "OL_WARN: CUE_COUNT_MISMATCH"

    source_lines = [shield_map[k] for k in cue_keys]
    source_timecodes = [ln for ln in source_lines if _SRT_TIMECODE_RE.match(ln)]
    source_indices = [ln for ln in source_lines if _SRT_INDEX_RE.match(ln)]
    if not source_timecodes:
        return None

    # Existing unshield channel (no bespoke restore logic) to inspect what
    # the unit output will actually become.
    from ol_md.shield import ShieldIntegrityError, unshield_markdown

    try:
        restored = unshield_markdown(translated_text, shield_map)
    except ShieldIntegrityError:
        # OL#286: a machine token was dropped or duplicated -- report it on
        # the existing fail-closed cue channel instead of raising here.
        return "OL_WARN: MACHINE_TOKEN_MISMATCH"
    restored_lines = restored.splitlines()
    timecode_like = [ln for ln in restored_lines if _SRT_TIMECODE_LIKE_RE.match(ln)]
    valid_timecodes = [ln for ln in timecode_like if _SRT_TIMECODE_RE.match(ln)]
    if len(valid_timecodes) != len(timecode_like):
        return "OL_WARN: CUE_TIMECODE_MANGLED"
    if len(valid_timecodes) != len(source_timecodes):
        return "OL_WARN: CUE_COUNT_MISMATCH"
    output_indices = [
        ln
        for i, ln in enumerate(restored_lines)
        if _SRT_INDEX_RE.match(ln)
        and i + 1 < len(restored_lines)
        and _SRT_TIMECODE_LIKE_RE.match(restored_lines[i + 1])
    ]
    if len(output_indices) != len(source_indices):
        return "OL_WARN: CUE_COUNT_MISMATCH"
    return None


def _shield_images_in_content(content: str) -> tuple[str, dict[str, str]]:
    """Replace markdown images in unit content with ``[OL:IMG:NNNN]`` markers.

    Returns ``(shielded_content, shield_map)``; keys restart at
    ``image_0000`` per unit because each unit is unshielded with its own map.
    """
    shield_map: dict[str, str] = {}
    counter = 0

    def _replace(match: re.Match) -> str:
        nonlocal counter
        marker = f"[OL:IMG:{counter:04d}]"
        shield_map[f"image_{counter:04d}"] = match.group(0)
        counter += 1
        return marker

    return _MD_IMAGE_RE.sub(_replace, content), shield_map


# OPP's JSON extractor emits ``json_field:<path> = <value>`` lines next to a
# fenced JSON block. The path is a structural anchor that ORF's md2json maps
# back onto the JSON skeleton, so it must survive translation verbatim; only
# the value is natural-language content. Splitting here keeps the path out of
# the LLM prompt and out of the SOURCE_COPY (untranslated) decision.
_JSON_FIELD_LINE_RE = re.compile(r"^(json_field:[^=\n]*=\s*)(.*)$")


def _split_json_field_content(content: str) -> tuple[str, list[str]] | None:
    """Split a block of ``json_field:`` lines into values + preserved prefixes.

    Returns ``(value_text, prefixes)`` when every non-empty line is an OPP
    json_field line, otherwise ``None`` (the content is normal prose).
    ``value_text`` keeps one line per field so the rebuilt line count matches
    ``prefixes`` 1:1.
    """
    prefixes: list[str] = []
    values: list[str] = []
    saw_field = False
    for line in content.split("\n"):
        match = _JSON_FIELD_LINE_RE.match(line)
        if match is None:
            if line.strip():
                return None
            prefixes.append("")
            values.append(line)
            continue
        saw_field = True
        prefixes.append(match.group(1))
        values.append(match.group(2))
    if not saw_field:
        return None
    return "\n".join(values), prefixes


def extract_translatable_tokens(tokens, skip_urls: bool = True) -> Iterator[TranslationUnit]:
    """Extract text content tokens for translation.

    Skips:
    - Code blocks (fence)
    - Images
    - Links (just URL)
    - Softbreaks

    Warns on unknown token types.

    Args:
        tokens: List of markdown-it tokens
        skip_urls: If True, skip link URLs in alt text extraction

    Yields:
        TranslationUnit for each translatable paragraph/heading

    Raises:
        None (logs warning for unknown token types)

    """
    import warnings

    current_unit_id = 1
    known_types = {
        'paragraph_open', 'paragraph_close', 'heading_open', 'heading_close',
        'text', 'softbreak', 'hardbreak', 'code_block', 'fence', 'html_block', 'hr',
        'link_open', 'link_close', 'image', 'strong_open', 'strong_close',
        'em_open', 'em_close', 's_open', 's_close', 'bullet_list_open',
        'bullet_list_close', 'ordered_list_open', 'ordered_list_close',
        'list_item_open', 'list_item_close', 'blockquote_open', 'blockquote_close',
    }

    for token in tokens:
        token_type = token.type

        # Skip content we don't translate
        if token_type in ('fence', 'code_block', 'html_block', 'image', 'softbreak'):
            continue

        # Skip link_open/link_close pairs (URL content)
        if token_type in ('link_open', 'link_close'):
            continue

        # Extract text content from token
        if hasattr(token, 'content') and token.content:
            content = token.content.strip()
            if content:
                structured = _split_json_field_content(content)
                if structured is not None:
                    source_text, prefixes = structured
                    metadata = {
                        'token_type': token_type,
                        'json_field_prefixes': prefixes,
                    }
                else:
                    source_text = content
                    metadata = {'token_type': token_type}
                if source_text.strip():
                    # Structural shields first (SRT cue lines, images), then
                    # the shared markdown shield -- the same rules as
                    # ``ol_buses.md_bus.extract_translatable_tokens``: inline
                    # code, math, links, HTML, autolinks and, last, machine
                    # tokens. Running it once on already-structural text means
                    # no span is claimed by two passes.
                    from ol_md.shield import shield_markdown
                    source_text, cue_map = _shield_srt_cues_in_content(source_text)
                    source_text, image_map = _shield_images_in_content(source_text)
                    source_text, md_map = shield_markdown(source_text)
                    yield TranslationUnit(
                        unit_id=f'md_{current_unit_id}',
                        source_text=source_text,
                        # Restore order matters: ``md_map`` markers may wrap
                        # an earlier ``[OL:IMG:]`` marker (e.g. an image inside
                        # inline code), so the outer shield must be restored
                        # before the inner one. dict order is the unshield
                        # order.
                        shield_map={**md_map, **image_map, **cue_map},
                        metadata=metadata,
                    )
                    current_unit_id += 1
        elif token_type not in known_types:
            # Warn on unknown token type but don't crash
            warnings.warn(f"Unknown token type: {token_type}", RuntimeWarning)


def extract_and_shield_md_units(md_text: str) -> list[TranslationUnit]:
    """Parse MD text and extract translatable units for concurrent translation.

    Each unit corresponds to an inline token's text content. Markdown
    structure (code fences, links, tables) is preserved at the token level.
    Every unit body is shielded with the shared ``ol_md.shield`` rules
    (inline code, math, links, images, HTML, autolinks, machine tokens) --
    the same set ``ol_buses.md_bus.extract_translatable_tokens`` applies --
    with the per-unit shield_map used to restore it verbatim.

    Args:
        md_text: Raw markdown text

    Returns:
        List of TranslationUnits with source_text and shield_map, in token
        order for 1:1 mapping with TokenPositionTracker.rebuild().
    """
    from ol_buses.md_bus import parse_md_to_tokens
    tokens = parse_md_to_tokens(md_text)
    return list(extract_translatable_tokens(tokens))


def is_translatable(token) -> bool:
    """Check if a token type is translatable."""
    non_translatable = {
        'fence', 'code_block', 'html_block', 'image', 'link_open', 'link_close',
        'softbreak', 'hardbreak',
    }
    return token.type not in non_translatable


def get_text_content(token) -> str:
    """Extract text content from token safely."""
    if hasattr(token, 'content'):
        return token.content or ''
    return ''
