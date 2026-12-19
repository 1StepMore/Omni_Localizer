import re

CODE_PATTERN = re.compile(r'(```[\w]*\n[\s\S]*?```)')
INLINE_CODE_PATTERN = re.compile(r'`([^`]+)`')
# E2E-77: require a LaTeX marker (backslash command, ^, or _) inside
# the dollar-delimited run so currency text like "Price: $5.99 and $10
# each" is not matched as math.
MATH_PATTERN = re.compile(
    r'\$\$([^$]+)\$\$'
    r'|'
    r'\$([^$\n]+?[\\\^_][^$]*?)\$'
)
LINK_PATTERN = re.compile(r'(?<!!)\[([^\]]*)\]\(([^\)]+)\)')
IMAGE_PATTERN = re.compile(r'!\[([^\]]*)\]\(([^\)]+)\)')
HTML_BLOCK_PATTERN = re.compile(
    r'<([a-zA-Z][a-zA-Z0-9]*)[^>]*>[\s\S]*?</\1>|<([a-zA-Z][a-zA-Z0-9]*)[^>]*/>'
)
# OL#284: an HTML comment is markup, never prose. Left unprotected it reaches
# the LLM (inline comments inside a paragraph) and the en→zh punctuation pass
# (every ``<!-- ... -->``), turning ``<!-- chapter: c1.xhtml -->`` into
# ``<！-- chapter： c1。xhtml -->``. Shielded as ``[OL:HTMLC:NNNN]`` and
# restored byte-identical; the punctuation pass protects it separately.
HTML_COMMENT_PATTERN = re.compile(r'<!--[\s\S]*?-->')
AUTOLINK_PATTERN = re.compile(r'<((https?|ftp|mailto):[^\s<>]+)>')

# OL#286: machine tokens (timecodes, version numbers, IPv4 addresses and
# issue/PR ids) are not natural language. Left to the LLM they get
# "translated" into shapes downstream parsers reject -- a real en→zh run
# turned the SRT timecode 00:01:23,450 into 00：01：23，450 (full-width
# colon/comma). They are shielded with [OL:TOKEN:NNNN] markers (keys
# token_NNNN) exactly like inline code, and restored through the same
# shield_map channel. Each pattern only matches shapes that cannot be
# ordinary prose; the ratio 3:2 deliberately does NOT match.
TIMECODE_PATTERN = re.compile(
    r'(?<!\d)'
    r'(?:'
    r'\d{1,2}:\d{2}:\d{2}[,.]\d{1,3}'   # HH:MM:SS,mmm (SRT/VTT)
    r'|\d{1,2}:\d{2}:\d{2}'             # HH:MM:SS
    r'|\d{1,2}:\d{2}'                   # MM:SS
    r')'
    r'(?!\d)'
)
VERSION_PATTERN = re.compile(
    r'(?<![\d.])v?\d+\.\d+\.\d+'
    r'(?:-[0-9A-Za-z]+(?:\.[0-9A-Za-z]+)*)?'
    r'(?![\d.])'
)
IPV4_PATTERN = re.compile(r'(?<![\d.])\d{1,3}(?:\.\d{1,3}){3}(?![\d.])')
ISSUE_PATTERN = re.compile(r'(?<!\d)(?:#|GH-|PR-)\d{2,6}(?!\d)')

# Ordered on purpose: IPv4 runs before VERSION so 192.168.0.1 is not
# partially consumed as the version 192.168.0.
TOKEN_PATTERNS = (
    TIMECODE_PATTERN,
    IPV4_PATTERN,
    VERSION_PATTERN,
    ISSUE_PATTERN,
)

# E2E-78: switch from \x00OL_TYPE_NNNN\x00 (NUL-delimited) to
# [OL:TYPE:NNNN] (ASCII-delimited). Real LLMs frequently strip or
# mangle the NUL control character, which silently dropped shielded
# content during unshield. The new format is unambiguous vs the
# markdown link / image grammar (no `!` prefix, no `](` close).
PLACEHOLDER_PATTERN = re.compile(r'\[OL:([A-Z_]+):(\d{4})\]')

# Image ref scanner for the post-unshield integrity self-check (#244 F3).
IMAGE_REF_RE = re.compile(r'!\[([^\]]*)\]\(([^)]+)\)')

# OL#282: fragments that carry no natural language. Used by the MD unit
# dispatch (skip the LLM call) and by Gate 5 (SOURCE_COPY cannot fire on a
# unit that had nothing to translate).
_HTML_TAG_RE = re.compile(r'<[^>]+>')
_HTML_ENTITY_RE = re.compile(r'&(?:[a-zA-Z]+|#\d+|#x[0-9a-fA-F]+);')
_REF_IMAGE_PATTERN = re.compile(r'!\[[^\]]*\]\[[^\]]*\]')
_LINK_REF_DEFINITION_RE = re.compile(r'^\s*\[[^\]]+\]:\s*\S+.*$', re.MULTILINE)
_BARE_URL_RE = re.compile(r'(?:https?|ftp)://\S+|www\.\S+|mailto:\S+')
_OL_XTAG_PLACEHOLDER_RE = re.compile(
    r'\{\{_OL_[A-Z]+_[A-Za-z0-9_]+_\}\}|\{\{OLXTAG(?:bx|ex|x)\d+\}\}'
)


def is_untranslatable_markup(text: str) -> bool:
    """Whether ``text`` is only markup, with no natural language to translate.

    A markdown paragraph that is just an image line shields down to
    ``[OL:IMG:NNNN]`` markers. Sent to the LLM it can only be echoed back,
    which the #189 SOURCE_COPY gate then counts as an untranslated unit and
    fail-closes the whole document (OL#282). HTML comments, bare URLs,
    horizontal rules and similar structural fragments have the same shape.

    Everything that is markup is stripped -- OL shield markers, markdown
    images/links, HTML tags and entities, reference definitions, bare URLs,
    inline code and math -- and the remainder is checked for at least one
    letter. Digits and punctuation alone are not translatable either.
    """
    stripped = text
    for pattern in (
        HTML_COMMENT_PATTERN,
        PLACEHOLDER_PATTERN,
        _OL_XTAG_PLACEHOLDER_RE,
        _HTML_TAG_RE,
        _HTML_ENTITY_RE,
        _LINK_REF_DEFINITION_RE,
        IMAGE_PATTERN,
        _REF_IMAGE_PATTERN,
        LINK_PATTERN,
        _BARE_URL_RE,
        INLINE_CODE_PATTERN,
        MATH_PATTERN,
    ):
        stripped = pattern.sub(' ', stripped)
    return not any(ch.isalpha() for ch in stripped)

# Map from shield_map key prefix to marker type name
_KEY_TO_TYPE = {
    'code': 'CODE',
    'inline_code': 'CODE_i',
    'math': 'MATH',
    'link': 'LINK',
    'image': 'IMG',
    'html_block': 'HTML',
    'html_comment': 'HTMLC',
    'autolink': 'AUTOLINK',
    'token': 'TOKEN',
}


class ShieldIntegrityError(RuntimeError):
    """A shielded span was not restored verbatim (OL#286/#288 self-check)."""


def _make_marker(type_name: str, index: int) -> str:
    return f"[OL:{type_name}:{index:04d}]"


def _key_to_marker(key: str) -> str:
    prefix, _, index_str = key.rpartition('_')
    type_name = _KEY_TO_TYPE.get(prefix, prefix.upper())
    return _make_marker(type_name, int(index_str))


def shield_machine_tokens(
    text: str, shield_map: dict[str, str], counter: int = 0,
) -> tuple[str, int]:
    """Shield machine tokens in ``text`` into ``shield_map``.

    Shared by :func:`shield_markdown` (MD channel) and the MD unit
    extractor so both paths protect the same shapes. Keys are
    ``token_NNNN`` (restored by :func:`unshield_markdown`), starting at
    ``counter``. Returns ``(shielded_text, next_counter)``.
    """
    for pattern in TOKEN_PATTERNS:
        for match in reversed(list(pattern.finditer(text))):
            shield_map[f'token_{counter:04d}'] = match.group(0)
            text = (
                text[:match.start()]
                + _make_marker('TOKEN', counter)
                + text[match.end():]
            )
            counter += 1
    return text, counter


def shield_markdown(md_text: str) -> tuple[str, dict[str, str]]:
    """Shield MD constructs that must survive translation untouched.

    Returns (shielded_text, shield_map) where shield_map maps short keys
    (e.g. 'link_0000') to the original content that was replaced.
    """
    shield_map: dict[str, str] = {}
    text = md_text
    counters = {k: 0 for k in _KEY_TO_TYPE}

    # 1. Fenced code blocks
    for match in reversed(list(CODE_PATTERN.finditer(text))):
        idx = counters['code']
        counters['code'] += 1
        key = f"code_{idx:04d}"
        marker = _make_marker('CODE', idx)
        shield_map[key] = match.group(1)
        text = text[:match.start()] + marker + text[match.end():]

    # 2. Inline code
    for match in reversed(list(INLINE_CODE_PATTERN.finditer(text))):
        idx = counters['inline_code']
        counters['inline_code'] += 1
        key = f"inline_code_{idx:04d}"
        marker = _make_marker('CODE_i', idx)
        # Store the full span (backticks included): the marker replaces the
        # whole match, so keeping only group(1) would silently drop the
        # delimiters on restore (OL#288).
        shield_map[key] = match.group(0)
        text = text[:match.start()] + marker + text[match.end():]

    # 3. Math (block $$..$$ and inline $..$)
    for match in reversed(list(MATH_PATTERN.finditer(text))):
        idx = counters['math']
        counters['math'] += 1
        key = f"math_{idx:04d}"
        marker = _make_marker('MATH', idx)
        shield_map[key] = match.group(0)
        text = text[:match.start()] + marker + text[match.end():]

    # 4. Links
    for match in reversed(list(LINK_PATTERN.finditer(text))):
        idx = counters['link']
        counters['link'] += 1
        key = f"link_{idx:04d}"
        marker = _make_marker('LINK', idx)
        shield_map[key] = match.group(0)
        text = text[:match.start()] + marker + text[match.end():]

    # 5. Images
    for match in reversed(list(IMAGE_PATTERN.finditer(text))):
        idx = counters['image']
        counters['image'] += 1
        key = f"image_{idx:04d}"
        marker = _make_marker('IMG', idx)
        shield_map[key] = match.group(0)
        text = text[:match.start()] + marker + text[match.end():]

    # 6. HTML blocks
    for match in reversed(list(HTML_BLOCK_PATTERN.finditer(text))):
        idx = counters['html_block']
        counters['html_block'] += 1
        key = f"html_block_{idx:04d}"
        marker = _make_marker('HTML', idx)
        shield_map[key] = match.group(0)
        text = text[:match.start()] + marker + text[match.end():]

    # 7. HTML comments (OL#284) -- after code/links/images/HTML blocks, so a
    # comment inside them is already part of the outer span, and before
    # autolinks/machine tokens, which may sit inside a comment. When spans
    # nest either way, unshield restores them in dependency order.
    for match in reversed(list(HTML_COMMENT_PATTERN.finditer(text))):
        idx = counters['html_comment']
        counters['html_comment'] += 1
        key = f"html_comment_{idx:04d}"
        marker = _make_marker('HTMLC', idx)
        shield_map[key] = match.group(0)
        text = text[:match.start()] + marker + text[match.end():]

    # 8. Autolinks
    for match in reversed(list(AUTOLINK_PATTERN.finditer(text))):
        idx = counters['autolink']
        counters['autolink'] += 1
        key = f"autolink_{idx:04d}"
        marker = _make_marker('AUTOLINK', idx)
        shield_map[key] = match.group(0)
        text = text[:match.start()] + marker + text[match.end():]

    # 9. Machine tokens (OL#286) -- after inline code / links / images /
    # HTML / comments / autolinks so already-shielded spans are never touched.
    text, counters['token'] = shield_machine_tokens(
        text, shield_map, counters['token'],
    )

    return text, shield_map


def _image_ref_stem(path: str) -> str:
    """Alphanumeric-only basename key, tolerant of underscore mangling."""
    name = path.rstrip("/").split("/")[-1]
    return re.sub(r"[^0-9A-Za-z]", "", name)


def restore_image_ref_integrity(text: str, shield_map: dict[str, str]) -> str:
    """Post-unshield self-check (#244 F3, finding T13-02b): every image ref
    in the restored text must be one of the shielded originals.

    Real LLMs occasionally mangle shielded image refs while translating
    around them (verified: underscores stripped inside the path and target-
    language text glued into the URL, producing an unresolvable ref that
    backfill then drops — the src=2 out=1 loss signature). This check
    rewrites any ref whose path no longer matches an original, but whose
    alphanumeric basename still does, back to the original value. Exact
    refs pass untouched; refs matching nothing are left with a warning
    (never silently invented).
    """
    import logging

    log = logging.getLogger("ol_md.shield")
    originals: list[tuple[str, str]] = []
    for value in shield_map.values():
        if not value:
            continue
        m = IMAGE_REF_RE.match(value.strip())
        if m:
            originals.append((value.strip(), m.group(2)))
    if not originals:
        return text

    unused = list(range(len(originals)))

    def _fix(m: re.Match) -> str:
        ref, path = m.group(0), m.group(2)
        for idx in list(unused):
            if path == originals[idx][1]:
                unused.remove(idx)
                return ref
        want = _image_ref_stem(path)
        if want:
            for idx in list(unused):
                if want == _image_ref_stem(originals[idx][1]):
                    unused.remove(idx)
                    log.info(
                        "restore_image_ref_integrity: repaired mangled image "
                        "ref %r -> original", path,
                    )
                    return originals[idx][0]
        log.warning(
            "restore_image_ref_integrity: image ref %r matches no shielded "
            "original; left unchanged", path,
        )
        return ref

    return IMAGE_REF_RE.sub(_fix, text)


def _verify_machine_token_restoration(
    shielded_text: str,
    restored_text: str,
    shield_map: dict[str, str],
) -> None:
    """OL#286 self-check: machine tokens must come back byte-identical.

    The legacy shield families deliberately degrade to an ``OL_WARN`` block
    when a marker is dropped (E2E-78 contract), but a machine token is not
    prose: a lost or duplicated marker silently changes a timecode, version,
    IPv4 address or issue id. For the token family the marker count in the
    shielded text must match the number of ``token_NNNN`` entries in
    ``shield_map`` one-to-one, and every original token must reappear
    verbatim in the restored text. Any mismatch raises instead of degrading.
    """
    token_items = {k: v for k, v in shield_map.items() if k.startswith('token_')}
    if not token_items:
        return
    found = sum(shielded_text.count(_key_to_marker(k)) for k in token_items)
    if found != len(token_items):
        raise ShieldIntegrityError(
            "machine-token marker count mismatch: shield_map has "
            f"{len(token_items)} token(s), shielded text carries {found} marker(s)"
        )
    for key, original in token_items.items():
        if original not in restored_text:
            raise ShieldIntegrityError(
                f"machine token {key} ({original!r}) missing from restored text"
            )


def unshield_markdown(
    translated_text: str, shield_map: dict[str, str], strict: bool = False,
) -> str:
    """Restore the original content for each shielded marker in the text.

    E2E-78: missing markers are appended at the end under an
    OL_WARN:missing_shields HTML comment so content is never silently
    lost. OL#286 machine tokens are stricter: a dropped or duplicated
    token marker raises :class:`ShieldIntegrityError` instead.

    ``strict`` (OL#288) extends that fail-closed behaviour to every entry
    in ``shield_map``: a dropped or duplicated marker raises instead of
    degrading to the append-at-end path. The MD unit pipeline opts in;
    direct/legacy callers keep the E2E-78 contract.

    Markers may be nested inside one another (a link inside an HTML comment,
    a comment inside an HTML block): restoring the outer span reveals the
    inner marker, so entries are restored over repeated passes until none
    progress. Only entries that never surface are reported missing.
    """
    import logging
    log = logging.getLogger("ol_md.shield")
    result = translated_text
    pending = dict(shield_map)
    missing: list[tuple[str, str]] = []
    while pending:
        progressed = False
        for key in list(pending):
            original_content = pending[key]
            marker = _key_to_marker(key)
            count = result.count(marker)
            if count == 0:
                continue
            # Replace only the first occurrence; strip any extras the LLM
            # may have duplicated.  str.replace(marker, original_content)
            # replaces ALL occurrences, which duplicates image refs when
            # the LLM repeats a shielded marker (T13-02 residual flaky).
            result = result.replace(marker, original_content, 1)
            if count > 1:
                if strict:
                    raise ShieldIntegrityError(
                        f"shield marker {key} ({marker}) appears {count} "
                        "time(s) in model output; expected exactly one"
                    )
                result = result.replace(marker, '')
                log.warning(
                    "unshield_markdown: marker %s appeared %d times in LLM output; "
                    "replaced first, removed %d extra(s)",
                    marker, count, count - 1,
                )
            del pending[key]
            progressed = True
        if not progressed:
            missing = list(pending.items())
            break
    if missing:
        if strict:
            raise ShieldIntegrityError(
                "shield marker(s) missing from model output: "
                + ", ".join(key for key, _ in missing)
            )
        warn_lines = ["<!-- OL_WARN:missing_shields " + ",".join(k for k, _ in missing) + " -->"]
        for _, content in missing:
            warn_lines.append(content)
        warn_block = "\n\n" + "\n".join(warn_lines) + "\n"
        result = result + warn_block
        log.warning(
            "unshield_markdown: %d marker(s) missing from LLM output; "
            "appended originals to end with OL_WARN comment",
            len(missing),
        )
    # #244 F3: heal model-mangled image refs (underscore-stripped paths,
    # garbage glued into the URL) back to their shielded originals.
    result = restore_image_ref_integrity(result, shield_map)
    # OL#286: never let a machine token be dropped or duplicated silently.
    _verify_machine_token_restoration(translated_text, result, shield_map)
    return result


def get_placeholders_in_text(text: str) -> list[str]:
    """Return the list of placeholder type names found in text."""
    return [m.group(1) for m in PLACEHOLDER_PATTERN.finditer(text)]
