"""XLIFF tag extraction and restoration for Omni-Localizer."""
import re


def extract_tags(source_xml: str) -> dict[str, str]:
    """Extract <x/>, <bx/>, <ex/> tags from XLIFF source.

    Returns:
        Dict mapping placeholder ID to original tag

    """
    tags = {}

    # Match standalone tags: <x id="1" type="bold"/>
    tag_pattern = re.compile(r'<x[^>]*id="([^"]+)"[^>]*/>')
    for match in tag_pattern.finditer(source_xml):
        tag_id = match.group(1)
        tags[f'x_{tag_id}'] = match.group(0)

    # Match begin tags: <bx id="1" type="bold"/>
    bx_pattern = re.compile(r'<bx[^>]*id="([^"]+)"[^>]*/>')
    for match in bx_pattern.finditer(source_xml):
        tag_id = match.group(1)
        tags[f'bx_{tag_id}'] = match.group(0)

    # Match end tags: <ex id="1" type="bold"/>
    ex_pattern = re.compile(r'<ex[^>]*id="([^"]+)"[^>]*/>')
    for match in ex_pattern.finditer(source_xml):
        tag_id = match.group(1)
        tags[f'ex_{tag_id}'] = match.group(0)

    return tags


_OLXTAG_NEW_RE = re.compile(r'\{\{OLXTAG(bx|ex|x)(\d+)\}\}')
# ULTRAREADY-FIX (2026-06-08): strip ONLY the LLM's erroneously-appended
# actual tags at the END of the target (the duplicates the LLM emits
# after its translation). The leading tags (which correspond to the
# OPP source's tags) are preserved. The pattern is greedy-free: the
# `[^&]*` stops at the next `&` (which is the start of `&gt;`), so we
# don't accidentally consume the translation text between the leading
# tags and the trailing duplicates.
_TRAILING_ACTUAL_RE = re.compile(r'(?: &lt;[^&]*/&gt;)+\s*$')


def restore_tags(target_text: str, tag_map: dict[str, str]) -> str:
    """Restore tags from placeholder map to target text.

    ULTRAREADY-FIX (2026-06-08): also handles the LLM's non-canonical
    placeholder format ``{{OLXTAG<type><id>}}`` and strips the LLM's
    erroneously-appended (duplicate) actual <bx>/<ex>/<x> tags at the
    end of the target. The leading actual tags (the OPP source's tags)
    are preserved.

    Args:
        target_text: Text with placeholders like {{_OL_XTAG_x_1_}}
                      or {{OLXTAGbx1}}, possibly with actual
                      &lt;bx.../&gt; tags appended at the end.
        tag_map: Mapping of placeholder ID (e.g. ``bx_1``) to original tag.

    Returns:
        Text with placeholders replaced and trailing actual tags removed.
    """
    result = target_text

    for placeholder, tag in tag_map.items():
        result = result.replace(f"{{{{_OL_XTAG_{placeholder}_}}}}", tag)

    def _replace_new(m: re.Match) -> str:
        tag_type = m.group(1)
        tag_id = m.group(2)
        return tag_map.get(f"{tag_type}_{tag_id}", m.group(0))
    result = _OLXTAG_NEW_RE.sub(_replace_new, result)

    result = _TRAILING_ACTUAL_RE.sub("", result)

    return result


# Issue #314: restored inline runs (the text between <bx>/<ex> pairs) carry
# no spaces of their own. Chinese source runs are naturally adjacent, but a
# space-delimited target language needs a separator between two translated
# fragments or the document ends up with "ChapterTwo:Haier's...".
_SPACELESS_TARGET_LANGS = frozenset({"zh", "ja", "ko", "yue"})

# XLIFF inline elements produced by the shield maps: self-closing x/bx/ex/
# alayout, paired ph/mrk/g/ign, and the standalone </mrk> end marker.
_INLINE_TAG_RE = re.compile(
    "|".join(
        [
            r"<ph\b[^>]*>.*?</ph>",
            r"<mrk\b[^>]*>.*?</mrk>",
            r"<g\b[^>]*>.*?</g>",
            r"<ign\b[^>]*>.*?</ign>",
            r"</mrk>",
            r"<(?:x|bx|ex|alayout)\b[^>]*/>",
        ]
    ),
    re.DOTALL,
)

# Punctuation that must not be preceded by an inserted space.
_NO_SPACE_BEFORE = frozenset(",.;:!?%)]}>»”’,;:!?。，、；：！？）》」』】…")
# Punctuation that must not be followed by an inserted space.
_NO_SPACE_AFTER = frozenset("([{<«“‘$€£¥@/\\-–—")
# Punctuation that ends a fragment but still takes a space before a word.
_SPACE_AFTER = frozenset(":;,.!?…)]}%\"'”’。，；：！？、")
# Opening quotes: a space belongs before them when the previous run is a word.
_SPACE_BEFORE = frozenset("\"“«")


def _target_uses_spaces(target_lang: str | None) -> bool:
    """Whether ``target_lang`` is a space-delimited language (CJK is not)."""
    if not target_lang:
        return False
    base = re.split(r"[-_]", target_lang.strip().lower(), maxsplit=1)[0]
    return base not in _SPACELESS_TARGET_LANGS


def _needs_separator(left: str, right: str) -> bool:
    """Whether two adjacent translated fragments need a space between them."""
    if not left or not right:
        return False
    last, first = left[-1], right[0]
    if last.isspace() or first.isspace():
        return False
    if first in _NO_SPACE_BEFORE or last in _NO_SPACE_AFTER:
        return False
    if last in _SPACE_AFTER or first in _SPACE_BEFORE:
        return True
    return last.isalnum() and first.isalnum()


def ensure_inline_run_spacing(text: str, target_lang: str | None) -> str:
    """Insert missing spaces between restored inline runs (Issue #314).

    ``bx``/``ex`` wrap each source run. When the source is CJK the runs are
    adjacent by design, and the LLM tends to translate each run as its own
    fragment without adding the separators the target language needs:
    ``Chapter<ex/><bx/>Two:`` instead of ``Chapter Two:``.

    Only runs separated by inline markup are considered, and only for
    space-delimited target languages: CJK targets (zh/ja/ko) are returned
    untouched because they do not use word spaces. The inserted space is
    appended to the preceding fragment, i.e. inside the run that just ended,
    so it survives run-level formatting in the downstream DOCX writer.

    Idempotent: already separated fragments are left alone.
    """
    if not text or not _target_uses_spaces(target_lang):
        return text

    matches = list(_INLINE_TAG_RE.finditer(text))
    if not matches:
        return text

    # Split into text / markup tokens, keeping markup as a barrier.
    tokens: list[list[str]] = []
    last_end = 0
    for match in matches:
        tokens.append(["text", text[last_end:match.start()]])
        tokens.append(["tag", match.group(0)])
        last_end = match.end()
    tokens.append(["text", text[last_end:]])

    prev_text: int | None = None
    for idx, (kind, value) in enumerate(tokens):
        if kind != "text" or not value:
            continue
        if prev_text is not None:
            left = tokens[prev_text][1]
            if _needs_separator(left, value):
                tokens[prev_text][1] = left + " "
        prev_text = idx

    return "".join(value for _, value in tokens)


def replace_tags_with_placeholders(source_xml: str) -> tuple[str, dict[str, str]]:
    """Replace XML tags in source with placeholders.

    Args:
        source_xml: Raw XLIFF source with tags

    Returns:
        Tuple of (text_with_placeholders, shield_map)

    """
    shield_map = {}
    text = source_xml

    # Process in order: x, bx, ex tags
    for tag_type in ['x', 'bx', 'ex']:
        pattern = re.compile(rf'<{tag_type}[^>]*id="([^"]+)"[^>]*/>')
        matches = list(pattern.finditer(text))

        # Process in reverse order to maintain positions
        for match in reversed(matches):
            tag_id = match.group(1)
            placeholder = f'{{{{_OL_XTAG_{tag_type}_{tag_id}_}}}}'
            shield_map[f'{tag_type}_{tag_id}'] = match.group(0)
            text = text[:match.start()] + placeholder + text[match.end():]

    return text, shield_map
