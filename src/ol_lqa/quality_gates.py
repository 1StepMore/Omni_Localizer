"""Post-translation quality gates for OL (Issue #56).

All gates are pure functions: no LLM calls, no I/O, no side effects.
Warnings follow the ``OL_WARN: <CODE>`` convention established by the
existing codebase (e.g. ``xliff_bus.py:check_cross_unit_uniqueness()``).

Environment variables (read at call time when arguments are ``None``):

* ``OL_LENGTH_RATIO_MIN`` — default lower bound for Gate 3 (fallback 0.5)
* ``OL_LENGTH_RATIO_MAX`` — default upper bound for Gate 3 (fallback 3.0)
* ``OL_TARGET_LOCALE`` — default locale for Gate 4 (e.g. ``en-US``)
"""

from __future__ import annotations

import logging
import os
import re
from typing import Any

from ol_post.punctuation import normalize_to_english
from ol_md.shield import is_untranslatable_markup

_logger = logging.getLogger(__name__)

# Patterns for inline tags (XLIFF inline codes)
_RE_BX = re.compile(r"<bx")
_RE_EX = re.compile(r"<ex")
_RE_X = re.compile(r"<x(?![a-z])")  # <x followed by non-letter (tag) vs <xbox

# Date leakage: CJK date YYYY年MM月DD日
_RE_CJK_DATE = re.compile(r"\d{4}\s*年\s*\d{1,2}\s*月\s*\d{1,2}\s*日")

# Digit grouping patterns
# EU: 1.000.000,00 — digits with dots and a comma as decimal
_RE_EU_GROUPING = re.compile(r"\d{1,3}(?:\.\d{3})+,\d{2}")
# US: 1,000,000.00 — digits with commas and a dot as decimal
_RE_US_GROUPING = re.compile(r"\d{1,3}(?:,\d{3})+\.\d{2}")

# Currency symbols
_CURRENCY_SYMBOLS = {"$", "€", "£", "¥"}

# Non-CJK locales that should not contain CJK date patterns
_NON_CJK_LOCALES = {"en", "fr", "de", "es", "pt", "it"}

# CJK character range (used by Gate 6 script-consistency check)
_RE_CJK = re.compile(r"[\u4e00-\u9fff]")

# OL#142: script ranges per source-language family, used by Gate 5 to decide
# whether the *source* text can plausibly be in the declared source language.
# OPP synthesises English structural headings (e.g. ``Images``) inside
# otherwise-Chinese documents, so a zh→en unit whose source is ``Images``
# can never be "translated" — the echo is correct output, not a skipped
# translation. One character of the declared script is enough to keep the
# check armed; zero characters means the guard must stand down.
_SCRIPT_RANGES: dict[str, str] = {
    # Chinese: CJK Unified Ideographs (+ Ext A, compatibility ideographs)
    "zh": r"\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff",
    # Japanese: kana (+ half-width katakana) and kanji
    "ja": r"\u3040-\u30ff\u31f0-\u31ff\u3400-\u4dbf\u4e00-\u9fff",
    # Korean: Hangul syllables, Jamo, compatibility Jamo
    "ko": r"\u1100-\u11ff\u3130-\u318f\uac00-\ud7af",
    # Cyrillic: Russian, Ukrainian, Bulgarian (and siblings)
    "ru": r"\u0400-\u04ff",
    "uk": r"\u0400-\u04ff",
    "bg": r"\u0400-\u04ff",
    # Arabic script: Arabic, Persian, Urdu (+ presentation forms)
    "ar": r"\u0600-\u06ff\u0750-\u077f\ufb50-\ufdff\ufe70-\ufeff",
    "fa": r"\u0600-\u06ff\u0750-\u077f\ufb50-\ufdff\ufe70-\ufeff",
    "ur": r"\u0600-\u06ff\u0750-\u077f\ufb50-\ufdff\ufe70-\ufeff",
    # Devanagari: Hindi, Marathi, Nepali
    "hi": r"\u0900-\u097f",
    "mr": r"\u0900-\u097f",
    "ne": r"\u0900-\u097f",
    "th": r"\u0e00-\u0e7f",
    "he": r"\u0590-\u05ff",
    "el": r"\u0370-\u03ff\u1f00-\u1fff",
}

# Latin-script languages: basic ASCII letters plus Latin-1 Supplement,
# Latin Extended-A/B (U+00C0–U+024F) and Latin Extended Additional
# (U+1E00–U+1EFF, which carries Vietnamese tone marks).
_LATIN_SCRIPT_LANGS = frozenset({
    "en", "fr", "de", "es", "pt", "it", "nl", "pl", "cs", "sv", "da", "no",
    "fi", "tr", "vi", "id", "ms", "ro", "hu", "sk", "sl", "hr", "ca", "gl",
    "et", "lt", "lv", "is", "sq", "af", "sw", "tl", "fil", "cy", "ga",
})
_LATIN_SCRIPT_RANGES = r"A-Za-z\u00c0-\u024f\u1e00-\u1eff"

# Languages that mean "unknown" to the guard: no script can be assumed.
_UNKNOWN_SRC_LANGS = frozenset({"", "auto", "unknown", "und", "none"})


def _source_script_pattern(src_lang: str | None) -> re.Pattern[str] | None:
    """Return the script pattern for *src_lang*, or ``None`` when unknown.

    ``src_lang`` is the CLI ``--source-lang`` value and may be a locale
    (``zh-CN``, ``en-US``) or the literal ``auto`` produced by language
    detection.  Normalisation is ``split("-")[0].lower()``.

    ``None`` means "no guard": an unknown or auto source language must not
    change Gate 5 behaviour (OL#142).
    """
    if not src_lang:
        return None
    base = src_lang.split("-")[0].strip().lower()
    if base in _UNKNOWN_SRC_LANGS:
        return None
    ranges = _SCRIPT_RANGES.get(base)
    if ranges is None and base in _LATIN_SCRIPT_LANGS:
        ranges = _LATIN_SCRIPT_RANGES
    if ranges is None:
        return None
    return re.compile(f"[{ranges}]")


def _has_source_script(text: str, src_lang: str | None) -> bool:
    """Whether *text* contains at least one character of *src_lang*'s script.

    Returns ``True`` (i.e. "the guard cannot rule this out") when the source
    language is unknown, so callers keep their pre-#142 behaviour.
    """
    pattern = _source_script_pattern(src_lang)
    if pattern is None:
        return True
    return pattern.search(text) is not None

# Protocol/metadata artifacts that should never appear in translated text
_RE_PROTOCOL_ARTIFACTS = [
    re.compile(r"\[USERTEXTSTART\]"),
    re.compile(r"\[USERTEXTEND\]"),
    re.compile(r"\[/USERTEXTSTART\]"),
    re.compile(r"\[USER_TEXT_START\]"),
    re.compile(r"\[USER_TEXT_END\]"),
    re.compile(r"\[OUT-OF-BAND"),
    re.compile(r"\[/OUT-OF-BAND"),
    re.compile(r"\[INST\]"),
    re.compile(r"\[/INST\]"),
    re.compile(r"\[SYSTEM_PROMPT\]"),
    re.compile(r"\[/SYSTEM_PROMPT\]"),
    re.compile(r"\[THINKING\]"),
    re.compile(r"\[/THINKING\]"),
    re.compile(r"\[ASSISTANT\]"),
    re.compile(r"\[/ASSISTANT\]"),
]

# EU locales (using comma as decimal separator)
_EU_LOCALES = {"de", "fr", "es", "it", "pt"}

# British → American spelling map (key: GB spelling, value: US spelling)
_GB_TO_US_SPELLINGS: dict[str, str] = {
    "metre": "meter",
    "colour": "color",
    "centre": "center",
    "favour": "favor",
    "behaviour": "behavior",
    "labour": "labor",
    "neighbour": "neighbor",
    "honour": "honor",
    "armour": "armor",
    "flavour": "flavor",
    "harbour": "harbor",
    "rumour": "rumor",
    "savour": "savor",
    "parlour": "parlor",
    "theatre": "theater",
    "travelling": "traveling",
    "cancelled": "canceled",
    "modelled": "modeled",
    "fuelled": "fueled",
    "litre": "liter",
    "fibre": "fiber",
    "calibre": "caliber",
    "lustre": "luster",
    "sceptre": "scepter",
    "defence": "defense",
    "offence": "offense",
    "licence": "license",
    "practise": "practice",
    "pretence": "pretense",
    "analyse": "analyze",
    "breathalyse": "breathalyze",
    "catalyse": "catalyze",
    "dialyse": "dialyze",
    "hydrolyse": "hydrolyze",
    "paralyse": "paralyze",
    "ageing": "aging",
    "pyjamas": "pajamas",
    "grey": "gray",
    "cosy": "cozy",
    "mould": "mold",
    "moult": "molt",
    "smoulder": "smolder",
    "sulphur": "sulfur",
    "tyre": "tire",
    "aluminium": "aluminum",
    "cheque": "check",
    "draught": "draft",
    "jewellery": "jewelry",
    "plough": "plow",
    "programme": "program",
    "storey": "story",
}

# Reverse: American → British
_US_TO_GB_SPELLINGS: dict[str, str] = {v: k for k, v in _GB_TO_US_SPELLINGS.items()}
# Add some US-only terms not covered by the GB→US map
_US_TO_GB_SPELLINGS.update({
    "apologize": "apologise",
    "organize": "organise",
    "recognize": "recognise",
    "customize": "customise",
    "realize": "realise",
})

# Collect all GB spellings and US spellings for quick lookup
_GB_SPELLINGS_SET = set(_GB_TO_US_SPELLINGS.keys())
_US_SPELLINGS_SET = set(_US_TO_GB_SPELLINGS.keys())


# ---------------------------------------------------------------------------
# Gate 1: Inline tag counts
# ---------------------------------------------------------------------------


def _count_tag(text: str, pattern: re.Pattern[str]) -> int:
    """Count occurrences of a tag pattern in *text*."""
    return len(pattern.findall(text))


def check_inline_tag_counts(source: str, target: str) -> list[str]:
    """Gate 1 — verify inline tag parity between source and target.

    Counts ``<bx``, ``<ex``, and ``<x`` (standalone placeholder) occurrences
    in both strings.  If the count differs for any tag type, emits a warning.

    Returns:
        List of ``OL_WARN: INLINE_TAG_MISMATCH`` strings (empty if clean).
    """
    warnings: list[str] = []

    tag_types = [
        ("bx", _RE_BX),
        ("ex", _RE_EX),
        ("x", _RE_X),
    ]

    for tag_name, pattern in tag_types:
        src_count = _count_tag(source, pattern)
        tgt_count = _count_tag(target, pattern)
        if src_count != tgt_count:
            warnings.append(
                f"OL_WARN: INLINE_TAG_MISMATCH — tag <{tag_name} "
                f"count differs: source has {src_count}, target has {tgt_count}"
            )

    return warnings


# ---------------------------------------------------------------------------
# Gate 2: Terminology consistency
# ---------------------------------------------------------------------------


def check_terminology_consistency(target: str, glossary: dict[str, Any]) -> list[str]:
    """Gate 2 — check that glossary terms are used consistently in *target*.

    For each glossary entry that has a ``translation`` string, checks whether
    *both* the source term and the translation appear in *target*
    (case-insensitive).  If both appear and they are different strings, the
    translator has mixed translated and untranslated forms — an inconsistency.

    Example:
        Glossary: ``{"file": {"translation": "fichier"}}``
        Target:   ``"Ouvrez le fichier. Close the file."``
        → Both ``"fichier"`` and ``"file"`` appear → warning emitted.

    Returns:
        List of ``OL_WARN: TERMINOLOGY_INCONSISTENCY`` strings (empty if clean).
    """
    warnings: list[str] = []

    for source_term, entry in glossary.items():
        translation = entry.get("translation")
        if not isinstance(translation, str) or not translation:
            continue

        source_lower = source_term.lower()
        translation_lower = translation.lower()

        # Skip if source and translation are the same (no ambiguity)
        if source_lower == translation_lower:
            continue

        # Check if both source term and translation appear in target
        source_pattern = re.compile(re.escape(source_term), re.IGNORECASE)
        trans_pattern = re.compile(re.escape(translation), re.IGNORECASE)

        source_found = source_pattern.search(target) is not None
        trans_found = trans_pattern.search(target) is not None

        if source_found and trans_found:
            warnings.append(
                f"OL_WARN: TERMINOLOGY_INCONSISTENCY — term "
                f'"{source_term}" appears as both "{source_term}" '
                f'and "{translation}" in target'
            )

    return warnings


# ---------------------------------------------------------------------------
# Gate 3: Length ratio
# ---------------------------------------------------------------------------


def _parse_float_env(name: str, default: float) -> float:
    """Parse a float from an env var, returning *default* on failure."""
    raw = os.environ.get(name)
    if raw is None:
        return default
    try:
        return float(raw)
    except (ValueError, TypeError):
        _logger.warning("Invalid %s=%r, falling back to %s", name, raw, default)
        return default


def check_length_ratio(
    source: str,
    target: str,
    min_ratio: float | None = None,
    max_ratio: float | None = None,
) -> list[str]:
    """Gate 3 — check that ``len(target) / len(source)`` is within bounds.

    When *min_ratio* / *max_ratio* are ``None``, values are read from
    environment variables ``OL_LENGTH_RATIO_MIN`` / ``OL_LENGTH_RATIO_MAX``
    respectively, falling back to 0.5 / 3.0.

    Returns:
        List of ``OL_WARN: LENGTH_RATIO`` strings (empty if within bounds).
    """
    src_len = len(source)
    if src_len == 0:
        return []  # avoid division by zero

    min_r = min_ratio if min_ratio is not None else _parse_float_env("OL_LENGTH_RATIO_MIN", 0.5)
    max_r = max_ratio if max_ratio is not None else _parse_float_env("OL_LENGTH_RATIO_MAX", 3.0)

    ratio = len(target) / src_len

    if ratio < min_r:
        return [
            f"OL_WARN: LENGTH_RATIO — target/source length ratio {ratio:.2f} "
            f"is below minimum {min_r}"
        ]
    if ratio > max_r:
        return [
            f"OL_WARN: LENGTH_RATIO — target/source length ratio {ratio:.2f} "
            f"is above maximum {max_r}"
        ]

    return []


# ---------------------------------------------------------------------------
# Gate 6 — Source script fragments in target
# ---------------------------------------------------------------------------


def check_source_script_fragments(
    source: str,
    target: str,
    target_locale: str | None = None,
) -> list[str]:
    """Gate 6 — detect CJK characters that leaked into a non-CJK target.

    When the source text contains CJK characters (``\\u4e00-\\u9fff``) and
    the target locale is a non-CJK locale (en, fr, de, es, pt, it…), any
    CJK characters remaining in the target are translation residuals and
    almost certainly an error (the LLM left source text unchanged).

    Suppressed (returns [] silently) when:
    * Neither source nor target contains any CJK characters.
    * The target locale is a CJK locale (zh, ja, ko).

    Args:
        source: Original source text.
        target: Translated target text.
        target_locale: Target locale string (e.g. "en-US").  Only the
            language part (first two chars) is checked.  Falls back to
            the ``OL_TARGET_LOCALE`` env var.

    Returns:
        ``OL_WARN: SOURCE_SCRIPT_FRAGMENT`` for each CJK codepoint
        found in the target (deduplicated), or empty list.
    """
    if not source and not target:
        return []
    cjk_in_source = _RE_CJK.search(source)
    cjk_in_target = _RE_CJK.findall(target)
    if not cjk_in_target:
        return []
    if not cjk_in_source:
        return []

    locale_str = target_locale or os.environ.get("OL_TARGET_LOCALE", "")
    lang = locale_str.split("-")[0].split("_")[0].lower() if locale_str else "en"
    if lang in {"zh", "ja", "ko"}:
        return []  # target locale is CJK — CJK in target is expected

    # Deduplicate by unique CJK character
    seen: set[str] = set()
    result: list[str] = []
    for char in cjk_in_target:
        if char not in seen:
            seen.add(char)
            result.append(
                f"OL_WARN: SOURCE_SCRIPT_FRAGMENT — "
                f"CJK character {char!r} (U+{ord(char):04X}) "
                f"found in non-CJK target locale '{locale_str or 'en'}'"
            )
    return result


def _normalize_locale(target_locale: str | None) -> str | None:
    """Resolve locale from argument or env var ``OL_TARGET_LOCALE``."""
    if target_locale is not None:
        return target_locale
    raw = os.environ.get("OL_TARGET_LOCALE")
    if raw:
        return raw
    return None


def _get_language_code(locale: str) -> str:
    """Extract the primary language code from a locale string.

    ``en-US`` → ``en``, ``fr-FR`` → ``fr``, ``zh-CN`` → ``zh``.
    """
    return locale.split("-")[0].lower()


def _check_currency_mixing(target: str) -> list[str]:
    """Check for ≥2 distinct currency symbols in *target*."""
    found = {s for s in _CURRENCY_SYMBOLS if s in target}
    if len(found) >= 2:
        symbols = " ".join(sorted(found))
        return [f"OL_WARN: CURRENCY_MIXING — multiple currency symbols found: {symbols}"]
    return []


def _check_date_leakage(target: str, language_code: str) -> list[str]:
    """Check for CJK date patterns in non-CJK locales."""
    if language_code in _NON_CJK_LOCALES and _RE_CJK_DATE.search(target):
        return ["OL_WARN: DATE_LEAKAGE — CJK date pattern (YYYY年MM月DD日) found in non-CJK locale"]
    return []


def _check_digit_grouping(target: str, language_code: str, locale: str) -> list[str]:
    """Check for mismatched digit grouping conventions."""
    warnings: list[str] = []

    if locale == "en-US":
        # en-US should not use EU grouping (dots as thousand sep, comma as decimal)
        if _RE_EU_GROUPING.search(target):
            warnings.append(
                "OL_WARN: DIGIT_GROUPING — EU format (1.000.000,00) detected in en-US locale"
            )
    elif language_code in _EU_LOCALES:
        # EU locales should not use US grouping (commas as thousand sep, dot as decimal)
        if _RE_US_GROUPING.search(target):
            lang_upper = language_code.upper()
            warnings.append(
                f"OL_WARN: DIGIT_GROUPING — US format (1,000,000.00) detected in {lang_upper} locale"
            )

    return warnings


def _check_unit_spelling(target: str, language_code: str, locale: str) -> list[str]:
    """Check for GB/US spelling mismatches per locale."""
    target_lower = target.lower()
    warnings: list[str] = []

    if locale == "en-US":
        # British spellings in US English
        found_gb = [w for w in _GB_SPELLINGS_SET if w in target_lower]
        if found_gb:
            warnings.append(
                "OL_WARN: UNIT_SPELLING — British spellings found in en-US locale: "
                + ", ".join(sorted(found_gb))
            )
    elif locale == "en-GB":
        # American spellings in GB English
        found_us = [w for w in _US_SPELLINGS_SET if w in target_lower]
        if found_us:
            warnings.append(
                "OL_WARN: UNIT_SPELLING — US spellings found in en-GB locale: "
                + ", ".join(sorted(found_us))
            )

    return warnings


def check_locale_conventions(
    target: str,
    target_locale: str | None = None,
) -> list[str]:
    """Gate 4 — locale-specific formatting convention checks.

    Checks performed:

    1. **Currency mixing** — warns if ≥2 of ``{$ € £ ¥}`` appear in *target*.
    2. **Date leakage** — warns if a CJK date (``YYYY年MM月DD日``) appears
       in a non-CJK locale (``en`` / ``fr`` / ``de`` / ``es`` / ``pt`` / ``it``).
    3. **Digit grouping** — warns if EU decimal-comma format
       (``1.000.000,00``) appears in ``en-US``, or US decimal-dot format
       (``1,000,000.00``) in EU locales.
    4. **Unit spelling** — warns if British spellings (e.g. ``colour``)
       appear in ``en-US``, or US spellings (e.g. ``color``) appear in
       ``en-GB``.

    Args:
        target: Translated text to inspect.
        target_locale: Target locale (e.g. ``en-US``, ``fr-FR``).
            Falls back to ``OL_TARGET_LOCALE`` env var when ``None``.
            When both are ``None``, only currency mixing is checked.

    Returns:
        List of ``OL_WARN: <CODE>`` strings (empty if all checks pass).
    """
    resolved_locale = _normalize_locale(target_locale)

    warnings: list[str] = []

    # Currency mixing — always checked (locale-independent)
    warnings.extend(_check_currency_mixing(target))

    if resolved_locale is not None:
        language_code = _get_language_code(resolved_locale)

        # Date leakage
        warnings.extend(_check_date_leakage(target, language_code))

        # Digit grouping
        warnings.extend(_check_digit_grouping(target, language_code, resolved_locale))

        # Unit spelling (only for English locales)
        if language_code == "en":
            warnings.extend(_check_unit_spelling(target, language_code, resolved_locale))

    return warnings


# Leading YAML frontmatter block. Same pattern the MD channel uses to split
# frontmatter from body (src/cli/translate_md.py) — reused rather than forked
# so the two can never drift apart.
_FRONTMATTER_RE = re.compile(r"^(---\s*\n.*?\n---\s*\n)", re.DOTALL)


def _canonical_for_copy_check(text: str) -> str:
    """Fold ``text`` into the form Gate 5 should compare.

    By the time this gate runs on the CLI path the target has been altered
    twice, so a raw ``source.strip() == target.strip()`` never matches:

    1. a YAML frontmatter block is prepended to the target, and it is on by
       default (``--no-frontmatter`` opts out);
    2. punctuation post-processing mutates the same string that is passed in
       as the target, so ``Hello, world.`` arrives as ``Hello， world。``.

    Both sides are therefore reduced to a canonical form first:

    * a leading frontmatter block is dropped. This is applied to **both**
      sides: the MD channel only prepends frontmatter when the source has
      none, so a source that already carries its own would otherwise be
      compared against a stripped target and never match.
    * full-width punctuation is folded to ASCII. Folding runs zh→en only —
      the English→Chinese table covers eight characters and no quotes, so
      normalizing the other way is not an identity and would be unsafe.

    Stays a pure string transform: no I/O, no LLM call, no side effects.
    """
    return normalize_to_english(_FRONTMATTER_RE.sub("", text, count=1)).strip()


def check_source_copy(
    source: str,
    target: str,
    src_lang: str | None = None,
) -> list[str]:
    """Gate 5 — detect when LLM echoes the source text back unchanged.

    Compares source and target in a canonical form (see
    :func:`_canonical_for_copy_check`) so that the frontmatter and
    punctuation rewriting the pipeline applies cannot mask a real echo.
    When the two canonical forms are identical, the LLM effectively skipped
    the translation request (common for short input with inline formatting,
    proper nouns that look like English, chapter numbers, etc.).

    Skips strings that contain no alphabetic characters (pure numbers,
    symbols, whitespace-only) — these should remain unchanged across
    translation and are not meaningful copy-echo signals.

    Also skips markup-only strings (image lines, HTML comments, bare URLs,
    OL shield markers) via :func:`ol_md.shield.is_untranslatable_markup`
    (OL#282): there is no natural language to translate, so an unchanged
    target is correct output, not a skipped translation.

    Also skips the warning when ``src_lang`` is known and the source text
    contains no character of that language's script (OL#142). OPP emits
    English structural headings (``Images``, ``Table of Contents``) inside
    Chinese documents; for a zh→en run the "translation" of ``Images`` is
    ``Images``, so flagging it as an untranslated unit is a false positive
    that the #140 retries can never clear. Unknown / ``auto`` source
    languages leave the check unchanged.

    Args:
        source: Source (pre-translation) text.
        target: Candidate translation.
        src_lang: Declared source language (``--source-lang``; a locale such
            as ``zh-CN`` is accepted). ``None`` and ``auto`` mean unknown.

    Returns:
        List of ``OL_WARN: SOURCE_COPY`` strings (empty if the canonical
        forms differ or the text contains no translatable content).
    """
    if is_untranslatable_markup(source):
        return []
    if _canonical_for_copy_check(source) == _canonical_for_copy_check(target):
        # Skip pure numeric/symbolic content — numbers and symbols should
        # remain unchanged across translation; flagging them is noise.
        if not re.search(r"[a-zA-Z一-鿿]", source):
            return []
        if not _has_source_script(source, src_lang):
            return []
        return [
            "OL_WARN: SOURCE_COPY — target is identical to source, "
            "translation skipped / LLM echoed input back"
        ]
    return []


# ---------------------------------------------------------------------------
# Gate 7 — Protocol/metadata artifacts in target
# ---------------------------------------------------------------------------


def check_protocol_artifacts(target: str) -> list[str]:
    """Gate 7 — detect LLM protocol / metadata markers in translated text.

    LLMs may occasionally reflect prompt-delimiter or conversation-control
    markers (e.g. ``[USERTEXTSTART]``, ``[INST]``, ``[SYSTEM_PROMPT]``) into
    their output.  These are never valid translation content and must be
    flagged for cleanup.

    Checks all patterns in ``_RE_PROTOCOL_ARTIFACTS`` against ``target``.
    Each matched pattern is reported once (deduplicated).

    Returns:
        List of ``OL_WARN: PROTOCOL_ARTIFACT`` strings (empty if none found).
    """
    warnings: list[str] = []
    seen: set[str] = set()
    for pattern in _RE_PROTOCOL_ARTIFACTS:
        match = pattern.search(target)
        if match and match.group() not in seen:
            seen.add(match.group())
            warnings.append(
                f"OL_WARN: PROTOCOL_ARTIFACT — "
                f"protocol/metadata marker {match.group()!r} found in target text"
            )
    return warnings


#: Glued lowercase+CamelCase shape: >=6 lowercase chars then a capitalised
#: suffix of >=5. The threshold is deliberately high because the gate is
#: advisory: legitimate long camelCase brands are allowlisted below, while
#: short ones (iPhone, eBay, macOS, arXiv, GitHub, YouTube) never match.
_CAMEL_GLUE_RE = re.compile(r"^[a-z]{6,}[A-Z][A-Za-z]{4,}$")

#: Legitimate lowercase-start camelCase compounds that match the shape above.
_KNOWN_CAMEL_CASE = frozenset({
    "elasticSearch",
    "serviceMesh",
    "springSecurity",
})

_FENCED_CODE_RE = re.compile(r"```.*?```|~~~.*?~~~", re.DOTALL)
_INLINE_CODE_RE = re.compile(r"`[^`\n]*`")
_URL_RE = re.compile(r"https?://\S+|www\.\S+")


def _prose_only(text: str) -> str:
    text = _FENCED_CODE_RE.sub(" ", text)
    text = _INLINE_CODE_RE.sub(" ", text)
    return _URL_RE.sub(" ", text)


def check_invented_tokens(source: str, target: str) -> list[str]:
    """Gate 8 — flag model-invented glued tokens (issue OL#158).

    A real-model EN output produced ``manufacturingGovorun``, a
    concatenation present in neither the Chinese source nor English. The
    aggregate gates could not see it: the token is Latin, the length ratio
    moved only slightly, and the unit was otherwise translated.

    Fenced code, inline code and URLs are stripped before scanning, so
    identifiers such as ``getUserName`` never trigger the gate.

    Args:
        source: Source (pre-translation) text.
        target: Translated target text.

    Returns:
        ``OL_WARN: INVENTED_TOKEN`` for each distinct suspicious token.
    """
    if not target:
        return []
    source_lower = source.lower()
    warnings: list[str] = []
    seen: set[str] = set()
    for token in re.findall(r"[A-Za-z][A-Za-z'-]*", _prose_only(target)):
        if token in seen or token in _KNOWN_CAMEL_CASE:
            continue
        if not _CAMEL_GLUE_RE.match(token):
            continue
        if token.lower() in source_lower:
            continue
        seen.add(token)
        warnings.append(
            f"OL_WARN: INVENTED_TOKEN — token {token!r} looks like a "
            "model-invented concatenation (absent from the source)"
        )
    return warnings


# ---------------------------------------------------------------------------
# Orchestrator
# ---------------------------------------------------------------------------


def run_quality_gates(
    source: str,
    target: str,
    glossary: dict[str, Any] | None = None,
    *,
    inline_tags_enabled: bool = True,
    terminology_enabled: bool = True,
    length_ratio_enabled: bool = True,
    length_ratio_min: float | None = None,
    length_ratio_max: float | None = None,
    locale_enabled: bool = True,
    target_locale: str | None = None,
    source_copy_enabled: bool = True,
    source_script_check_enabled: bool = True,
    protocol_artifact_check_enabled: bool = True,
    invented_token_check_enabled: bool = True,
    block_on_source_script_fragment: bool = False,
    src_lang: str | None = None,
) -> list[str]:
    """Run all enabled quality gates on a source-target pair.

    Each gate is wrapped in its own ``try/except`` so that a failure
    in one gate does not prevent other gates from running.  Exceptions
    are logged and the next gate continues.

    Args:
        source: Source (pre-translation) text.
        target: Target (translated) text.
        glossary: Glossary dict for terminology consistency checks.
            May be ``None`` to skip terminology checks entirely.
        inline_tags_enabled: Run Gate 1 (inline tag parity).
        terminology_enabled: Run Gate 2 (terminology consistency).
        length_ratio_enabled: Run Gate 3 (length ratio bounds).
        length_ratio_min: Minimum length ratio override.
        length_ratio_max: Maximum length ratio override.
        locale_enabled: Run Gate 4 (locale conventions).
        target_locale: Target locale override.  Falls back to
            ``OL_TARGET_LOCALE`` env var.
        source_copy_enabled: Run Gate 5 (source copy detection).
        source_script_check_enabled: Run Gate 6 (source script
            fragment detection).
        protocol_artifact_check_enabled: Run Gate 7 (protocol
            artifact detection).
        invented_token_check_enabled: Run Gate 8 (model-invented
            glued-token detection, OL#158).
        src_lang: Declared source language, forwarded to Gate 5 so a source
            that contains none of that language's script is not reported as
            an untranslated echo (OL#142). ``None`` / ``auto`` keeps the
            pre-#142 behaviour.

    Returns:
        Combined list of all ``OL_WARN: <CODE>`` strings from all
        enabled gates, in execution order.
    """
    all_warnings: list[str] = []

    # Gate 1
    if inline_tags_enabled:
        try:
            all_warnings.extend(check_inline_tag_counts(source, target))
        except Exception as exc:
            _logger.exception("Gate 1 (inline tags) failed: %s", exc)

    # Gate 2
    if terminology_enabled and glossary is not None:
        try:
            all_warnings.extend(check_terminology_consistency(target, glossary))
        except Exception as exc:
            _logger.exception("Gate 2 (terminology) failed: %s", exc)

        # Gate 2b (P3 milestone 1, 2026-11-06): wire the richer
        # ``ol_terminology.verifier.verify_translation`` audit that had never
        # been called from the quality-gate runner (2026-10-22 review finding).
        # Glossary terms present in the source but ABSENT from the target, and
        # MISMATCHED renderings, now surface as warnings alongside the
        # mixed-form check above.
        try:
            from ol_terminology.verifier import verify_translation

            report = verify_translation(source, target, glossary)
            for entry in report.absent:
                all_warnings.append(
                    f"OL_WARN: TERM_ABSENT — glossary term '{entry.term}' is in "
                    f"the source but its translation '{entry.expected}' is absent "
                    f"from the target"
                )
            for entry in report.mismatches:
                found = f"'{entry.found}'" if entry.found else "nothing recognizable"
                all_warnings.append(
                    f"OL_WARN: TERM_MISMATCH — glossary term '{entry.term}' "
                    f"rendered as {found} instead of '{entry.expected}'"
                )
        except Exception as exc:
            _logger.exception("Gate 2b (terminology audit) failed: %s", exc)

    # Gate 3
    if length_ratio_enabled:
        try:
            all_warnings.extend(
                check_length_ratio(
                    source,
                    target,
                    min_ratio=length_ratio_min,
                    max_ratio=length_ratio_max,
                )
            )
        except Exception as exc:
            _logger.exception("Gate 3 (length ratio) failed: %s", exc)

    # Gate 4
    if locale_enabled:
        try:
            all_warnings.extend(
                check_locale_conventions(target, target_locale=target_locale)
            )
        except Exception as exc:
            _logger.exception("Gate 4 (locale conventions) failed: %s", exc)

    # Gate 5
    if source_copy_enabled:
        try:
            all_warnings.extend(check_source_copy(source, target, src_lang))
        except Exception as exc:
            _logger.exception("Gate 5 (source copy) failed: %s", exc)

    # Gate 6
    if source_script_check_enabled:
        try:
            gate6_warnings = check_source_script_fragments(
                source, target, target_locale=target_locale,
            )
            if gate6_warnings and block_on_source_script_fragment:
                all_warnings.append("BLOCK: SOURCE_SCRIPT_FRAGMENT")
            all_warnings.extend(gate6_warnings)
        except Exception as exc:
            _logger.exception("Gate 6 (source script check) failed: %s", exc)

    # Gate 7
    if protocol_artifact_check_enabled:
        try:
            all_warnings.extend(check_protocol_artifacts(target))
        except Exception as exc:
            _logger.exception("Gate 7 (protocol artifact check) failed: %s", exc)

    # Gate 8
    if invented_token_check_enabled:
        try:
            all_warnings.extend(check_invented_tokens(source, target))
        except Exception as exc:
            _logger.exception("Gate 8 (invented token check) failed: %s", exc)

    return all_warnings
