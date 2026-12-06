"""Batch processing orchestration for file translation."""

import asyncio
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from ol_batch.config import BatchConfig, BatchResult
from ol_config.defaults import DEFAULT_ENABLE_LQA
from ol_cli import (
    _generate_frontmatter,
    _generate_skip_frontmatter,
    _get_ol_version,
    _validate_lang_code,
)
from ol_concurrency.scheduler import ConcurrencyLimiter, QueueTimeoutError
from ol_logging.core import get_logger
from ol_md.pipeline import MDRepairPipeline
from ol_md.shield import shield_markdown, unshield_markdown
from ol_pool.router import ModelPool
from ol_config.gates_markers import NOT_RUN_MARKER, not_run_warning
from ol_config.schema import QualityGateConfig
from ol_lqa.quality_gates import run_quality_gates
from ol_terminology.glossary import get_relevant_terms
from ol_terminology.rag_injector import build_translate_prompt


@dataclass
class TranslationResult:
    """Result of a single file translation."""

    output_path: Path
    skipped: bool = False
    skip_reason: str | None = None
    detected_source_lang: str | None = None


@dataclass
class BatchProcessor:
    """Orchestrates parallel file translation with rate limiting."""

    def __init__(
        self,
        config: BatchConfig,
        model_pool: ModelPool,
        limiter: ConcurrencyLimiter,
        add_frontmatter: bool = True,
        src_lang: str = "en",
        tgt_lang: str = "zh",
        tm_service: Any = None,
        glossary: dict[str, dict[str, Any]] | None = None,
        detect_language: bool = True,
        enable_lqa: bool = DEFAULT_ENABLE_LQA,
        lqa_threshold: float = 7.0,
        lqa_max_retries: int = 2,
        quality_gates: QualityGateConfig | None = None,
    ) -> None:
        self._config = config
        self._pool = model_pool
        self._limiter = limiter
        self.add_frontmatter = add_frontmatter
        self.src_lang = src_lang
        self.tgt_lang = tgt_lang
        self._tm_service = tm_service
        self._glossary = glossary or {}
        self._detect_language = detect_language
        self._enable_lqa = enable_lqa
        self._lqa_threshold = lqa_threshold
        self._lqa_max_retries = lqa_max_retries
        self._quality_gates = quality_gates
        self._logger = get_logger("batch.processor")

    async def process_batch(
        self,
        files: list[Path],
        output_dir: Path,
        add_frontmatter: bool = True,
        src_lang: str = "en",
        tgt_lang: str = "zh",
        detect_language: bool = True,
        enable_lqa: bool | None = None,
        lqa_threshold: float | None = None,
        lqa_max_retries: int | None = None,
    ) -> BatchResult:
        self.add_frontmatter = add_frontmatter
        self.src_lang = src_lang
        self.tgt_lang = tgt_lang
        self._detect_language = detect_language
        # Allow per-batch override of LQA; falls back to constructor setting.
        if enable_lqa is not None:
            self._enable_lqa = enable_lqa
        if lqa_threshold is not None:
            self._lqa_threshold = lqa_threshold
        if lqa_max_retries is not None:
            self._lqa_max_retries = lqa_max_retries
        self._logger.info(f"Batch processing started: {len(files)} files")
        output_dir.mkdir(parents=True, exist_ok=True)

        succeeded: list[Path] = []
        failed: list[tuple[Path, str]] = []

        try:
            tasks = [self._process_single_file(file, output_dir) for file in files]

            results = await asyncio.gather(*tasks, return_exceptions=True)

            for file, result in zip(files, results):
                if isinstance(result, Exception):
                    error_msg = str(result)
                    # Unwrap ExceptionGroup if present
                    if isinstance(result, ExceptionGroup):
                        if result.exceptions:
                            error_msg = str(result.exceptions[0])
                    self._logger.error(f"File failed: {file.name} - {error_msg}")
                    failed.append((file, error_msg))
                elif isinstance(result, TranslationResult) and result is not None:
                    succeeded.append(result.output_path)
                else:
                    failed.append((file, "Unknown error"))
        except asyncio.CancelledError:
            raise

        result = BatchResult(
            succeeded=succeeded,
            failed=failed,
            total=len(files),
        )
        self._logger.info(f"Batch complete: {result.success_rate:.1f}% success rate")
        return result

    async def _process_single_file(
        self,
        input_path: Path,
        output_dir: Path,
    ) -> TranslationResult | None:
        self._logger.debug(f"Processing file: {input_path.name}")
        try:
            async with self._limiter.translation(timeout=self._config.timeout):
                return await self._translate_file(input_path, output_dir)
        except TimeoutError:
            raise QueueTimeoutError(
                f"Translation timed out for {input_path.name} after {self._config.timeout}s",
            )
        except Exception as e:  # expected — wrap in RuntimeError for caller
            raise RuntimeError(f"Failed to process {input_path.name}: {e}")

    async def _translate_file(
        self,
        input_path: Path,
        output_dir: Path,
    ) -> TranslationResult:
        original_text = input_path.read_text(encoding="utf-8")

        # Optional language detection for early exit
        if self._detect_language and input_path.suffix == ".md":
            try:
                from langdetect import detect

                detected_source_lang = detect(original_text)
                if detected_source_lang == self.tgt_lang:
                    output_file = output_dir / input_path.name
                    skipped_content = original_text

                    if self.add_frontmatter and not original_text.strip().startswith("---"):
                        safe_src = _validate_lang_code(detected_source_lang)
                        safe_tgt = _validate_lang_code(self.tgt_lang)
                        frontmatter = _generate_skip_frontmatter(
                            source_lang=safe_src,
                            target_lang=safe_tgt,
                            original_filename=input_path.name,
                            ol_version=_get_ol_version(),
                            detected_source_lang=detected_source_lang,
                        )
                        skipped_content = frontmatter + original_text

                    output_file.write_text(skipped_content, encoding="utf-8")
                    return TranslationResult(
                        output_path=output_file,
                        skipped=True,
                        skip_reason="already_in_target_language",
                        detected_source_lang=detected_source_lang,
                    )
            except ImportError:
                # langdetect not installed, proceed with translation
                self._logger.warning("langdetect not available, skipping language detection")
            except Exception as e:
                self._logger.warning(f"Language detection failed: {e}, proceeding with translation")

        shielded, shield_map = shield_markdown(original_text)

        context = None
        if self._tm_service:
            tm_matches = self._tm_service.search(shielded, threshold=0.85, src_lang=self.src_lang, tgt_lang=self.tgt_lang)[:3]
            if tm_matches:
                # Convert TMMatch dataclass instances to dicts for build_translate_prompt
                tm_match_dicts = [
                    {"source": m.source, "target": m.target, "score": m.similarity}
                    for m in tm_matches
                ]
                glossary_terms = get_relevant_terms(shielded, glossary=self._glossary, top_k=5)
                context = build_translate_prompt(
                    text=shielded,
                    src_lang=self.src_lang,
                    tgt_lang=self.tgt_lang,
                    tm_matches=tm_match_dicts,
                    glossary_terms=glossary_terms,
                )

        translated = await self._pool.translate(
            shielded,
            self.src_lang,
            self.tgt_lang,
            context,
        )

        # POST_MORTEM OL-1: if LQA is enabled, route the translation through
        # the JudgeService + RetryManager so low-quality first passes are
        # auto-retried. Falls back to the raw translation if LQA helpers
        # are unavailable (e.g. tests don't mock JudgeService).
        # Issue #252: an LQA retry that raised is not a pass either. The raw
        # translation stays usable, but the failure must leave a trace on the
        # same warnings channel as the quality gates below.
        lqa_warnings: list[str] = []
        if self._enable_lqa:
            try:
                from ol_lqa.judge import JudgeService
                from ol_retry.retry import RetryManager

                judge = JudgeService(
                    pass_threshold=self._lqa_threshold, model_pool=self._pool,
                )
                retry_mgr = RetryManager(
                    max_retries=self._lqa_max_retries,
                    pass_threshold=self._lqa_threshold,
                )

                async def _translate_fn() -> str:
                    return await self._pool.translate(
                        shielded, self.src_lang, self.tgt_lang, context,
                    )

                async def _judge_fn(source: str, target: str, unit_id: str):
                    return await judge.judge(
                        source, target, unit_id,
                        source_lang=self.src_lang, target_lang=self.tgt_lang,
                    )

                retry_result = await retry_mgr.execute_with_retry(
                    f"batch_{input_path.name}", shielded, _translate_fn, _judge_fn,
                )
                translated = retry_result.best_translation
                if retry_result.warning:
                    self._logger.warning(
                        f"LQA auto-retry for {input_path.name}: {retry_result.warning}"
                    )
            except Exception as lqa_err:
                lqa_warnings.append(
                    not_run_warning(
                        f"lqa retry raised {type(lqa_err).__name__}: {lqa_err}"
                    )
                )
                self._logger.warning(
                    f"LQA path failed for {input_path.name}, "
                    f"using raw translation: {type(lqa_err).__name__}: {lqa_err} "
                    f"(recorded as {NOT_RUN_MARKER} in the output warnings)"
                )

        if shield_map:
            translated = unshield_markdown(translated, shield_map)

        repaired = MDRepairPipeline().repair(translated, original_text, shield_map)

        # Issue #56: run quality gates on the clean repaired text (before
        # frontmatter is added, so length ratios measure content, not metadata).
        qg_warnings: list[str] = list(lqa_warnings)
        if self._quality_gates is not None:
            qg_warnings.extend(
                self._collect_quality_gate_warnings(
                    input_path, original_text, repaired,
                )
            )

        if (
            self.add_frontmatter
            and input_path.suffix == ".md"
            and not repaired.strip().startswith("---")
        ):
            safe_src = _validate_lang_code(self.src_lang)
            safe_tgt = _validate_lang_code(self.tgt_lang)
            frontmatter = _generate_frontmatter(
                source_lang=safe_src,
                target_lang=safe_tgt,
                original_filename=input_path.name,
                ol_version=_get_ol_version(),
            )
            repaired = frontmatter + repaired

        # Append quality gate warnings after frontmatter (if any) so they
        # survive downstream markdown processing as trailing HTML comments.
        if qg_warnings:
            if input_path.suffix == ".md":
                comment_lines = ["", "<!-- Quality gate warnings -->"]
                comment_lines.extend(f"<!-- {w} -->" for w in qg_warnings)
                repaired += "\n".join(comment_lines)

        if self._tm_service:
            try:
                self._tm_service.add(shielded, repaired, self.src_lang, self.tgt_lang)
            except Exception:
                import logging
                logging.getLogger(__name__).warning(
                    f"TM add failed for {input_path.name}, continuing"
                )

        output_file = output_dir / input_path.name
        output_file.write_text(repaired, encoding="utf-8")

        return TranslationResult(output_path=output_file)

    def _collect_quality_gate_warnings(
        self,
        input_path: Path,
        original_text: str,
        repaired: str,
    ) -> list[str]:
        """Run quality gates on *original_text* → *repaired*, log and return warnings.

        The caller is responsible for appending the returned warnings to the
        output file (as ``<!-- OL_WARN:… -->`` comments for ``.md`` files).
        Warnings are always logged at INFO level regardless of file type.

        A gate pass that *raised* never executed, so it must not look like a
        clean pass (issue #252): the returned list then carries a single
        ``OL_GATES_NOT_RUN: quality gates raised <ExcType>: <msg>`` marker and
        the exception is logged at WARNING level. All gates disabled is a
        deliberate opt-out, not a failure, and still returns ``[]``.
        """
        qg = self._quality_gates
        any_enabled = (
            qg.inline_tags
            or qg.terminology
            or qg.length_ratio.enabled
            or qg.locale.enabled
            or qg.source_script_check
            or qg.protocol_artifact_check
            or qg.invented_token_check
        )
        if not any_enabled:
            return []

        try:
            warnings = run_quality_gates(
                source=original_text,
                target=repaired,
                glossary=self._glossary if self._glossary else None,
                inline_tags_enabled=qg.inline_tags,
                terminology_enabled=qg.terminology,
                length_ratio_enabled=qg.length_ratio.enabled,
                length_ratio_min=qg.length_ratio.min,
                length_ratio_max=qg.length_ratio.max,
                locale_enabled=qg.locale.enabled,
                target_locale=qg.locale.target_locale,
                source_script_check_enabled=qg.source_script_check,
                protocol_artifact_check_enabled=qg.protocol_artifact_check,
                invented_token_check_enabled=qg.invented_token_check,
                src_lang=self.src_lang,
            )
        except Exception as exc:
            marker = not_run_warning(
                f"quality gates raised {type(exc).__name__}: {exc}"
            )
            self._logger.warning(
                "Quality gates failed for %s: %s (recorded as %s)",
                input_path.name, exc, marker,
            )
            return [marker]

        for w in warnings:
            self._logger.info(
                "Quality gate warning for %s: %s", input_path.name, w,
            )

        return warnings
