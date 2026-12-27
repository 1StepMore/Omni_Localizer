"""translate_md_text MCP tool for Omni-Localizer."""

from __future__ import annotations

import asyncio
import base64
import json
import logging
import re
from pathlib import Path
from typing import Any

_logger = logging.getLogger(__name__)

from ol_mcp.gates import run_gates, skip_gates
from ol_mcp.tools import (
    _error_response,
    _get_config_path,
    _register_tool,
    _success_response,
    _task_tracker,
    TranslateInput,
    mcp_error_boundary,
)
from ol_mcp.auth import auth_failure_response, check_auth
from ol_mcp.path_denials import denial_for
from ol_mcp.rate_limiter import check_rate_limit, rate_limit_failure_response
from ol_mcp.security import get_default_validator
from ol_mcp.task_tracker import TaskStatus
from ol_md.pipeline import MDRepairPipeline
from ol_md.shield import shield_markdown, unshield_markdown
from ol_mcp._pool import translation_pool
from ol_lqa.quality_gates import run_quality_gates
from ol_terminology.glossary import get_relevant_terms as _get_relevant_terms, load_glossary_from_path
from ol_terminology.rag_injector import build_translate_prompt


# Pattern matches base64-encoded image references: "![Image N](base64encoded)"
_BASE64_IMG_PATTERN = re.compile(
    r'!\[Image (\d+)\]\(([A-Za-z0-9+/=]{20,})\.(png|jpg|jpeg|gif)\)'
)
_IMG_REF_PATTERN = re.compile(r'!\[Image (\d+)\]\(([^)]+)\)')


def _try_decode_b64_image(s: str) -> str:
    """Try to decode a string as base64; return original if it decodes to an image ref."""
    try:
        decoded = base64.b64decode(s.encode('ascii')).decode('utf-8', errors='strict')
        if decoded.startswith('![Image ') and '](' in decoded:
            return decoded
    except Exception:  # expected — best-effort base64 decode
        pass
    return s


def _dedup_b64_image_refs(text: str) -> str:
    """Remove base64 image lines whose decoded content is already in text as a standard ref."""
    existing_refs = set(_IMG_REF_PATTERN.findall(text))
    def replacer(m: re.Match) -> str:
        img_num, b64_data, _ext = m.group(1), m.group(2), m.group(3)
        decoded = _try_decode_b64_image(b64_data)
        key = (img_num, decoded.split('](', 1)[1].rstrip(')'))
        already_exists = key in existing_refs or any(
            n == img_num and decoded.split('](', 1)[1].rstrip(')') in ref
            for n, ref in existing_refs
        )
        return '' if already_exists else m.group(0)
    return _BASE64_IMG_PATTERN.sub(replacer, text)


async def _translate_single(
    content: str,
    source_lang: str,
    target_lang: str,
    glossary: dict[str, dict[str, Any]] | None,
    config_path: str,
    glossary_max_terms: int = 5,
    no_glossary: bool = False,
    no_restoration: bool = False,
    styleguide_path: str | None = None,
    no_styleguide: bool = False,
    polish: bool = False,
) -> tuple[str, list[str]]:
    """Translate a single text through shield → translate → repair → unshield."""
    warnings: list[str] = []

    try:
        shielded, shield_map = shield_markdown(content)

        styleguide_section: str | None = None
        if styleguide_path and not no_styleguide:
            from ol_style.schema import StyleGuide
            try:
                sg = StyleGuide.from_json_file(styleguide_path)
                styleguide_section = sg.to_prompt_section()
            except Exception as e:  # expected
                warnings.append(f"StyleGuide load failed: {e}")
                styleguide_section = None
        if no_styleguide:
            styleguide_section = None

        context = None
        if glossary and not no_glossary:
            terms = _get_relevant_terms(shielded, glossary=glossary, top_k=glossary_max_terms)
            if terms:
                context = build_translate_prompt(
                    text=shielded,
                    src_lang=source_lang,
                    tgt_lang=target_lang,
                    tm_matches=None,
                    glossary_terms=terms,
                    style_guide=styleguide_section,
                )
        elif styleguide_section:
            context = build_translate_prompt(
                text=shielded,
                src_lang=source_lang,
                tgt_lang=target_lang,
                style_guide=styleguide_section,
            )

        pool = translation_pool(config_path)
        translated = await pool.translate(shielded, source_lang, target_lang, context)

        if shield_map:
            unshielded = unshield_markdown(translated, shield_map)
            repaired = MDRepairPipeline().repair(unshielded, content, shield_map)
        else:
            repaired = translated

        # E2E-14 residual fix: deduplicate base64-encoded image refs.
        # OPP may emit base64 data URIs for images; the LLM can re-encode
        # already-unshielded image refs as fresh base64 lines. These decode
        # to the same standard refs already present in the text and must be
        # dropped to avoid polluting the output.
        repaired = _dedup_b64_image_refs(repaired)

        # #328: enforce the glossary post-translation (the prompt injection
        # alone cannot stop the model from mixing renderings of one term).
        if glossary and not no_glossary:
            from ol_terminology.unification import unify_glossary_terms

            repaired = unify_glossary_terms(repaired, glossary)

        # #328: drop OPP figure/paragraph anchors (``#46``) that were
        # standalone lines in the source.
        from ol_post.cleanup import strip_reference_placeholders

        repaired = strip_reference_placeholders(repaired, content)

        if polish:
            from ol_xliff.polish import polish_md_text
            repaired = await polish_md_text(repaired, source_lang, target_lang, pool)

        return repaired, warnings
    except Exception as e:
        _logger.exception("translate_md_text failed: %s", e)
        raise


async def _run_translate_md_async(
    request_id: str,
    content: str,
    source_lang: str,
    target_lang: str,
    glossary_path: str | None,
    config_path: str | None,
    glossary_max_terms: int,
    no_glossary: bool,
    no_restoration: bool,
    add_frontmatter: bool,
    styleguide_path: str | None = None,
    no_styleguide: bool = False,
    polish: bool = False,
    no_quality_gates: bool = False,
) -> None:
    """Background coroutine for async translate_md_text. Updates task tracker."""
    try:
        _task_tracker.update_progress(request_id, TaskStatus.RUNNING, progress=0.0)

        resolved_config = _get_config_path(config_path)
        warnings: list[str] = []
        glossary: dict[str, dict[str, Any]] | None = None
        if glossary_path and not no_glossary:
            try:
                glossary = load_glossary_from_path(
                    glossary_path,
                    config_dir=Path(glossary_path).parent if not Path(glossary_path).is_absolute() else None,
                )
            except Exception as e:  # expected — glossary load is best-effort
                warnings.append(f"Glossary load failed: {e}")

        result, _ = await _translate_single(
            content, source_lang, target_lang,
            glossary, resolved_config,
            glossary_max_terms=glossary_max_terms,
            no_glossary=no_glossary,
            no_restoration=no_restoration,
            styleguide_path=styleguide_path,
            no_styleguide=no_styleguide,
            polish=polish,
        )

        # Post-translation quality gates (Issues #56, #115)
        if no_quality_gates:
            gate_outcome = skip_gates(warnings)
        else:
            gate_outcome = run_gates(
                resolved_config, warnings,
                lambda qg: warnings.extend(run_quality_gates(
                    content, result,
                    glossary=glossary,
                    inline_tags_enabled=qg.inline_tags,
                    terminology_enabled=qg.terminology and glossary is not None,
                    length_ratio_enabled=qg.length_ratio.enabled,
                    length_ratio_min=qg.length_ratio.min,
                    length_ratio_max=qg.length_ratio.max,
                    locale_enabled=qg.locale.enabled,
                    target_locale=qg.locale.target_locale,
                    source_script_check_enabled=qg.source_script_check,
                    protocol_artifact_check_enabled=qg.protocol_artifact_check,
                    invented_token_check_enabled=qg.invented_token_check,
                    src_lang=source_lang,
                )),
            )

        if add_frontmatter:
            from ol_cli import _generate_frontmatter, _validate_lang_code, _get_ol_version
            safe_src = _validate_lang_code(source_lang)
            safe_tgt = _validate_lang_code(target_lang)
            frontmatter = _generate_frontmatter(
                source_lang=safe_src, target_lang=safe_tgt,
                original_filename="input.md", ol_version=_get_ol_version(),
            )
            result = frontmatter + result

        payload = {
            "translated": result,
            "warnings": warnings,
            "source_lang": source_lang,
            "target_lang": target_lang,
            "quality_gates": gate_outcome.as_response_field(),
        }
        _task_tracker.update_progress(request_id, TaskStatus.COMPLETED, progress=1.0, result=payload)
    except Exception as e:  # expected — background task failure, update tracker
        _task_tracker.update_progress(
            request_id, TaskStatus.FAILED,
            error={"code": "OL_TRANSLATE_FAILED", "message": str(e)},
        )


@_register_tool(
    "translate_md_text",
    TranslateInput,
    "Translate markdown text (no file I/O).",
)
@mcp_error_boundary
async def translate_md_text(params: TranslateInput) -> str:
    # H5: token bucket rate limiter
    rate_ok, rate_err = check_rate_limit()
    if not rate_ok:
        return json.dumps(rate_limit_failure_response(), ensure_ascii=False)
    # 2026-06-18 round 16 Phase A4: MCP shared-secret auth.
    auth_ok, _ = check_auth(params.shared_secret)
    if not auth_ok:
        return json.dumps(auth_failure_response(), ensure_ascii=False)

    if params.async_mode:
        request_id = _task_tracker.create_task()
        asyncio.create_task(_run_translate_md_async(
            request_id=request_id,
            content=params.content,
            source_lang=params.source_lang,
            target_lang=params.target_lang,
            glossary_path=params.glossary_path,
            config_path=params.config_path,
            glossary_max_terms=params.glossary_max_terms,
            no_glossary=params.no_glossary,
            no_restoration=params.no_restoration,
            add_frontmatter=params.add_frontmatter,
            styleguide_path=params.styleguide_path,
            no_styleguide=params.no_styleguide,
            polish=params.polish,
            no_quality_gates=params.no_quality_gates,
        ))
        return json.dumps(
            _success_response({"request_id": request_id, "status": "pending"}),
            ensure_ascii=False,
        )

    """
    Translate markdown text using OL's translation pipeline.

    Handles code blocks, links, images automatically (preserved, not translated).
    Runs through shield → translate → repair → unshield pipeline.

    Returns a JSON string with: success, translated, warnings, source_lang,
    target_lang, quality_gates
    """

    warnings: list[str] = []
    config_path = _get_config_path(params.config_path)

    _validator = get_default_validator()
    if params.glossary_path and not params.no_glossary:
        _gv = _validator.validate_path(params.glossary_path)
        if not _gv.success:
            return json.dumps(
                _error_response(*denial_for(_gv)),
                ensure_ascii=False,
            )
    if params.styleguide_path and not params.no_styleguide:
        _sv = _validator.validate_path(params.styleguide_path)
        if not _sv.success:
            return json.dumps(
                _error_response(*denial_for(_sv)),
                ensure_ascii=False,
            )

    try:
        glossary: dict[str, dict[str, Any]] | None = None
        if params.glossary_path and not params.no_glossary:
            try:
                glossary = load_glossary_from_path(
                    params.glossary_path,
                    config_dir=Path(params.glossary_path).parent if not Path(params.glossary_path).is_absolute() else None,
                )
            except Exception as e:  # expected — glossary load is best-effort
                warnings.append(f"Glossary load failed: {e}")

        result, _ = await _translate_single(
            params.content,
            params.source_lang,
            params.target_lang,
            glossary,
            config_path,
            glossary_max_terms=params.glossary_max_terms,
            no_glossary=params.no_glossary,
            no_restoration=params.no_restoration,
            styleguide_path=params.styleguide_path,
            no_styleguide=params.no_styleguide,
            polish=params.polish,
        )

        # Post-translation quality gates (Issues #56, #115)
        if params.no_quality_gates:
            gate_outcome = skip_gates(warnings)
        else:
            gate_outcome = run_gates(
                config_path, warnings,
                lambda qg: warnings.extend(run_quality_gates(
                    params.content, result,
                    glossary=glossary,
                    inline_tags_enabled=qg.inline_tags,
                    terminology_enabled=qg.terminology and glossary is not None,
                    length_ratio_enabled=qg.length_ratio.enabled,
                    length_ratio_min=qg.length_ratio.min,
                    length_ratio_max=qg.length_ratio.max,
                    locale_enabled=qg.locale.enabled,
                    target_locale=qg.locale.target_locale,
                    source_script_check_enabled=qg.source_script_check,
                    protocol_artifact_check_enabled=qg.protocol_artifact_check,
                    invented_token_check_enabled=qg.invented_token_check,
                    src_lang=params.source_lang,
                )),
            )

        from ol_cli import _generate_frontmatter, _validate_lang_code, _get_ol_version

        if params.add_frontmatter:
            safe_src = _validate_lang_code(params.source_lang)
            safe_tgt = _validate_lang_code(params.target_lang)
            frontmatter = _generate_frontmatter(
                source_lang=safe_src,
                target_lang=safe_tgt,
                original_filename="input.md",
                ol_version=_get_ol_version(),
            )
            result = frontmatter + result

        content = {
            "translated": result,
            "warnings": warnings,
            "source_lang": params.source_lang,
            "target_lang": params.target_lang,
            "quality_gates": gate_outcome.as_response_field(),
        }
        resp = _success_response(content)
        resp["translated"] = result  # backward-compat alias (1 release)
        return json.dumps(resp, ensure_ascii=False)

    except Exception as e:
        error_msg = str(e) if str(e) else type(e).__name__
        _logger.error("translate_md_text failed: error=%s", error_msg, exc_info=True)
        return json.dumps(
            _error_response("OL_TRANSLATE_FAILED", error_msg),
            ensure_ascii=False,
        )
