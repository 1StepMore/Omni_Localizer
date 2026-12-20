"""translate-md CLI command and MD translation helpers."""
from __future__ import annotations

import asyncio
import hashlib
import os
import re
import shutil
import time
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any, cast

import typer

if TYPE_CHECKING:
    from ol_lqa.judge import JudgeService
    from ol_pool.router import ModelPool
    from ol_retry.retry import RetryManager
    from ol_terminology import Glossary

from cli.cache import (
    _cache_root,
    _check_cache,
    _clear_ol_cache,
    _write_cache,
    _glossary_logger,
)
from cli.frontmatter import (
    _extract_opp_metadata,
    _generate_frontmatter,
    _get_ol_version,
    _validate_lang_code,
    strip_frontmatter,
)
from cli._shared import (
    ExitCode,
    _apply_fake_llm_seam,
    _enforce_file_size,
    ensure_output_dir,
    hint_init_suggestion,
    output_json,
    precheck_api_keys,
    validate_input_file,
    warn_fake_llm_mode,
)
from ol_config.resolver import resolve_config_path
from ol_logging.core import get_logger
from ol_md.pipeline import MDRepairPipeline
from ol_md.shield import unshield_markdown
from ol_xliff.pipeline import XLIFFRepairPipeline
from ol_core.dataclass import TranslationUnit
from ol_lqa.quality_gates import check_source_copy, run_quality_gates

logger = get_logger("cli")


# Issue #189: when the LLM returns the source text verbatim (SOURCE_COPY),
# re-ask up to this many total attempts. Retries use a non-zero temperature
# to bypass the content-addressed cache (router only reads/writes it at
# temperature == 0.0), otherwise the retry would re-serve the same echo.
_SOURCE_COPY_MAX_ATTEMPTS = 3
_SOURCE_COPY_RETRY_INSTRUCTION = (
    "上一次输出与源文完全相同。这是一次重译要求："
    "必须输出目标语言的译文，不得复制源文。"
    "(Your previous output was identical to the source. This is a "
    "retranslation request: output the target-language translation; do not "
    "copy the source.)"
)


# ========== A12: Glossary settings — passed as function args, not globals ==========
# Wave 4 (L-C1): removed concurrency-unsafe module-level globals
# (_pending_glossary, _pending_restoration_enabled, _pending_glossary_max_terms).
# Glossary params are now passed directly as function arguments to
# _translate_md_async and _translate_xliff_async. The set/consume helpers
# are removed.


def _apply_glossary_max_terms(
    glossary: 'Glossary | None', max_terms: int,
) -> 'Glossary | None':
    """Bind ``max_terms`` as the default for ``glossary.inject_into_prompt``.

    Replaces the bound method on the specific instance so the pool's call
    ``glossary.inject_into_prompt(text, prompt)`` picks up the CLI override.
    An explicit ``max_terms`` argument to the patched call wins (forward
    compat for future callers). No-op if glossary is None, missing the
    method, or max_terms is the default 5.
    """
    if glossary is None or max_terms == 5:
        return glossary
    if not hasattr(glossary, "inject_into_prompt"):
        return glossary

    original = glossary.inject_into_prompt
    default = max_terms

    def _patched(source_text: str, prompt: str, max_terms: int | None = None) -> str:
        return original(source_text, prompt, max_terms=max_terms or default)

    glossary.inject_into_prompt = _patched
    return glossary


# ========== A12.4: Post-translate restoration helper ==========

def _apply_post_translate_restoration(
    output_file: Path,
    original_text: str,
    pool: 'ModelPool | None',
) -> bool:
    """Run the A12.4 Restorer on the just-written ``output_file``.

    Reads the file, extracts ``{{_OL_*_*}}`` placeholders from
    ``original_text``, and asks the Restorer to fill any missing ones.
    Returns True if the file was rewritten. Lives outside the async
    translate functions so pre-existing tests mocking them still
    observe the restoration step (it runs after ``asyncio.run``).
    """
    from ol_restoration import Restorer, extract_placeholders

    if not output_file.exists():
        return False
    try:
        text = output_file.read_text(encoding="utf-8")
    except OSError:
        return False

    placeholders = extract_placeholders(original_text or "")
    restorer = Restorer(model_pool=pool)
    restored = restorer.restore(text, original_text or "", placeholders)
    if restored != text:
        output_file.write_text(restored, encoding="utf-8")
        return True
    return False


def _build_restoration_pool(config_path: str | None) -> 'ModelPool | None':
    """Build a ModelPool for the restoration step; returns ``None`` on failure."""
    try:
        from ol_pool.router import ModelPool
        return ModelPool.get_instance(str(resolve_config_path(config_path)))
    except Exception:
        logger.exception("ModelPool init failed")
        logger.warning("ModelPool init failed (likely test env without API keys)")
        return None


def _load_glossary_or_none(path: str | None, tgt_lang: str = "") -> 'Glossary | None':
    """Load a glossary file, or return None if ``path`` is None.

    ``--glossary`` is OPTIONAL — when the flag is not passed we return
    ``None`` and the translation pipeline runs without glossary
    injection (existing behavior, no regression).

    On load failure (malformed JSON/YAML, schema error, missing file),
    we exit with a clear error message — never silently fall back, the
    user passed the flag intentionally and wants to know.

    When ``tgt_lang`` is set and the glossary has a ``target_lang``
    metadata field that doesn't match, a WARNING is logged (not an error)
    — the user may know what they're doing with a multi-target glossary.
    """
    if path is None:
        return None
    from ol_terminology import Glossary

    p = Path(path)
    if not p.exists():
        typer.echo(f"Error: glossary file not found: {path}", err=True)
        raise typer.Exit(code=ExitCode.CLI_USAGE_ERROR)
    try:
        g = Glossary.load(p)
    except (ValueError, FileNotFoundError) as e:
        typer.echo(f"Error: failed to load glossary {path}: {e}", err=True)
        raise typer.Exit(code=ExitCode.CLI_USAGE_ERROR)
    if g.target_lang and tgt_lang and g.target_lang != tgt_lang:
        _glossary_logger.warning(
            f"Glossary target_lang '{g.target_lang}' does not match "
            f"translation target '{tgt_lang}' — using anyway"
        )
    return g


def _load_env_for_cli() -> None:
    """Load .env file for CLI commands that call LLM APIs.

    Search order:
      1. $OL_DOTENV env var (explicit override)
      2. ./.env (current working directory)
      3. Walk up parent directories looking for .env
      4. ~/.config/ol/.env (user-level fallback)

    If no .env is found, the function returns silently. The LLM call
    downstream will fail loudly at the auth layer if required keys are
    missing — no silent fallback.
    """
    from pathlib import Path

    search_paths: list[Path] = []
    explicit = os.environ.get("OL_DOTENV")
    if explicit:
        search_paths.append(Path(explicit))
    search_paths.append(Path.cwd() / ".env")
    for parent in Path.cwd().resolve().parents:
        candidate = parent / ".env"
        if candidate not in search_paths:
            search_paths.append(candidate)
    search_paths.append(Path.home() / ".config" / "ol" / ".env")

    for env_path in search_paths:
        if env_path.exists() and env_path.is_file():
            _load_dotenv(env_path)
            return


def _load_dotenv(env_path: Path) -> None:
    """Parse and export .env file without blocking on missing keys."""
    try:
        content = env_path.read_text(encoding="utf-8", errors="replace")
        for line in content.splitlines():
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, _, value = line.partition("=")
            key = key.strip()
            value = value.strip().strip('"').strip("'")
            if key and value:
                os.environ.setdefault(key, value)
    except Exception as exc:
        logger.warning("Failed to load .env file %s: %s", env_path, exc)


def _forward_images_json(
    input_path: Path,
    images_json: str | None,
    output_path: Path,
) -> Path | None:
    """Forward an OPP images manifest beside the translated MD (OL#73).

    Resolution order, matching OPP's extraction naming:
      1. explicit ``--images-json`` path;
      2. auto-detected ``{stem}_images.json``;
      3. auto-detected ``{stem}.images.json``.

    Returns the copied destination, or ``None`` when there is nothing to
    forward (no flag and no auto-detected manifest, or a path that does
    not exist). Best-effort: a missing/unreadable manifest is a no-op,
    never a failure of the translation itself.
    """
    src: Path | None = Path(images_json) if images_json else None
    if src is None:
        stem_candidate = input_path.with_stem(input_path.stem + "_images").with_suffix(".json")
        dot_candidate = input_path.with_suffix(".images.json")
        for candidate in (stem_candidate, dot_candidate):
            if candidate.exists():
                src = candidate
                break
    if src is None or not src.exists():
        return None
    dest = output_path / src.name
    shutil.copy2(str(src), str(dest))
    logger.info("Copied images.json: %s -> %s", src, dest)
    return dest


def _read_untranslated_units(output_file: Path) -> int:
    """Read ``untranslated_units:`` back out of a produced MD file (0 if absent)."""
    try:
        text = output_file.read_text(encoding="utf-8")
    except OSError:
        return 0
    match = re.search(r"^untranslated_units:\s*(\d+)\s*$", text, re.MULTILINE)
    return int(match.group(1)) if match else 0


def _ensure_output_not_empty(output_file: Path, input_path: Path) -> None:
    """Fail closed when the pipeline produced an empty output (Issue #283).

    An empty (or whitespace-only) file is not a translation: caching it would
    make the next run serve it back as a successful cache hit. Raising here
    keeps the cache clean and makes the CLI exit non-zero instead of
    reporting success for an empty artifact.
    """
    try:
        content = Path(output_file).read_text(encoding="utf-8")
    except OSError:
        content = ""
    if content.strip():
        return
    typer.echo(
        f"ERROR: translation of {input_path.name} produced an empty output "
        f"- failing (fail-closed); the cache was not written.",
        err=True,
    )
    logger.error(
        f"translate_md: empty output for {input_path.name} - failing "
        f"(fail-closed), cache not written"
    )
    raise typer.Exit(code=ExitCode.PIPELINE_ERROR)


@dataclass
class _UnitTranslationResult:
    """Pure-data result of translating a single trans-unit.

    Produced by :func:`_translate_units_concurrent`; the caller applies
    the ``translated`` field to the ``TranslationUnit.target_text`` and
    merges the warnings into ``warnings_per_unit``. Decoupling the
    per-unit work from the side-effect (mutating the unit) keeps the
    helper testable.
    """

    unit_id: str
    translated: str
    warning: str | None = None
    repair_warnings: list[str] = field(default_factory=list)
    attempts: int = 0
    latency_ms: float = 0.0
    status: str = "ok"
    error: str | None = None
    # True when the pipeline fell back to the OPP source text for this unit
    # (LLM call raised, retry manager exhausted attempts, or the LLM echoed
    # the source back unchanged). Surfaced per-unit so the document-level
    # count is a pure aggregation — see ``_translate_one_unit``.
    untranslated: bool = False


class _MdText(str):
    """A ``str`` (translated markdown / output path) that carries MD stats.

    ``_translate_md_async`` historically returned the output-file path as a
    plain ``str`` and existing callers/fakes depend on that
    (``isinstance(result, str)``). Subclassing ``str`` lets the function keep
    its return *shape* while attaching the untranslated-unit count via
    attributes, instead of restructuring the return contract into a tuple.
    ``translate_md`` reads the attributes and falls back to ``0`` for the
    plain-string returns produced by test fakes.
    """

    untranslated_units: int = 0
    total_units: int = 0


async def _translate_one_unit(
    unit: TranslationUnit,
    pool: 'ModelPool',
    judge: 'JudgeService | None',
    retry_mgr: 'RetryManager | None',
    src_lang: str,
    tgt_lang: str,
    sem: asyncio.Semaphore,
    repair_pipeline: 'MDRepairPipeline | XLIFFRepairPipeline',
    glossary: 'Glossary | None' = None,
    styleguide: str | None = None,
) -> _UnitTranslationResult:
    """Translate one trans-unit, gated by ``sem``.

    Per-unit error handling: A8's retry wrap (in ``ol_retry/retry.py``)
    converts transport errors from ``translate_fn`` into a
    ``RetryResult(transport_error=True)``, which we surface as
    ``status="transport_error"`` with the OPP source as the fallback
    translation. As a defense in depth, an unexpected exception is also
    caught here and reported as ``status="exception"`` — the gather
    itself never raises.
    """
    start = time.monotonic()
    warning: str | None = None
    translated = unit.source_text
    attempts = 0
    status = "ok"
    error_msg: str | None = None

    # OL#286: a shielded machine token must reach the model as its
    # [OL:TOKEN:NNNN] marker. If an upstream layer ever hands us the restored
    # original instead, the LLM sees a raw timecode and "translates" it to
    # full-width punctuation -- the exact bug this shield exists to prevent.
    # Cheap invariant, loud log (never silently ship the unshielded token).
    _token_keys = [k for k in unit.shield_map if k.startswith("token_")]
    if _token_keys and "[OL:TOKEN:" not in unit.source_text:
        logger.warning(
            f"Unit {unit.unit_id}: shield_map carries {len(_token_keys)} "
            "machine token(s) but source_text has no [OL:TOKEN:NNNN] marker; "
            "the model would receive the raw token"
        )

    try:
        async with sem:
            styleguide_context: str | None = None
            if styleguide:
                from ol_terminology.rag_injector import build_translate_prompt
                styleguide_context = build_translate_prompt(
                    text=unit.source_text,
                    src_lang=src_lang, tgt_lang=tgt_lang,
                    style_guide=styleguide,
                )
            if judge is not None and retry_mgr is not None:
                async def translate_fn():
                    return await pool.translate(
                        unit.source_text, src_lang, tgt_lang,
                        context=styleguide_context, glossary=glossary,
                    )

                async def judge_fn(source, translation, unit_id):
                    return await judge.judge(
                        source, translation, unit_id,
                        source_lang=src_lang, target_lang=tgt_lang,
                    )

                retry_result = await retry_mgr.execute_with_retry(
                    f"xliff_unit_{unit.unit_id}",
                    unit.source_text,
                    translate_fn,
                    judge_fn,
                )
                translated = retry_result.best_translation
                attempts = retry_result.attempts
                if retry_result.warning:
                    warning = retry_result.warning
                    logger.warning(
                        f"LQA unit {unit.unit_id}: {retry_result.warning}"
                    )
                if retry_result.transport_error:
                    status = "transport_error"
            else:
                translated = await pool.translate(
                    unit.source_text, src_lang, tgt_lang,
                    context=styleguide_context, glossary=glossary,
                )
                attempts = 1
    except Exception as translate_err:
        # Defense in depth: even with the A8 retry wrap, judge_fn can
        # raise before the wrap catches it. Fall back to OPP source so
        # the chunk process never dies.
        warning = (
            f"OL_WARN: TRANSLATION_FAILED ({type(translate_err).__name__}: "
            f"{str(translate_err)[:100]})"
        )
        translated = unit.source_text
        status = "exception"
        error_msg = f"{type(translate_err).__name__}: {str(translate_err)[:200]}"
        logger.warning(
            f"Unit {unit.unit_id} translation failed: "
            f"{type(translate_err).__name__}. Using OPP source as fallback."
        )

    if isinstance(translated, str) and not translated.strip() and unit.source_text and unit.source_text.strip():
        warning = warning or "OL_WARN: EMPTY_LLM_OUTPUT (LLM returned whitespace; using OPP source)"
        logger.warning(
            f"Unit {unit.unit_id} LLM returned whitespace-only output "
            f"({translated!r}); falling back to OPP source for this unit."
        )
        translated = unit.source_text

    latency_ms = (time.monotonic() - start) * 1000.0
    # Structured per-unit log so concurrent output stays correlatable
    # (unit_id is the join key for grep).
    logger.info(
        f"xliff_unit_done unit_id={unit.unit_id} "
        f"attempt={attempts} latency_ms={latency_ms:.1f} status={status}"
    )

    if unit.shield_map:
        from ol_buses.xliff_shield import restore_tags

        def _restore_and_repair(text: str) -> tuple[str, list[str]]:
            unshielded = restore_tags(text, unit.shield_map)
            # Issue #217: repair_pipeline is a union and the two shapes
            # differ — MDRepairPipeline.repair() returns a bare str with
            # no warnings, XLIFFRepairPipeline.repair() returns
            # (str, list[str]). Adapt here; do NOT change
            # MDRepairPipeline.repair()'s return shape.
            repair_result = repair_pipeline.repair(
                unshielded, unit.source_text, unit.shield_map,
            )
            if isinstance(repair_result, tuple):
                return repair_result
            return repair_result, []

        repaired, repair_warnings = _restore_and_repair(translated)
    else:
        def _restore_and_repair(text: str) -> tuple[str, list[str]]:
            return text, []

        repaired = translated
        repair_warnings = []

    # Issue #189: retry SOURCE_COPY (LLM echoed the source back unchanged).
    # The transport-level retries in ModelPool.translate only cover
    # Timeout/RateLimit/SourceLanguageResidual, so a 200 response carrying
    # the source text used to be accepted with no retry. Re-ask with a
    # non-zero temperature (cache-bypassing) and a harder instruction.
    copy_warnings = check_source_copy(unit.source_text, repaired, src_lang)
    copy_attempts = 1
    while copy_warnings and copy_attempts < _SOURCE_COPY_MAX_ATTEMPTS:
        logger.warning(
            f"Unit {unit.unit_id} returned the source text unchanged "
            f"(SOURCE_COPY, attempt {copy_attempts}/{_SOURCE_COPY_MAX_ATTEMPTS}); "
            f"retranslating with a cache-bypassing temperature"
        )
        await asyncio.sleep(1.5 * 2 ** (copy_attempts - 1))
        copy_attempts += 1
        try:
            async with sem:
                retried = await pool.translate(
                    unit.source_text, src_lang, tgt_lang,
                    context=styleguide_context,
                    glossary=glossary,
                    temperature=0.2 + 0.1 * (copy_attempts - 2),
                    extra_instruction=_SOURCE_COPY_RETRY_INSTRUCTION,
                )
        except Exception as retry_err:
            error_msg = f"{type(retry_err).__name__}: {str(retry_err)[:200]}"
            logger.warning(
                f"Unit {unit.unit_id} source-copy retry raised "
                f"{type(retry_err).__name__}; keeping source fallback"
            )
            break
        attempts += 1
        if isinstance(retried, str) and retried.strip():
            translated = retried
            repaired, repair_warnings = _restore_and_repair(retried)
            copy_warnings = check_source_copy(unit.source_text, repaired, src_lang)
        else:
            logger.warning(
                f"Unit {unit.unit_id} source-copy retry returned empty output; "
                f"keeping source fallback"
            )
            break

    untranslated = bool(copy_warnings)
    if untranslated:
        copy_note = copy_warnings[0].replace(
            "SOURCE_COPY",
            f"SOURCE_COPY after {copy_attempts} attempt(s)",
            1,
        )
        if warning is None:
            warning = copy_note
        elif "SOURCE_COPY" not in warning:
            warning = f"{warning}; {copy_note}"

    # OPP JSON-derived MD: ``json_field:<path> = <value>`` lines are split in
    # the extractor so only the value is translated. Re-attach the preserved
    # structural prefix here; a line-count mismatch means the model mangled
    # the structured block, which must stay fail-closed (not silently green).
    prefixes = (getattr(unit, "metadata", None) or {}).get("json_field_prefixes")
    if prefixes:
        translated_lines = repaired.rstrip("\n").split("\n")
        if len(translated_lines) != len(prefixes):
            untranslated = True
            mismatch = (
                "OL_WARN: STRUCTURED_LINE_MISMATCH — model returned "
                f"{len(translated_lines)} line(s) for {len(prefixes)} "
                "json_field line(s); keeping the source text"
            )
            warning = f"{warning}; {mismatch}" if warning else mismatch
            translated_lines = unit.source_text.split("\n")
        repaired = "\n".join(
            prefix + value
            for prefix, value in zip(prefixes, translated_lines, strict=True)
        )

    # OL#274: SRT cue structure is structural, not prose. If the model dropped
    # a cue marker or rewrote a timecode (e.g. full-width ``：``/``，``), that is
    # silent data corruption, not a translation. Route it through the existing
    # fail-closed (untranslated) channel and fall back to the source text, so
    # ``--allow-untranslated`` keeps valid SRT instead of the mangled output.
    from ol_md.extractor import cue_integrity_warning

    cue_warning = cue_integrity_warning(unit.shield_map, repaired)
    if cue_warning:
        untranslated = True
        warning = f"{warning}; {cue_warning}" if warning else cue_warning
        logger.warning(f"Unit {unit.unit_id}: {cue_warning}; keeping source text")
        repaired = unit.source_text

    return _UnitTranslationResult(
        unit_id=unit.unit_id,
        translated=repaired,
        warning=warning,
        repair_warnings=repair_warnings,
        attempts=attempts,
        latency_ms=latency_ms,
        status=status,
        error=error_msg,
        untranslated=untranslated,
    )


async def _translate_units_concurrent(
    units: list,
    pool: 'ModelPool',
    judge: 'JudgeService | None',
    retry_mgr: 'RetryManager | None',
    src_lang: str,
    tgt_lang: str,
    sem: asyncio.Semaphore,
    repair_pipeline: 'MDRepairPipeline | XLIFFRepairPipeline | None' = None,
    glossary: 'Glossary | None' = None,
    styleguide: str | None = None,
) -> list[_UnitTranslationResult]:
    """Translate all trans-units concurrently, capped by ``sem``.

    Replaces the serial ``for unit in units: await translate_one(unit)``
    loop with ``asyncio.gather(*tasks, return_exceptions=True)`` to fire
    multiple LLM calls at once. The caller supplies the bounded
    ``asyncio.Semaphore`` so the concurrency cap lives in
    :class:`ol_concurrency.scheduler.ConcurrencyLimiter` (single owner
    of all concurrency knobs).

    Returns one :class:`_UnitTranslationResult` per input unit, in
    **input order** (gather preserves order, not ``as_completed``). The
    gather itself only raises on a programming error; per-unit transport
    errors and exceptions are caught inside ``_translate_one_unit`` and
    reflected in the result's ``status``/``warning`` fields.
    """
    from ol_xliff.pipeline import XLIFFRepairPipeline

    if repair_pipeline is None:
        repair_pipeline = XLIFFRepairPipeline()

    _cu_count = [0]
    _cu_lock = asyncio.Lock()
    cu_n = len(units)
    PROGRESS_LOG_INTERVAL = 50

    async def _tracked_translate(u: TranslationUnit) -> _UnitTranslationResult:
        result = await _translate_one_unit(
            u, pool, judge, retry_mgr,
            src_lang, tgt_lang, sem, repair_pipeline, glossary,
            styleguide=styleguide,
        )
        async with _cu_lock:
            _cu_count[0] += 1
            done = _cu_count[0]
            if done % PROGRESS_LOG_INTERVAL == 0 or done == cu_n:
                pct = done / cu_n * 100
                logger.info(
                    f"XLIFF concurrent: {done}/{cu_n} ({pct:.0f}%)"
                )
                for h in logger.handlers:
                    h.flush()
        return result

    tasks = [
        asyncio.create_task(_tracked_translate(u))
        for u in units
    ]
    gather_results = await asyncio.gather(*tasks, return_exceptions=True)

    final: list[_UnitTranslationResult] = []
    for unit, result in zip(units, gather_results):
        if isinstance(result, BaseException):
            # Should be unreachable because _translate_one_unit catches
            # everything, but record defensively so a future refactor
            # cannot silently drop a unit.
            warning = (
                f"OL_WARN: TRANSLATION_FAILED ({type(result).__name__}: "
                f"{str(result)[:100]})"
            )
            final.append(_UnitTranslationResult(
                unit_id=unit.unit_id,
                translated=unit.source_text,
                warning=warning,
                status="exception",
                error=f"{type(result).__name__}: {str(result)[:200]}",
                untranslated=True,
            ))
            logger.error(
                f"Unit {unit.unit_id} unexpected exception in gather: {result}",
                exc_info=result,
            )
            continue
        final.append(result)
    return final


async def _translate_md_async(
    input_path: Path,
    output_path: Path,
    config_path: str | None,
    src_lang: str,
    tgt_lang: str,
    add_frontmatter: bool = True,
    glossary: 'Glossary | None' = None,
    restoration_enabled: bool = True,
    glossary_max_terms: int = 5,
    styleguide: str | None = None,
    polish: bool = False,
    scorer_type: str = "none",
) -> str:
    # Wave 4 (L-C1): glossary is now passed as a direct function argument,
    # not via concurrency-unsafe module-level globals.
    # The glossary param may be None (no glossary configured).
    warn_fake_llm_mode()

    # Hoisted above the FAKE_LLM branch on purpose: the pool and load_config
    # below must never disagree about which YAML is in play.
    resolved_config = resolve_config_path(config_path)

    if os.environ.get("OMNI_TEST_FAKE_LLM") == "1":
        # B1: Import from ol_pool.fake (not ol_pool.router) to avoid
        # triggering litellm's heavy import chain.
        from ol_pool.fake import _FakeModelPool  # noqa: PLC0415
        pool = cast(object, _FakeModelPool())
        _apply_fake_llm_seam()
    else:
        from ol_pool.router import ModelPool
        pool = ModelPool.get_instance(str(resolved_config))

    from ol_config.loader import load_config
    cfg, _ = load_config(resolved_config)
    src_lang = src_lang or cfg.source_lang
    tgt_lang = tgt_lang or cfg.target_lang

    max_concurrent = getattr(cfg, "max_md_concurrent", 5) or 5
    if not isinstance(max_concurrent, int) or max_concurrent < 1:
        max_concurrent = 5

    original_text = strip_frontmatter(input_path.read_text(encoding="utf-8"))

    judge = None
    retry_mgr = None
    if cfg.enable_lqa:
        scorer_instance = None
        if scorer_type and scorer_type != "none":
            if scorer_type == "bleu":
                from ol_lqa.scorer import ScorerService
                scorer_instance = ScorerService()
            elif scorer_type == "comet":
                from ol_lqa.comet import COMETService, is_comet_available
                if is_comet_available():
                    scorer_instance = COMETService()
                else:
                    logger.warning(
                        "COMET scorer requested but the optional "
                        "'unbabel-comet' package is not installed; "
                        "continuing without a scorer."
                    )
        from ol_lqa.judge import JudgeService
        from ol_retry.retry import RetryManager
        judge = JudgeService(
            pass_threshold=cfg.lqa_threshold,
            model_pool=pool,
            scorer=scorer_instance,
        )
        retry_mgr = RetryManager(
            max_retries=cfg.lqa_max_retries,
            pass_threshold=cfg.lqa_threshold,
        )

    # Both concurrency settings share the unit-based path: fenced code and
    # other non-translatable blocks are never sent to the LLM, and
    # ``untranslated_units`` counts only real translatable units. The serial
    # setting (max_md_concurrent=1, used by the nightly validation workflow)
    # used to translate the whole document as one ``md_main`` unit, so a
    # JSON-derived MD (mostly a fenced JSON block) echoed back as "source
    # copy" and failed closed even though there was nothing to translate
    # (OL#199). Serializing the per-unit calls keeps the rate-limit shape.
    from ol_concurrency.scheduler import ConcurrencyLimiter
    limiter = ConcurrencyLimiter(max_translation=max_concurrent)
    repaired = await _translate_md_units_concurrent(
        original_text, pool, judge, retry_mgr,
        src_lang, tgt_lang, limiter.md_semaphore, cfg,
        glossary=glossary,
        styleguide=styleguide,
        # Polish once, below, on the rebuilt document — running it inside
        # the per-unit helper too (as the old max>1 branch did) polished twice.
        polish=False,
    )
    untranslated_count = getattr(repaired, "untranslated_units", 0)
    total_units = getattr(repaired, "total_units", 0)
    # Issue #217: surface the actual failing unit ids (e.g. ``md_3``), not
    # the aggregate ``md_main``. Captured before polish() replaces
    # ``repaired`` with a plain str and drops the attributes.
    untranslated_unit_ids = list(
        getattr(repaired, "untranslated_unit_ids", []) or []
    )

    if polish:
        from ol_xliff.polish import polish_md_text
        repaired = await polish_md_text(repaired, src_lang, tgt_lang, pool)

    if add_frontmatter and not repaired.strip().startswith("---"):
        safe_src_lang = _validate_lang_code(src_lang)
        safe_tgt_lang = _validate_lang_code(tgt_lang)
        opp_meta = _extract_opp_metadata(input_path)
        rid = opp_meta["request_id"]
        email_headers = opp_meta["email_headers"]
        extra_fm = {"email_headers": email_headers} if email_headers else {}
        if untranslated_count > 0:
            extra_fm["untranslated_units"] = untranslated_count
        extra_fm = extra_fm or None

        frontmatter = _generate_frontmatter(
            source_lang=safe_src_lang,
            target_lang=safe_tgt_lang,
            original_filename=input_path.name,
            ol_version=_get_ol_version(),
            request_id=rid,
            extra_frontmatter=extra_fm,
        )
        output_content = frontmatter + repaired
    else:
        output_content = repaired

    from ol_post.punctuation import normalize
    import re as _re
    _fm_match = _re.match(r'^(---\s*\n.*?\n---\s*\n)', output_content, _re.DOTALL)
    if _fm_match:
        _fm = _fm_match.group(1)
        _body = output_content[len(_fm):]
        if tgt_lang.startswith("en"):
            _body = normalize(_body, "zh", "en")
        elif tgt_lang.startswith("zh"):
            _body = normalize(_body, "en", "zh")
        elif tgt_lang.startswith("ja"):
            _body = normalize(_body, "en", "ja")
        # Other languages: no normalization (fr/de/ru/ko etc use ASCII punctuation)
        output_content = _fm + _body
    elif tgt_lang.startswith("en"):
        output_content = normalize(output_content, "zh", "en")
    elif tgt_lang.startswith("zh"):
        output_content = normalize(output_content, "en", "zh")
    elif tgt_lang.startswith("ja"):
        output_content = normalize(output_content, "en", "ja")
    # Other languages: no normalization (fr/de/ru/ko etc use ASCII punctuation)

    if untranslated_count > 0:
        output_content += (
            f"\n\n<!-- OL_WARN: UNTRANSLATED_UNITS — {untranslated_count} of "
            f"{total_units} unit(s) were returned untranslated (LLM call failed, "
            f"was rate-limited, or echoed the source); those units carry the "
            f"source text verbatim -->\n"
        )

    output_file = output_path / input_path.name
    output_file.write_text(output_content, encoding="utf-8")

    # Issue #56: Post-translation quality gates (advisory, never raises).
    if hasattr(cfg, "quality_gates") and (
        cfg.quality_gates.inline_tags
        or cfg.quality_gates.terminology
        or cfg.quality_gates.length_ratio.enabled
        or cfg.quality_gates.locale.enabled
    ):
        _glossary_dict: dict[str, Any] | None = None
        if glossary is not None:
            try:
                if hasattr(glossary, "terms"):
                    _glossary_dict = {}
                    for _src, _tgts in glossary.terms.items():  # type: ignore[union-attr]
                        _glossary_dict[_src] = {
                            "translation": _tgts[0] if _tgts else "",
                            "variants": {_t: _t for _t in _tgts[1:]},
                            "confidence": 1.0,
                        }
                else:
                    _glossary_dict = {}
                    logger.warning(
                        "Cannot convert Glossary for quality gates — "
                        "missing 'terms' attribute"
                    )
            except Exception:
                _glossary_dict = {}
                logger.warning("Glossary conversion failed for quality gates")

        _qg_warnings = run_quality_gates(
            source=original_text,
            target=output_content,
            glossary=_glossary_dict,
            inline_tags_enabled=cfg.quality_gates.inline_tags,
            terminology_enabled=(
                cfg.quality_gates.terminology and _glossary_dict is not None
            ),
            length_ratio_enabled=cfg.quality_gates.length_ratio.enabled,
            length_ratio_min=cfg.quality_gates.length_ratio.min,
            length_ratio_max=cfg.quality_gates.length_ratio.max,
            locale_enabled=cfg.quality_gates.locale.enabled,
            target_locale=cfg.quality_gates.locale.target_locale,
            source_script_check_enabled=cfg.quality_gates.source_script_check,
            protocol_artifact_check_enabled=cfg.quality_gates.protocol_artifact_check,
            invented_token_check_enabled=cfg.quality_gates.invented_token_check,
            src_lang=src_lang,
        )
        if _qg_warnings:
            _warn_block = "\n\n<!-- Quality gate warnings -->\n"
            for _w in _qg_warnings:
                _warn_block += f"<!-- {_w} -->\n"
            output_file.write_text(
                output_content + _warn_block,
                encoding="utf-8",
            )

    result_path = _MdText(str(output_file))
    result_path.untranslated_units = untranslated_count
    result_path.untranslated_unit_ids = (
        untranslated_unit_ids or (["md_main"] if untranslated_count else [])
    )
    result_path.total_units = total_units
    return result_path


async def _translate_md_units_concurrent(
    md_text: str, pool, judge, retry_mgr,
    src_lang, tgt_lang, sem: asyncio.Semaphore,
    cfg, glossary=None,
    styleguide: str | None = None,
    polish: bool = False,
) -> str:
    """Translate MD by extracting trans-units and translating them concurrently.

    Extracts translatable units from the full markdown text, translates
    them in parallel via :func:`_translate_units_concurrent`, then
    unshields and reassembles the markdown document.
    """
    from ol_md.extractor import extract_and_shield_md_units
    from ol_md.shield import is_untranslatable_markup

    units = extract_and_shield_md_units(md_text)

    # OL#282: a unit whose content is pure markup (an image-only line, an
    # HTML comment, ...) has nothing to translate. It must stay in
    # ``units`` because rebuild() pairs units with inline tokens
    # positionally, but it must not reach the LLM: the model can only echo
    # the markers back, and #189 then counts that echo as an untranslated
    # unit and fail-closes (deletes) the whole document.
    translatable_units = [
        unit for unit in units if not is_untranslatable_markup(unit.source_text)
    ]

    if translatable_units:
        translated_results = await _translate_units_concurrent(
            translatable_units, pool, judge, retry_mgr,
            src_lang, tgt_lang, sem, MDRepairPipeline(),
            glossary=glossary,
            styleguide=styleguide,
        )
    else:
        translated_results = []
    results_by_id = {result.unit_id: result for result in translated_results}
    results = [
        results_by_id[unit.unit_id]
        if unit.unit_id in results_by_id
        else _UnitTranslationResult(
            unit_id=unit.unit_id, translated=unit.source_text,
        )
        for unit in units
    ]

    from ol_md.shield import ShieldIntegrityError

    for i, result in enumerate(results):
        if result.status not in ("ok", "transport_error"):
            logger.warning(
                f"Unit {units[i].unit_id} status={result.status}: {result.error}"
            )
        try:
            unshielded = unshield_markdown(
                result.translated, units[i].shield_map, strict=True,
            )
        except ShieldIntegrityError as exc:
            # OL#286/#288: a dropped/duplicated shield marker is corruption,
            # not a translation. Fail closed to the restored source for this
            # unit, and mark it untranslated so the #189 fail-closed gate
            # cannot mistake the degraded output for a successful run.
            _kind = "machine-token" if "token" in str(exc) else "shield"
            logger.warning(
                f"Unit {units[i].unit_id} {_kind} integrity failed "
                f"({exc}); keeping source text"
            )
            unshielded = unshield_markdown(
                units[i].source_text, units[i].shield_map,
            )
            result.untranslated = True
            _integrity = (
                "OL_WARN: MACHINE_TOKEN_INTEGRITY"
                if _kind == "machine-token"
                else "OL_WARN: SHIELD_INTEGRITY"
            )
            result.warning = (
                f"{result.warning}; {_integrity}"
                if result.warning else _integrity
            )
        units[i].target_text = unshielded

    if polish and units:
        from ol_xliff.polish import polish_md_text
        translated_parts = [u.target_text for u in units if u.target_text]
        full_translated = "\n\n".join(translated_parts)
        polished = await polish_md_text(full_translated, src_lang, tgt_lang, pool)
        polished_parts = polished.split("\n\n")
        target_idx = 0
        for i, unit in enumerate(units):
            if unit.target_text:
                if target_idx < len(polished_parts):
                    unit.target_text = polished_parts[target_idx]
                    target_idx += 1

    from ol_buses.md_bus import parse_md_to_tokens
    from ol_md.token_stream import TokenPositionTracker
    tokens = parse_md_to_tokens(md_text)
    tracker = TokenPositionTracker(tokens)
    rebuilt = _MdText(tracker.rebuild(tokens, units))
    rebuilt.untranslated_units = sum(1 for r in results if r.untranslated)
    rebuilt.untranslated_unit_ids = [r.unit_id for r in results if r.untranslated]
    # Count only units that actually needed translation; markup-only units
    # are passthrough and would otherwise inflate the denominator (OL#282).
    rebuilt.total_units = len(translatable_units)
    return rebuilt


async def _translate_md_by_paragraph(
    input_path: Path,
    output_path: Path,
    config: str | None,
    src: str,
    tgt: str,
    add_frontmatter: bool,
    glossary: 'Glossary | None' = None,
    quiet: bool = False,
    styleguide: str | None = None,
    polish: bool = False,
) -> str:
    # Issue #35: Bypass the MCP tool (translate_md_text) to avoid
    # import-lock deadlock when concurrent=5 — the MCP handler imports
    # `from ol_cli import ...` on every call, which deadlocks with the
    # already-importing `cli.translate_md`. Directly use the low-level
    # shield → pool.translate → unshield → repair pipeline instead.
    from ol_md.shield import shield_markdown, unshield_markdown
    from ol_md.pipeline import MDRepairPipeline
    from ol_pool.router import ModelPool

    import sys

    raw = input_path.read_text(encoding="utf-8")
    body = strip_frontmatter(raw).strip()
    body = re.sub(r"^#+\s.*$", "", body, flags=re.MULTILINE)
    paragraphs = [p.strip() for p in body.split("\n\n") if p.strip()]

    _CHUNK_CONCURRENCY = 5
    sem = asyncio.Semaphore(_CHUNK_CONCURRENCY)
    resolved_config = resolve_config_path(config)
    pool = ModelPool.get_instance(str(resolved_config))
    total = len(paragraphs)

    _para_count = [0]
    _para_lock = asyncio.Lock()
    _show_progress = not quiet and sys.stderr.isatty()
    PROGRESS_INTERVAL = 5

    if _show_progress and total > 0:
        typer.echo(
            f"Translating {total} paragraphs (concurrency={_CHUNK_CONCURRENCY})...",
            err=True,
        )

    async def _translate_one_para(idx: int, p: str) -> tuple[int, str]:
        async with sem:
            try:
                shielded, shield_map = shield_markdown(p)
                styleguide_context = None
                if styleguide:
                    from ol_terminology.rag_injector import build_translate_prompt
                    styleguide_context = build_translate_prompt(
                        text=shielded, src_lang=src, tgt_lang=tgt,
                        style_guide=styleguide,
                    )
                translated = await pool.translate(
                    shielded, src, tgt, context=styleguide_context,
                )
                if shield_map:
                    unshielded = unshield_markdown(translated, shield_map)
                    repaired = MDRepairPipeline().repair(unshielded, p, shield_map)
                else:
                    repaired = translated

                if _show_progress:
                    async with _para_lock:
                        _para_count[0] += 1
                        done = _para_count[0]
                        if done % PROGRESS_INTERVAL == 0 or done == total:
                            pct = done / total * 100
                            typer.echo(
                                f"  paragraphs: {done}/{total} ({pct:.0f}%)",
                                err=True,
                            )

                return idx, repaired
            except Exception as e:
                logger.warning(f"Para {idx} translation failed: {str(e)[:80]}")
                if _show_progress:
                    async with _para_lock:
                        _para_count[0] += 1
                return idx, p

    tasks = [_translate_one_para(i, p) for i, p in enumerate(paragraphs)]
    results = await asyncio.gather(*tasks)
    translated = [t for _, t in sorted(results, key=lambda x: x[0])]

    full = "\n\n".join(translated)

    if polish:
        from ol_xliff.polish import polish_md_text
        full = await polish_md_text(full, src, tgt, pool)

    if add_frontmatter:
        rid = hashlib.md5(f"{input_path}{datetime.now(UTC)}".encode()).hexdigest()[:12]
        header = (
            f"---\nsource_lang: {src}\ntarget_lang: {tgt}\n"
            f"original_file: {input_path.name}\nprocessor: \"OL\"\n"
            f"version: \"0.2.6\"\n"
            f"translated_at: {datetime.now(UTC).isoformat()}\n"
            f"request_id: {rid}\n---\n"
        )
        full = header + full

    output_file = output_path / input_path.name
    output_file.write_text(full, encoding="utf-8")

    # Issue #56: Post-translation quality gates (advisory, never raises).
    from ol_config.loader import load_config as _load_cfg

    _cfg_by_para, _ = _load_cfg(resolved_config)
    if hasattr(_cfg_by_para, "quality_gates") and (
        _cfg_by_para.quality_gates.inline_tags
        or _cfg_by_para.quality_gates.terminology
        or _cfg_by_para.quality_gates.length_ratio.enabled
        or _cfg_by_para.quality_gates.locale.enabled
    ):
        _glossary_dict_p: dict[str, Any] | None = None
        if glossary is not None:
            try:
                if hasattr(glossary, "terms"):
                    _glossary_dict_p = {}
                    for _src, _tgts in glossary.terms.items():
                        _glossary_dict_p[_src] = {
                            "translation": _tgts[0] if _tgts else "",
                            "variants": {_t: _t for _t in _tgts[1:]},
                            "confidence": 1.0,
                        }
                else:
                    _glossary_dict_p = {}
                    logger.warning(
                        "Cannot convert Glossary for quality gates — "
                        "missing 'terms' attribute"
                    )
            except Exception:
                _glossary_dict_p = {}
                logger.warning("Glossary conversion failed for quality gates")

        _qg_warnings_p = run_quality_gates(
            source=raw,
            target=full,
            glossary=_glossary_dict_p,
            inline_tags_enabled=_cfg_by_para.quality_gates.inline_tags,
            terminology_enabled=(
                _cfg_by_para.quality_gates.terminology
                and _glossary_dict_p is not None
            ),
            length_ratio_enabled=_cfg_by_para.quality_gates.length_ratio.enabled,
            length_ratio_min=_cfg_by_para.quality_gates.length_ratio.min,
            length_ratio_max=_cfg_by_para.quality_gates.length_ratio.max,
            locale_enabled=_cfg_by_para.quality_gates.locale.enabled,
            target_locale=_cfg_by_para.quality_gates.locale.target_locale,
            source_script_check_enabled=_cfg_by_para.quality_gates.source_script_check,
            protocol_artifact_check_enabled=_cfg_by_para.quality_gates.protocol_artifact_check,
            invented_token_check_enabled=_cfg_by_para.quality_gates.invented_token_check,
            src_lang=src,
        )
        if _qg_warnings_p:
            _warn_block_p = "\n\n<!-- Quality gate warnings -->\n"
            for _w in _qg_warnings_p:
                _warn_block_p += f"<!-- {_w} -->\n"
            output_file.write_text(
                full + _warn_block_p,
                encoding="utf-8",
            )

    return str(output_file)


# ---------------------------------------------------------------------------
# translate-md command (plain function, registered by ol_cli.py)
# ---------------------------------------------------------------------------

def translate_md(
    input: str = typer.Argument(..., help="Input markdown file path"),
    output_dir: str = typer.Option("--output-dir", "-o", help="Output directory"),
    config: str | None = typer.Option(None, "--config", "-c", help="Config file path"),
    source_lang: str | None = typer.Option(
        None, "--source-lang", "-s", help="Source language (overrides config)"
    ),
    target_lang: str | None = typer.Option(
        None, "--target-lang", "-t", help="Target language (overrides config)"
    ),
    json_output: bool = typer.Option(
        False, "--json", help="Output JSON instead of human-readable text"
    ),
    add_frontmatter: bool = typer.Option(
        True, "--frontmatter/--no-frontmatter", help="Add YAML frontmatter to output file"
    ),
    no_cache: bool = typer.Option(
        False, "--no-cache", help="Skip the .omni_cache/ cache check (force a fresh translation)"
    ),
    clear_cache: bool = typer.Option(
        False, "--clear-cache", help="Remove all cached OL outputs and exit"
    ),
    glossary: str | None = typer.Option(
        None, "--glossary",
        help="Path to a glossary JSON/YAML file. When provided, the top-5 "
             "matching source terms are injected into the translation prompt "
             "to bias the LLM toward your terminology.",
    ),
    no_glossary: bool = typer.Option(
        False, "--no-glossary",
        help="Skip glossary injection even if --glossary is set or "
             "the config declares one.",
    ),
    no_restoration: bool = typer.Option(
        False, "--no-restoration",
        help="Skip the post-translate placeholder restoration step (A12.4). "
             "The CLI will not ask the LLM to recover any {{_OL_*_*}} "
             "placeholders the translator stripped.",
    ),
    chunk_by_paragraph: bool = typer.Option(
        False, "--chunk-by-paragraph",
        help="Split the input by blank-line paragraph boundaries and translate "
             "each paragraph as a separate LLM call, then stitch the results "
             "back together. Improves quality for literary text with hard line "
             "breaks (e.g., Project Gutenberg); the whole-document path can "
             "leave English remnants in the output for such inputs. Slower "
             "(one LLM call per paragraph).",
    ),
    glossary_max_terms: int = typer.Option(
        5, "--glossary-max-terms",
        min=1,
        help="How many top glossary terms to inject per trans-unit "
             "(default 5). Applies to --glossary / config glossary "
             "injection; ignored when --no-glossary is set.",
    ),
    styleguide: str | None = typer.Option(
        None, "--styleguide",
        help="Path to a StyleGuide JSON file (output of ol profile-doc). "
             "Style rules are injected into each trans-unit's system prompt.",
    ),
    no_styleguide: bool = typer.Option(
        False, "--no-styleguide",
        help="Skip StyleGuide injection even if --styleguide is set. "
             "Provides symmetry with --no-glossary.",
    ),
    polish: bool = typer.Option(
        False, "--polish",
        help="After translation, run a lightweight consistency pass: "
             "unify terminology, fix missing conjunctions, normalize formats. "
             "Uses the cheapest available model.",
    ),
    scorer: str = typer.Option(
        "none", "--scorer",
        help="Scorer to use: 'bleu' (sacrebleu BLEU), 'comet' (XCOMET-XL, "
             "requires unbabel-comet), 'none' (default)",
    ),
    no_scorer: bool = typer.Option(
        False, "--no-scorer",
        help="Disable scorer (overrides --scorer)",
    ),
    report_coverage: bool = typer.Option(
        False, "--report-coverage",
        help="After translation, print a glossary coverage report "
             "(total terms, matched, match-type breakdown). "
             "Requires --glossary; ignored when no glossary is set.",
    ),
    coverage_threshold: float | None = typer.Option(
        None, "--coverage-threshold",
        min=0.0, max=100.0,
        help="When --report-coverage is set, emit a ⚠ WARNING if matched "
             "percentage falls below this threshold (0-100). "
             "Does not fail the translation; informational only. "
             "Ignored when --report-coverage is not set.",
    ),
    log_format: str | None = typer.Option(
        None, "--log-format",
        help="Log output format: 'console' (default) or 'json'. "
             "Also via OMNI_LOG_FORMAT env var. JSON includes request_id, "
             "timestamp, level, module fields.",
    ),
    images_json: str | None = typer.Option(
        None, "--images-json",
        help="Path to images.json file (e.g., from OPP extraction). "
             "Copied to output directory alongside translated .md.",
    ),
    fail_on_untranslated: bool = typer.Option(
        True, "--fail-on-untranslated/--allow-untranslated",
        help="Fail-closed (default): exit non-zero AND delete the partial "
             "output when any trans-unit came back untranslated after retries. "
             "Pass --allow-untranslated to opt back into the legacy behavior "
             "(keep the degraded output, warn, exit 0 unless every unit failed).",
    ),
) -> int:
    try:
        if log_format:
            os.environ["OMNI_LOG_FORMAT"] = log_format
        input_path = validate_input_file(input)
    except typer.BadParameter as e:
        typer.echo(f"Error: {e.message}", err=True)
        raise typer.Exit(code=ExitCode.CLI_USAGE_ERROR)


    if not output_dir:
        typer.echo("Error: --output-dir is required", err=True)
        raise typer.Exit(code=ExitCode.CLI_USAGE_ERROR)

    try:
        output_path = ensure_output_dir(output_dir)
    except Exception as e:  # expected — CLI error, echoes then exits
        typer.echo(f"Error: Cannot create output directory: {e}", err=True)
        raise typer.Exit(code=ExitCode.CLI_USAGE_ERROR)

    # Load .env to get ZHIPU_API_KEY etc. before the key preflight reads
    # the environment (mirrors translate_xliff.py's call before LLM work).
    _load_env_for_cli()
    precheck_api_keys(config)

    logger.info(f"Command: translate_md {input}")
    try:
        if clear_cache:
            n = _clear_ol_cache()
            logger.info(f"Cleared {n} cached file(s) from {_cache_root()}")
            typer.echo(f"Cleared {n} cached file(s) from {_cache_root()}")
            raise typer.Exit(code=ExitCode.SUCCESS)

        # Issue #38: don't hardcode the fallback BEFORE loading config.
        # Mirror translate_xliff.py:488-502 (the correct pattern).
        # Otherwise, the `or "en"` short-circuits and the config's
        # source_lang/target_lang are dead code.
        src = source_lang
        tgt = target_lang
        cfg_glossary: dict[str, Any] | None = None

        if config:
            from ol_config.loader import load_config

            cfg, cfg_glossary = load_config(config)
            src = src or cfg.source_lang
            tgt = tgt or cfg.target_lang
            _enforce_file_size(input_path, cfg.max_input_size_mb)
            # T-03: human banner -> stderr under --json (stdout = one JSON object).
            typer.echo(
                f"Using config: {cfg.project_id} ({src} -> {tgt})",
                err=json_output,
            )
        else:
            # No config — fall back to historical hardcoded defaults
            # so existing CLI users without --config see no behavior change.
            src = src or "en"
            tgt = tgt or "zh"

        # A12.1: --glossary CLI flag (PR12). When set, it takes precedence
        # over any glossary path declared in the config file.
        loaded_glossary = _load_glossary_or_none(glossary, tgt_lang=tgt)
        # A12.5: --no-glossary overrides both --glossary and the config glossary.
        if no_glossary:
            loaded_glossary = None
        _apply_glossary_max_terms(loaded_glossary, glossary_max_terms)
        # Wave 4 (L-C1): glossary and restoration_enabled are now passed
        # directly as function arguments (not module-level globals).

        styleguide_content: str | None = None
        if styleguide:
            from ol_style.schema import StyleGuide
            try:
                sg = StyleGuide.from_json_file(styleguide)
                styleguide_content = sg.to_prompt_section()
                if styleguide_content:
                    logger.info(
                        f"StyleGuide loaded: tone={sg.tone!r} register={sg.register!r}"
                    )
                else:
                    logger.info(
                        f"StyleGuide loaded but all fields empty: {styleguide}"
                    )
            except FileNotFoundError as e:
                typer.echo(f"Error: StyleGuide file not found: {e}", err=True)
                raise typer.Exit(code=ExitCode.CLI_USAGE_ERROR)

        if no_styleguide:
            styleguide_content = None
            logger.info("StyleGuide disabled via --no-styleguide")

        # OL#72: resolve scorer — --no-scorer overrides --scorer.
        scorer_type = "none" if no_scorer else scorer

        # A6: cache check before any expensive LLM work.
        _cache_hit = _check_cache(
            input_path, output_path, config, no_cache=no_cache,
            add_frontmatter=add_frontmatter,
            no_restoration=no_restoration,
            no_glossary=no_glossary,
            glossary=glossary,
            glossary_max_terms=glossary_max_terms,
            src_lang=src,
            tgt_lang=tgt,
            styleguide=styleguide,
            no_styleguide=no_styleguide,
            polish=polish,
        )
        # Issue #132: a cache entry written by a run where the LLM failed
        # carries source fallback. Its frontmatter records untranslated
        # units, so treat such a poisoned hit as a miss and re-translate
        # instead of serving the untranslated bytes as a successful result.
        if _cache_hit:
            _cached_output = output_path / input_path.name
            _cached_untranslated = _read_untranslated_units(_cached_output)
            if _cached_untranslated > 0:
                logger.debug(
                    f"Cache entry for {input_path.name} records "
                    f"{_cached_untranslated} untranslated unit(s); "
                    f"treating as a miss and re-translating (Issue #132)"
                )
                _cache_hit = False
        if _cache_hit:
            cached_output = output_path / input_path.name
            _ensure_output_not_empty(cached_output, input_path)
            _forward_images_json(input_path, images_json, output_path)
            _cached_untranslated = _read_untranslated_units(cached_output)
            if json_output:
                output_json(
                    True, str(input_path), str(cached_output), src, tgt,
                    untranslated_units=_cached_untranslated,
                )
            else:
                typer.echo(
                    f"Translated (cached): {input_path.name} -> {cached_output} ({src} -> {tgt})"
                )
            logger.info(f"Completed: translate_md {input} (cache hit)")
            if fail_on_untranslated and _cached_untranslated > 0:
                raise typer.Exit(code=ExitCode.PIPELINE_ERROR)
            raise typer.Exit(code=ExitCode.SUCCESS)

        if chunk_by_paragraph:
            output_file = asyncio.run(
                _translate_md_by_paragraph(
                    input_path, output_path, config, src, tgt, add_frontmatter,
                    glossary=loaded_glossary,
                    quiet=json_output,
                    styleguide=styleguide_content,
                    polish=polish,
                ),
            )
        else:
            output_file = asyncio.run(
                _translate_md_async(
                    input_path, output_path, config, src, tgt, add_frontmatter,
                    glossary=loaded_glossary,
                    restoration_enabled=not no_restoration,
                    styleguide=styleguide_content,
                    polish=polish,
                    scorer_type=scorer_type,
                ),
            )

        # A12.4: post-translate restoration runs after the async pipeline
        # so pre-existing test fakes for ``_translate_md_async`` still
        # observe this step.
        _untranslated_units = getattr(output_file, "untranslated_units", 0)
        _total_units = getattr(output_file, "total_units", 0)
        _untranslated_unit_ids = list(
            getattr(output_file, "untranslated_unit_ids", []) or []
        )
        if not no_restoration:
            try:
                _original_text = input_path.read_text(encoding="utf-8")
            except OSError:
                _original_text = ""
            _restoration_pool = _build_restoration_pool(config)
            _apply_post_translate_restoration(
                Path(output_file), _original_text, _restoration_pool,
            )

        # A6: cache the produced output so the next run is a cache hit.
        # Issue #283: an empty output is not a translation -- fail closed
        # (non-zero exit, no cache write) instead of reporting success.
        _ensure_output_not_empty(Path(output_file), input_path)

        # Issue #132: never cache a run that produced untranslated units —
        # the output carries source fallback, and caching it would make the
        # degradation sticky (a later run would serve it as a cache hit).
        # This must precede every exit path so a failed run never poisons
        # the cache; the exit-code semantics below are unchanged.
        if _untranslated_units > 0:
            logger.debug(
                f"Skipping cache write for {input_path.name}: "
                f"{_untranslated_units} untranslated unit(s) (Issue #132)"
            )
        else:
            _write_cache(
                input_path, output_path, config, no_cache=no_cache,
                add_frontmatter=add_frontmatter,
                no_restoration=no_restoration,
                no_glossary=no_glossary,
                glossary=glossary,
                glossary_max_terms=glossary_max_terms,
                src_lang=src,
                tgt_lang=tgt,
                styleguide=styleguide,
                no_styleguide=no_styleguide,
                polish=polish,
            )

        # OL#73: forward the images manifest next to the translated MD.
        _forward_images_json(input_path, images_json, output_path)

        # OL#44 §1: glossary coverage report. Non-blocking; informational.
        if report_coverage and not no_glossary and loaded_glossary is not None:
            try:
                from ol_terminology.coverage import format_coverage_report
                _original_text = input_path.read_text(encoding="utf-8")
                _translated_text = (
                    Path(output_file).read_text(encoding="utf-8")
                )
                _report = format_coverage_report(
                    source_text=_original_text,
                    target_text=_translated_text,
                    glossary=loaded_glossary,
                    coverage_threshold=coverage_threshold,
                )
                if not json_output:
                    typer.echo(_report)
                logger.info(
                    f"glossary_coverage_report printed "
                    f"(threshold={coverage_threshold})"
                )
            except Exception as coverage_err:
                logger.warning(
                    f"Glossary coverage report failed: {coverage_err}"
                )
                if not json_output:
                    typer.echo(
                        f"⚠ WARNING: Glossary coverage report failed: "
                        f"{coverage_err}",
                        err=True,
                    )
        elif report_coverage and (no_glossary or loaded_glossary is None):
            if not json_output:
                typer.echo(
                    "Glossary Coverage Report: no glossary provided "
                    "(use --glossary <path> to enable coverage reporting)."
                )

        # Issue #189: fail-closed is the default. Any unit still untranslated
        # after the source-copy retries makes the whole run fail AND removes
        # the half-translated output, so a caller cannot mistake it for a
        # completed translation. --allow-untranslated opts back into the
        # legacy degraded-output behavior (non-zero only when every unit failed).
        if fail_on_untranslated and _untranslated_units > 0:
            try:
                Path(output_file).unlink()
            except OSError:
                pass
            _ids = ", ".join(str(u) for u in _untranslated_unit_ids) or "<unknown>"
            typer.echo(
                f"ERROR: {_untranslated_units} of {_total_units} unit(s) were "
                f"returned untranslated after retries - failing (fail-closed) and "
                f"removing the partial output. Untranslated unit IDs: {_ids}. "
                f"Pass --allow-untranslated to keep the degraded output.",
                err=True,
            )
            logger.error(
                f"translate_md: {_untranslated_units} of {_total_units} unit(s) "
                f"untranslated after retries - failing (fail-closed). "
                f"unit_ids=[{_ids}]"
            )
            raise typer.Exit(code=ExitCode.PIPELINE_ERROR)

        if json_output:
            actual_output = output_path / input_path.name
            output_json(
                True, str(input_path), str(actual_output), src, tgt,
                untranslated_units=_untranslated_units,
            )
        else:
            typer.echo(
                f"Translated: {input_path.name} -> {output_file} ({src} -> {tgt}) "
                f"[untranslated: {_untranslated_units}/{_total_units}]"
            )
            if _untranslated_units > 0:
                typer.echo(
                    f"WARNING: {_untranslated_units} of {_total_units} unit(s) "
                    f"were returned untranslated; those units carry the source "
                    f"text verbatim (--allow-untranslated).",
                    err=True,
                )
        logger.info(f"Completed: translate_md {input}")
        if _total_units > 0 and _untranslated_units >= _total_units:
            typer.echo(
                f"ERROR: all {_total_units} unit(s) were returned untranslated "
                f"- nothing was translated (LLM calls failed or were "
                f"rate-limited).",
                err=True,
            )
            logger.error(
                f"translate_md: all {_total_units} unit(s) untranslated "
                f"- nothing was translated"
            )
            raise typer.Exit(code=ExitCode.PIPELINE_ERROR)
        raise typer.Exit(code=ExitCode.SUCCESS)

    except typer.Exit:
        raise
    except Exception as e:
        if isinstance(e, (ValueError, FileNotFoundError)):
            hint_init_suggestion()
        if json_output:
            output_json(False, str(input_path), error=str(e))
        else:
            typer.echo(f"Pipeline error: {e}", err=True)
        logger.error(f"Failed: translate_md {input} - {e}")
        raise typer.Exit(code=ExitCode.PIPELINE_ERROR)
