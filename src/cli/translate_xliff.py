"""translate-xliff CLI command and XLIFF translation helpers."""
from __future__ import annotations

import asyncio
import ast
import os
import re
from pathlib import Path
from typing import TYPE_CHECKING, Any, cast

import typer

if TYPE_CHECKING:
    from ol_core.dataclass import TranslationUnit
    from ol_lqa.judge import JudgeService
    from ol_pool.router import ModelPool
    from ol_retry.retry import RetryManager
    from ol_terminology import Glossary

from cli.cache import (
    _cache_root,
    _check_cache,
    _clear_ol_cache,
    _write_cache,
)
from cli.frontmatter import (
    _build_xliff_header_note,
    _extract_request_id,
    _inject_xliff_header,
)
from cli.translate_md import (
    _SOURCE_COPY_MAX_ATTEMPTS,
    _SOURCE_COPY_RETRY_INSTRUCTION,
    _UnitTranslationResult,
    _apply_glossary_max_terms,
    _apply_post_translate_restoration,
    _build_restoration_pool,
    _load_env_for_cli,
    _load_glossary_or_none,
    _translate_units_concurrent,
)
from cli._shared import (
    ExitCode,
    OLQualityGateBlockedError,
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
from ol_lqa.quality_gates import check_source_copy, run_quality_gates
from ol_xliff.pipeline import XLIFFRepairPipeline

logger = get_logger("cli")

# OL#306: base delay before a SOURCE_COPY retry, mirroring the MD channel's
# 1.5s / 3s backoff. Kept as a module constant so tests can zero it out.
_SOURCE_COPY_RETRY_BASE_DELAY = 1.5


class _XliffText(str):
    """Output path carrying per-unit translation counts (mirrors ``_MdText``).

    The CLI needs the untranslated/total counts to fail closed when every
    unit fell back to the OPP source (e.g. all providers exhausted their
    429 retry chain). Keeping the return shape a ``str`` preserves the
    existing test fakes, which may return a plain path.
    """

    untranslated_units: int = 0
    total_units: int = 0


async def _translate_xliff_pipelined(
    units: list,
    pool: 'ModelPool',
    judge: 'JudgeService | None',
    retry_mgr: 'RetryManager | None',
    src_lang: str,
    tgt_lang: str,
    sem: asyncio.Semaphore,
    repair_pipeline: 'XLIFFRepairPipeline | None' = None,
    glossary: 'Glossary | None' = None,
    styleguide: str | None = None,
) -> list[_UnitTranslationResult]:
    """A4: pipelined translate + LQA judge.

    Splits each unit's work into two phases:

    1. **Translate phase** — calls ``pool.translate()`` while holding ``sem``.
       This is the LLM call that actually needs to be concurrency-bounded.

    2. **Judge phase** — calls ``judge.judge()`` for the translated unit,
       WITHOUT holding ``sem``. The judge LLM call can overlap with the
       next unit's translate, so the sem is freed up earlier.

    The two phases are gathered with ``asyncio.gather``: the translate
    phase for all units fires first, then the judge phase for all units
    fires (in parallel with each other, and the test demonstrates overlap
    with the last batch of translates). See slim-pipeline-hardening.md §A4
    for the speedup rationale.

    **Retry decisions are batched at the end**, not interleaved. If a
    unit's first-pass score is below the retry threshold, the re-translate
    happens AFTER the first-pass judge batch completes. This is a
    deliberate ordering change from the A2 helper (where retries happen
    inline within ``RetryManager.execute_with_retry``).

    Falls back to ``_translate_units_concurrent`` if either ``judge`` or
    ``retry_mgr`` is None (i.e. LQA disabled); in that case there is no
    judge phase to pipeline and the A2 helper is functionally equivalent.

    Returns one :class:`_UnitTranslationResult` per input unit, in input
    order. Per-unit transport errors and exceptions are caught inside
    the helpers and reflected in the result's ``status``/``warning``
    fields; this coroutine itself does not raise.
    """
    from ol_xliff.pipeline import XLIFFRepairPipeline

    if repair_pipeline is None:
        repair_pipeline = XLIFFRepairPipeline()

    # Without LQA there is nothing to pipeline; delegate to A2 helper.
    if judge is None or retry_mgr is None:
        return await _translate_units_concurrent(
            units, pool, judge, retry_mgr,
            src_lang, tgt_lang,
            sem=sem, repair_pipeline=repair_pipeline, glossary=glossary,
            styleguide=styleguide,
        )

    threshold = retry_mgr._pass_threshold
    n = len(units)

    # Per-unit shared state — filled by the per-unit pipeline task.
    first_pass_translations: list[str | None] = [None] * n
    first_pass_results: list[Any] = [None] * n
    first_pass_translate_excs: list[BaseException | None] = [None] * n
    first_pass_judge_excs: list[BaseException | None] = [None] * n
    # OL#306: translate calls actually made per unit (first call + SOURCE_COPY
    # retries).
    first_pass_calls: list[int] = [1] * n

    # Progress tracking (shared across concurrent unit_pipeline tasks).
    _fp_count = [0]
    _fp_lock = asyncio.Lock()
    PROGRESS_LOG_INTERVAL = 50

    async def _log_progress(done: int, total: int, phase: str) -> None:
        if done % PROGRESS_LOG_INTERVAL == 0 or done == total:
            pct = done / total * 100
            logger.info(
                f"XLIFF {phase}: {done}/{total} ({pct:.0f}%)"
            )
            for h in logger.handlers:
                h.flush()

    async def _translate_with_source_copy_retry(
        text: str, context: str | None,
    ) -> tuple[str, int]:
        """Translate ``text``, retrying when the LLM echoes the source.

        Mirrors the MD channel's #189 handling: re-ask with a non-zero
        temperature (the router only reads/writes its cache at temperature
        0.0, so this bypasses it) and a harder retranslation instruction.

        Returns ``(translation, calls)`` where ``calls`` is the number of
        translate calls actually made for this unit.
        """
        async with sem:
            translation = await pool.translate(
                text, src_lang, tgt_lang,
                context=context, glossary=glossary,
            )
        calls = 1
        copy_warnings = check_source_copy(text, translation, src_lang)
        while copy_warnings and calls < _SOURCE_COPY_MAX_ATTEMPTS:
            logger.warning(
                f"XLIFF unit returned the source text unchanged "
                f"(SOURCE_COPY, attempt {calls}/{_SOURCE_COPY_MAX_ATTEMPTS}); "
                f"retranslating with a cache-bypassing temperature"
            )
            await asyncio.sleep(
                _SOURCE_COPY_RETRY_BASE_DELAY * 2 ** (calls - 1)
            )
            calls += 1
            try:
                async with sem:
                    retried = await pool.translate(
                        text, src_lang, tgt_lang,
                        context=context, glossary=glossary,
                        temperature=0.2 + 0.1 * (calls - 2),
                        extra_instruction=_SOURCE_COPY_RETRY_INSTRUCTION,
                    )
            except Exception as retry_err:  # expected — keep last output
                logger.warning(
                    f"XLIFF source-copy retry raised "
                    f"{type(retry_err).__name__}; keeping the last output"
                )
                break
            if isinstance(retried, str) and retried.strip():
                translation = retried
                copy_warnings = check_source_copy(text, translation, src_lang)
            else:
                logger.warning(
                    "XLIFF source-copy retry returned empty output; "
                    "keeping the last output"
                )
                break
        return translation, calls

    async def unit_pipeline(idx: int, unit: TranslationUnit) -> None:
        """Translate then judge, both for one unit. Translate holds ``sem``;
        judge runs WITHOUT the sem so it can overlap with the next unit's
        translate (this is the A4 pipelining speedup)."""
        styleguide_context: str | None = None
        if styleguide:
            from ol_terminology.rag_injector import build_translate_prompt
            styleguide_context = build_translate_prompt(
                text=unit.source_text,
                src_lang=src_lang, tgt_lang=tgt_lang,
                style_guide=styleguide,
            )
        try:
            (
                first_pass_translations[idx],
                first_pass_calls[idx],
            ) = await _translate_with_source_copy_retry(
                unit.source_text, styleguide_context,
            )
            logger.info(
                f"XLIFF translate: unit={unit.unit_id} "
                f"src={unit.source_text[:50]!r} "
                f"tgt={first_pass_translations[idx][:50]!r}"
            )
        except Exception as exc:  # expected — store exception, continue pipeline
            first_pass_translate_excs[idx] = exc
            async with _fp_lock:
                _fp_count[0] += 1
                await _log_progress(_fp_count[0], n, "first-pass")
            return
        try:
            first_pass_results[idx] = await judge.judge(
                unit.source_text, first_pass_translations[idx], unit.unit_id,
                source_lang=src_lang, target_lang=tgt_lang,
            )
            _score = first_pass_results[idx].judge_overall_score
            logger.info(
                f"XLIFF judge: unit={unit.unit_id} "
                f"score={_score:.1f} threshold={threshold:.1f}"
            )
        except Exception as exc:  # expected — store exception, continue pipeline
            first_pass_judge_excs[idx] = exc
        async with _fp_lock:
            _fp_count[0] += 1
            await _log_progress(_fp_count[0], n, "first-pass")

    # === Phase 1+2 (interleaved): translate phase holds sem, judge phase
    # runs after translate returns, freeing the sem. The next unit's
    # translate can start as soon as the previous translate returns, so
    # judges overlap with the next unit's translate. ===
    await asyncio.gather(*[unit_pipeline(i, u) for i, u in enumerate(units)])

    # === Phase 3: identify retry units from first-pass scores ===
    needs_retry: list[int] = []
    for i, unit in enumerate(units):
        if first_pass_translate_excs[i] is not None:
            continue
        if first_pass_judge_excs[i] is not None:
            continue
        result = first_pass_results[i]
        score = getattr(result, "judge_overall_score", 0.0)
        if score < threshold:
            needs_retry.append(i)
            logger.info(
                f"XLIFF retry: unit={unit.unit_id} "
                f"score={score:.1f} < threshold={threshold:.1f}"
            )

    # === Phase 4: re-translate + re-judge retry units AT THE END ===
    # Retries are scheduled AFTER all first-pass translates are done.
    # This is the A4 ordering guarantee: "re-translate happens at the
    # end (not while other units are still translating)."
    retry_translations: list[str | None] = [None] * n
    retry_results: list[Any] = [None] * n
    retry_calls: list[int] = [0] * n

    if needs_retry:
        _rt_count = [0]
        _rt_lock = asyncio.Lock()
        retry_n = len(needs_retry)
        logger.info(f"Retry phase: re-translating {retry_n} low-scoring units")

        async def _retry_unit_pipeline(idx: int) -> None:
            retry_styleguide_ctx: str | None = None
            if styleguide:
                from ol_terminology.rag_injector import build_translate_prompt
                retry_styleguide_ctx = build_translate_prompt(
                    text=units[idx].source_text,
                    src_lang=src_lang, tgt_lang=tgt_lang,
                    style_guide=styleguide,
                )
            try:
                (
                    retry_translations[idx],
                    retry_calls[idx],
                ) = await _translate_with_source_copy_retry(
                    units[idx].source_text, retry_styleguide_ctx,
                )
            except Exception as exc:  # expected — retry translate failed, skip
                return
            try:
                retry_results[idx] = await judge.judge(
                    units[idx].source_text, retry_translations[idx],
                    units[idx].unit_id,
                    source_lang=src_lang, target_lang=tgt_lang,
                )
            except Exception as exc:  # expected — retry judge failed, set None
                retry_results[idx] = None
            async with _rt_lock:
                _rt_count[0] += 1
                await _log_progress(_rt_count[0], retry_n, "retry")

        await asyncio.gather(*[_retry_unit_pipeline(i) for i in needs_retry])

    # === Phase 5: build final results with repair and warnings ===
    final: list[_UnitTranslationResult] = []
    for i, unit in enumerate(units):
        untranslated = False
        # Number of translate calls behind the output we keep. 0 disables the
        # SOURCE_COPY check (nothing was translated for this unit).
        copy_calls = 0
        if first_pass_translate_excs[i] is not None:
            exc = first_pass_translate_excs[i]
            warning = (
                f"OL_WARN: TRANSLATION_FAILED "
                f"({type(exc).__name__}: {str(exc)[:200]})"
            )
            # Must bind `final_translation`: the repair stage reads that name
            # for every unit. A different name here made it unbound on the
            # first-unit-failure path and stale on later ones — see the
            # regression in tests/test_xliff_failed_unit_translation_binding.py.
            final_translation = unit.source_text
            status = "transport_error"
            attempts = 1
            error_msg = f"{type(exc).__name__}: {str(exc)[:200]}"
            # Issue #315: the fallback is the source text, so this unit was
            # NOT translated. Without this flag the CLI aggregate reported
            # untranslated_units=0 and a fully-failed run looked green
            # (all-untranslated must still fail closed).
            untranslated = True
        elif first_pass_judge_excs[i] is not None:
            exc = first_pass_judge_excs[i]
            warning = (
                f"OL_WARN: LQA_SKIPPED "
                f"({type(exc).__name__}: {str(exc)[:200]})"
            )
            # Same binding requirement as the branch above.
            final_translation = first_pass_translations[i] or unit.source_text
            status = "ok"
            attempts = first_pass_calls[i]
            copy_calls = first_pass_calls[i]
            error_msg = None
        else:
            first_translation = first_pass_translations[i]
            final_translation = first_translation
            attempts = first_pass_calls[i]
            copy_calls = first_pass_calls[i]
            warning = None
            if i in needs_retry and retry_results[i] is not None:
                first_score = first_pass_results[i].judge_overall_score
                retry_score = retry_results[i].judge_overall_score
                if retry_score > first_score:
                    final_translation = retry_translations[i]
                    copy_calls = retry_calls[i]
                if retry_score < threshold:
                    warning = "OL_WARN: Low_Score"
            if i in needs_retry and retry_translations[i] is not None:
                # A retry translate was actually issued — bump attempts to
                # reflect the call count, regardless of whether the retry
                # produced a better score or its judge failed.
                attempts += retry_calls[i]
            status = "ok"
            error_msg = None

        if unit.shield_map:
            from ol_buses.xliff_shield import restore_tags

            unshielded = restore_tags(final_translation, unit.shield_map)
            repaired, repair_warnings = repair_pipeline.repair(
                unshielded, unit.source_text, unit.shield_map,
            )
        else:
            repaired = final_translation
            repair_warnings = []

        # OL#306: SOURCE_COPY check+retry already ran around each pool call;
        # if the kept output still echoes the source, fail closed like MD.
        if copy_calls:
            copy_warnings = check_source_copy(
                unit.source_text, repaired, src_lang,
            )
            if copy_warnings:
                untranslated = True
                copy_note = copy_warnings[0].replace(
                    "SOURCE_COPY",
                    f"SOURCE_COPY after {copy_calls} attempt(s)",
                    1,
                )
                if warning is None:
                    warning = copy_note
                elif "SOURCE_COPY" not in warning:
                    warning = f"{warning}; {copy_note}"

        final.append(_UnitTranslationResult(
            unit_id=unit.unit_id,
            translated=repaired,
            warning=warning,
            repair_warnings=repair_warnings,
            attempts=attempts,
            latency_ms=0.0,
            status=status,
            error=error_msg,
            untranslated=untranslated,
        ))

    return final


async def _translate_xliff_async(
    input_path: Path,
    output_path: Path,
    config_path: str | None,
    src_lang: str,
    tgt_lang: str,
    glossary: 'Glossary | None' = None,
    styleguide: str | None = None,
    polish: bool = False,
) -> str:
    # Wave 4 (L-C1): glossary is now passed as a direct function argument,
    # not via concurrency-unsafe module-level globals.
    warn_fake_llm_mode()

    resolved_config = resolve_config_path(config_path)

    if os.environ.get("OMNI_TEST_FAKE_LLM") == "1":
        # B1: Import from ol_pool.fake (not ol_pool.router) to avoid
        # triggering litellm's heavy import chain.
        from ol_pool.fake import _FakeModelPool  # noqa: PLC0415
        pool = cast(object, _FakeModelPool())
    else:
        from ol_pool.router import ModelPool
        pool = ModelPool.get_instance(str(resolved_config))

    from ol_config.loader import load_config
    from ol_xliff.parser import XliffParser
    from ol_buses.xliff_bus import check_cross_unit_uniqueness, write_target_back, _ensure_target_tags
    from ol_core.dataclass import TranslationContext, ChannelType

    cfg, _ = load_config(resolved_config)
    src_lang = src_lang or cfg.source_lang
    tgt_lang = tgt_lang or cfg.target_lang

    judge = None
    retry_mgr = None
    if cfg.enable_lqa:
        from ol_lqa.judge import JudgeService
        from ol_retry.retry import RetryManager
        judge = JudgeService(pass_threshold=cfg.lqa_threshold, model_pool=pool)
        retry_mgr = RetryManager(
            max_retries=cfg.lqa_max_retries,
            pass_threshold=cfg.lqa_threshold,
        )
        logger.info(
            f"LQA enabled for XLIFF: threshold={cfg.lqa_threshold}, "
            f"max_retries={cfg.lqa_max_retries}"
        )

    parser = XliffParser()
    units = parser.parse(str(input_path))

    if len(units) == 0:
        raise RuntimeError("No translation units found in XLIFF file")

    repair_pipeline = XLIFFRepairPipeline()

    # Pydantic v2 silently drops unknown YAML fields, so getattr() with a
    # default is the safe read for an opt-in knob that has no schema entry.
    max_xliff_concurrent = getattr(cfg, "max_xliff_concurrent", 20) or 20
    if not isinstance(max_xliff_concurrent, int) or max_xliff_concurrent < 1:
        max_xliff_concurrent = 20
    logger.info(
        f"Translating XLIFF {input_path.name}: {len(units)} units, "
        f"max_xliff_concurrent={max_xliff_concurrent}, "
        f"lqa={'on' if judge is not None else 'off'}"
    )

    warnings_per_unit: dict[str, list[str]] = {}

    from ol_concurrency.scheduler import ConcurrencyLimiter
    limiter = ConcurrencyLimiter(max_xliff_concurrent=max_xliff_concurrent)
    # A4: prefer the pipelined helper when LQA is enabled. It overlaps the
    # judge phase with the next unit's translate, freeing the sem earlier
    # and saving ~judge_time per unit on the slim. With LQA disabled, the
    # pipelined helper delegates to _translate_units_concurrent (no-op).
    if judge is not None and retry_mgr is not None:
        results = await _translate_xliff_pipelined(
            units, pool, judge, retry_mgr,
            src_lang, tgt_lang,
            sem=limiter.xliff_semaphore,
            repair_pipeline=repair_pipeline,
            glossary=glossary,
            styleguide=styleguide,
        )
    else:
        results = await _translate_units_concurrent(
            units, pool, judge, retry_mgr,
            src_lang, tgt_lang,
            sem=limiter.xliff_semaphore,
            repair_pipeline=repair_pipeline,
            glossary=glossary,
            styleguide=styleguide,
        )

    total_units = len(units)
    untranslated_count = sum(1 for r in results if r.untranslated)
    if untranslated_count:
        logger.warning(
            f"XLIFF translation: {untranslated_count}/{total_units} unit(s) "
            f"fell back to the source text (LLM failure or rate limit)"
        )

    for unit, r in zip(units, results):
        unit.target_text = r.translated
        if r.warning:
            warnings_per_unit.setdefault(r.unit_id, []).append(r.warning)
        if r.repair_warnings:
            # Repair warnings replace the per-unit list (pre-existing
            # contract relied on by warnings extraction downstream).
            warnings_per_unit[unit.unit_id] = r.repair_warnings

    # Issue #56: Post-translation quality gates per unit (advisory, never raises).
    if hasattr(cfg, "quality_gates") and (
        cfg.quality_gates.inline_tags
        or cfg.quality_gates.terminology
        or cfg.quality_gates.length_ratio.enabled
        or cfg.quality_gates.locale.enabled
    ):
        _glossary_dict_x: dict[str, Any] | None = None
        if glossary is not None:
            try:
                if hasattr(glossary, "terms"):
                    _glossary_dict_x = {}
                    for _src, _tgts in glossary.terms.items():
                        _glossary_dict_x[_src] = {
                            "translation": _tgts[0] if _tgts else "",
                            "variants": {_t: _t for _t in _tgts[1:]},
                            "confidence": 1.0,
                        }
                else:
                    _glossary_dict_x = {}
                    logger.warning(
                        "Cannot convert Glossary for XLIFF quality gates — "
                        "missing 'terms' attribute"
                    )
            except Exception:
                _glossary_dict_x = {}
                logger.warning("Glossary conversion failed for XLIFF quality gates")

        for _xu in units:
            if _xu.target_text:
                _xuw = run_quality_gates(
                    source=_xu.source_text,
                    target=_xu.target_text,
                    glossary=_glossary_dict_x,
                    inline_tags_enabled=cfg.quality_gates.inline_tags,
                    terminology_enabled=(
                        cfg.quality_gates.terminology
                        and _glossary_dict_x is not None
                    ),
                    length_ratio_enabled=cfg.quality_gates.length_ratio.enabled,
                    length_ratio_min=cfg.quality_gates.length_ratio.min,
                    length_ratio_max=cfg.quality_gates.length_ratio.max,
                    locale_enabled=cfg.quality_gates.locale.enabled,
                    target_locale=cfg.quality_gates.locale.target_locale,
                    source_script_check_enabled=cfg.quality_gates.source_script_check,
                    protocol_artifact_check_enabled=cfg.quality_gates.protocol_artifact_check,
                    invented_token_check_enabled=cfg.quality_gates.invented_token_check,
                    block_on_source_script_fragment=getattr(
                        cfg.quality_gates, "block_on_source_script_fragment", False
                    ),
                    src_lang=src_lang,
                )
                if _xuw:
                    # Check for blocking gates before recording warnings
                    for _w in _xuw:
                        if _w.startswith("BLOCK:"):
                            logger.critical(
                                "Quality gate blocked unit %s: %s — target contains "
                                "source-language script fragments in non-CJK locale. "
                                "Target text: %s",
                                _xu.unit_id, _w, _xu.target_text[:200],
                            )
                            raise OLQualityGateBlockedError(
                                f"Quality gate blocked unit {_xu.unit_id}: {_w}"
                            )
                    warnings_per_unit.setdefault(_xu.unit_id, []).extend(_xuw)

    logger.info(f"Translation complete: {len(units)} units")

    if polish:
        from ol_xliff.polish import polish_translated_units
        polish_warnings = await polish_translated_units(
            units, src_lang, tgt_lang, pool,
        )
        for uid, pw in polish_warnings.items():
            warnings_per_unit.setdefault(uid, []).extend(pw)

    original_text = input_path.read_text(encoding="utf-8")
    original_text = _ensure_target_tags(original_text)

    ctx = TranslationContext(
        file_path=str(input_path),
        channel_type=ChannelType.XLIFF,
        original_full_text=original_text,
        units=units,
        glossary={},
        config={},
        warnings_per_unit=warnings_per_unit,
    )
    cross_warnings = check_cross_unit_uniqueness(units, logger)
    for cw in cross_warnings:
        logger.warning(cw)
        # Inject cross-unit uniqueness warnings into output XLIFF notes
        # Warning format: "OL_WARN: CROSS_UNIT_DUPLICATE target='...' units=['10', '11']"
        _m = re.search(r"units=\[(.*?)\]", cw)
        if _m:
            try:
                _ids = ast.literal_eval("[" + _m.group(1) + "]")
                for _uid in _ids:
                    warnings_per_unit.setdefault(str(_uid), []).append(cw)
            except Exception:  # expected
                pass
    output_file = str(output_path / input_path.name)
    write_target_back(
        ctx, output_file,
        warnings_per_unit=warnings_per_unit,
        target_lang=tgt_lang,
    )

    output_path_obj = Path(output_file)
    translated_text = output_path_obj.read_text(encoding="utf-8")
    # 2026-06-18 round 16 Phase B2: propagate request_id from OPP.
    rid = _extract_request_id(input_path)
    header_note = _build_xliff_header_note(src_lang, tgt_lang, request_id=rid)
    translated_text = _inject_xliff_header(translated_text, header_note)
    output_path_obj.write_text(translated_text, encoding="utf-8")

    result = _XliffText(output_file)
    result.untranslated_units = untranslated_count
    result.total_units = total_units
    return result


# ---------------------------------------------------------------------------
# translate-xliff command (plain function, registered by ol_cli.py)
# ---------------------------------------------------------------------------

def translate_xliff(
    input: str = typer.Argument(..., help="Input XLIFF file path"),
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
    no_cache: bool = typer.Option(
        False, "--no-cache", help="Skip the .omni_cache/ cache check (force a fresh translation)"
    ),
    clear_cache: bool = typer.Option(
        False, "--clear-cache", help="Remove all cached OL outputs and exit"
    ),
    glossary: str | None = typer.Option(
        None, "--glossary",
        help="Path to a glossary JSON/YAML file. Top-5 matching source terms "
             "are injected into each trans-unit's translation prompt.",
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
    glossary_max_terms: int = typer.Option(
        5, "--glossary-max-terms",
        min=1,
        help="How many top glossary terms to inject per trans-unit "
             "(default 5). Applies to --glossary / config glossary "
             "injection; ignored when --no-glossary is set.",
    ),
    log_format: str | None = typer.Option(
        None, "--log-format",
        help="Log output format: 'console' (default) or 'json'. "
             "Also via OMNI_LOG_FORMAT env var. JSON includes request_id, "
             "timestamp, level, module fields.",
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

    precheck_api_keys(config)

    logger.info(f"Command: translate_xliff {input}")
    try:
        if clear_cache:
            n = _clear_ol_cache()
            logger.info(f"Cleared {n} cached file(s) from {_cache_root()}")
            typer.echo(f"Cleared {n} cached file(s) from {_cache_root()}")
            raise typer.Exit(code=ExitCode.SUCCESS)

        src_lang = source_lang
        tgt_lang = target_lang
        config_path = config

        if config:
            from ol_config.loader import load_config

            cfg, _ = load_config(config)
            src_lang = src_lang or cfg.source_lang
            tgt_lang = tgt_lang or cfg.target_lang
            _enforce_file_size(input_path, cfg.max_input_size_mb)
            typer.echo(f"Using config: {cfg.project_id} ({src_lang} -> {tgt_lang})")
        else:
            src_lang = src_lang or "en"
            tgt_lang = tgt_lang or "zh"

        # A6: cache check before any expensive LLM work.
        if _check_cache(
            input_path, output_path, config_path, no_cache=no_cache,
            no_restoration=no_restoration,
            no_glossary=no_glossary,
            glossary=glossary,
            glossary_max_terms=glossary_max_terms,
            src_lang=src_lang,
            tgt_lang=tgt_lang,
            styleguide=styleguide,
            no_styleguide=no_styleguide,
            polish=polish,
        ):
            cached_output = output_path / input_path.name
            if json_output:
                output_json(True, str(input_path), str(cached_output), src_lang, tgt_lang)
            else:
                typer.echo(
                    f"Translated (cached): {input_path.name} -> {cached_output} ({src_lang} -> {tgt_lang})"
                )
            logger.info(f"Completed: translate_xliff {input} (cache hit)")
            raise typer.Exit(code=ExitCode.SUCCESS)

        # A12.1: --glossary CLI flag (PR12). Same precedence as translate-md.
        loaded_glossary = _load_glossary_or_none(glossary, tgt_lang=tgt_lang)
        if no_glossary:
            loaded_glossary = None
        _apply_glossary_max_terms(loaded_glossary, glossary_max_terms)
        # Wave 4 (L-C1): glossary passed directly as function argument.

        # Load .env to get MINIMAX_API_KEY etc. before calling LLM
        _load_env_for_cli()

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

        _xliff_result = asyncio.run(_translate_xliff_async(
            Path(input), output_path, config_path, src_lang, tgt_lang,
            glossary=loaded_glossary,
            styleguide=styleguide_content,
            polish=polish,
        ))

        _untranslated_units = getattr(_xliff_result, "untranslated_units", 0)
        _total_units = getattr(_xliff_result, "total_units", 0)

        # Fail closed when every unit fell back to source (OL#179).
        if _total_units > 0 and _untranslated_units >= _total_units:
            _failed_output = output_path / Path(input).name
            try:
                _failed_output.unlink()
            except OSError:
                pass
            _message = (
                f"ERROR: all {_total_units} unit(s) were returned untranslated "
                f"- nothing was translated (LLM calls failed or were "
                f"rate-limited); removed {_failed_output}."
            )
            if json_output:
                output_json(
                    False, str(input_path), error=_message,
                    untranslated_units=_untranslated_units,
                )
            else:
                typer.echo(_message, err=True)
            logger.error(
                f"translate_xliff: all {_total_units} unit(s) untranslated "
                f"- nothing was translated"
            )
            raise typer.Exit(code=ExitCode.PIPELINE_ERROR)

        # A12.4: post-translate restoration runs after asyncio.run so
        # test fakes for ``_translate_xliff_async`` still observe it.
        if not no_restoration:
            try:
                _original_text = input_path.read_text(encoding="utf-8")
            except OSError:
                _original_text = ""
            _restoration_pool = _build_restoration_pool(config_path)
            _apply_post_translate_restoration(
                output_path / Path(input).name, _original_text, _restoration_pool,
            )

        # A6: cache the produced output so the next run is a cache hit.
        _write_cache(
            input_path, output_path, config_path, no_cache=no_cache,
            no_restoration=no_restoration,
            no_glossary=no_glossary,
            glossary=glossary,
            glossary_max_terms=glossary_max_terms,
            src_lang=src_lang,
            tgt_lang=tgt_lang,
            styleguide=styleguide,
            no_styleguide=no_styleguide,
            polish=polish,
        )

        # OL#44 §1: glossary coverage report. Non-blocking; informational.
        if report_coverage and not no_glossary and loaded_glossary is not None:
            try:
                from ol_terminology.coverage import format_coverage_report
                _original_text = input_path.read_text(encoding="utf-8")
                _output_file_path = output_path / Path(input).name
                _translated_text = _output_file_path.read_text(
                    encoding="utf-8"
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

        output_file = output_path / Path(input).name
        if json_output:
            output_json(
                True, str(input_path), str(output_file), src_lang, tgt_lang,
                untranslated_units=_untranslated_units,
            )
        else:
            typer.echo(
                f"Translated: {input_path.name} -> {output_file} "
                f"({src_lang} -> {tgt_lang}) "
                f"[untranslated: {_untranslated_units}/{_total_units}]"
            )
            if _untranslated_units > 0:
                typer.echo(
                    f"WARNING: {_untranslated_units} of {_total_units} unit(s) "
                    f"were returned untranslated; those units carry the "
                    f"source text verbatim.",
                    err=True,
                )
        logger.info(f"Completed: translate_xliff {input}")
        raise typer.Exit(code=ExitCode.SUCCESS)

    except typer.Exit:
        raise
    except OLQualityGateBlockedError as e:
        if json_output:
            output_json(False, str(input_path), error=str(e))
        else:
            typer.echo(f"Quality gate blocked: {e}", err=True)
        logger.critical(f"Quality gate blocked: translate_xliff {input} - {e}")
        raise typer.Exit(code=ExitCode.QUALITY_GATE_BLOCKED)
    except Exception as e:
        if isinstance(e, (ValueError, FileNotFoundError)):
            hint_init_suggestion()
        if json_output:
            output_json(False, str(input_path), error=str(e))
        else:
            typer.echo(f"Pipeline error: {e}", err=True)
        logger.error(f"Failed: translate_xliff {input} - {e}")
        raise typer.Exit(code=ExitCode.PIPELINE_ERROR)
