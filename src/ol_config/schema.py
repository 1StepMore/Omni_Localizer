"""Config schema using pydantic."""
import logging
import os
import re
from enum import Enum
from typing import Any

from pydantic import BaseModel, Field, model_validator


class LLMModelRole(str, Enum):
    """Role for LLM model in the pipeline."""

    TRANSLATION = "translation"
    JUDGING = "judging"
    RESTORATION = "restoration"
    PROFILING = "profiling"


def _check_env_vars(value: str | None, field_name: str = "api_key") -> None:
    if value is None:
        return
    # FAKE_LLM seam swaps the model pool for _FakeModelPool which never
    # resolves ${ENV_VAR} keys, so the existence check is moot and would
    # fail hermetic tests. See audit T1 (2026-06-21).
    if os.environ.get("OMNI_TEST_FAKE_LLM") == "1":
        return
    env_vars = re.findall(r'\$\{([^}]+)\}', value)
    for var in env_vars:
        # OL#195: a var set to the empty string is just as unusable as an
        # unset one (an empty api_key reaches the provider as-is and comes
        # back as 401 / "api key not found"), so both count as unresolved.
        # This mirrors router._unresolved_env_vars / cli.doctor.
        if not os.environ.get(var):
            logging.warning(
                "Environment variable '%s' referenced in %s but not set or empty. "
                "This model config may fail at runtime if used.",
                var, field_name,
            )


class LLMModelConfig(BaseModel):
    provider: str = Field(..., description="LLM provider: openai, anthropic, deepseek, etc.")
    model: str = Field(..., description="Model name: gpt-4, claude-3-sonnet, etc.")
    priority: int = Field(1, ge=1, description="Priority (1=highest). Lower number = higher priority.")
    api_key: str | None = Field(None, description="API key. Can also use env var ${VAR} syntax.")
    base_url: str | None = Field(None, description="Custom API endpoint. Can use env var ${VAR} syntax.")
    role: LLMModelRole = Field(..., description="Role: translation, judging, or restoration")
    timeout: float | None = Field(
        120.0,
        description=(
            "Per-request LLM call timeout in seconds. Default 120s "
            "(round 12: was 60s, too tight for long PPTX/XLIFF content — "
            "tier 4 pptx en→zh hit litellm.Timeout at 62s on Sherlock)."
        ),
    )
    requests_per_minute: int = Field(
        500, ge=1,
        description=(
            "Per-deployment requests-per-minute cap forwarded to litellm Router. "
            "Used as a routing weight by default; for hard 429 enforcement, "
            "the Router must be initialized with enforce_model_rate_limits=True. "
            "Default 500 preserves the legacy hardcoded value. "
            "Not the knob for concurrency-capped providers — see "
            "max_parallel_requests."
        ),
    )
    max_parallel_requests: int | None = Field(
        None, ge=1,
        description=(
            "Per-deployment cap on SIMULTANEOUS in-flight requests, forwarded "
            "to litellm_params['max_parallel_requests'] and enforced by a "
            "per-deployment semaphore. Leave unset (the default) to impose no "
            "client-side concurrency cap. Set it when the provider's real "
            "ceiling is concurrency rather than rate: some providers return "
            "429 naming a concurrency number, Zhipu returns "
            "'code 1305 该模型当前访问量过大'. requests_per_minute "
            "cannot prevent either."
        ),
    )
    max_tokens: int | None = Field(
        None, ge=1,
        description=(
            "Per-deployment max_tokens override, forwarded to "
            "litellm_params['max_tokens'] and applied to every call routed to "
            "this entry. Leave unset (the default) to keep the pipeline's "
            "existing per-call value, so configs that do not declare it behave "
            "exactly as before. Set it on reasoning models whose thinking "
            "budget can exceed the pipeline default: iFlytek Spark (spark-x2.6, "
            "OpenAI-compatible MaaS) emitted a single 4292-token answer, so the "
            "entry needs a larger ceiling than the 4096 used elsewhere."
        ),
    )
    extra_body: dict[str, Any] | None = Field(
        None,
        description=(
            "Per-deployment provider-specific request body, forwarded to "
            "litellm_params['extra_body']. Leave unset (the default) to send "
            "no extra body, so configs that do not declare it are unchanged. "
            "LiteLLM forwards provider-specific body parameters ONLY through "
            "extra_body; a sibling key such as additional_body is silently "
            "dropped. Reasoning background: iFlytek Spark (spark-x2.6) spends "
            "max_tokens on hidden thinking, so long inputs end with "
            "finish_reason=length and empty content unless thinking is "
            "disabled. Spark accepts "
            "{'thinking': {'type': 'disabled'}} and "
            "{'chat_template_kwargs': {'enable_thinking': False}}."
        ),
    )
    extra_headers: dict[str, str] | None = Field(
        None,
        description=(
            "Per-deployment HTTP headers, forwarded to litellm_params['extra_headers']. "
            "Values support ${ENV_VAR} expansion like api_key/base_url. "
            "Leave unset (the default) to send no extra headers, so configs that "
            "do not declare it are unchanged."
        ),
    )

    @model_validator(mode='after')
    def validate_env_vars(self) -> 'LLMModelConfig':
        # The model name is checked too (#448): generic endpoint entries
        # carry model: ${LLM_MODEL} and must warn when it is unset.
        _check_env_vars(self.model, "model")
        _check_env_vars(self.api_key, "api_key")
        _check_env_vars(self.base_url, "base_url")
        return self

class RateLimitBackoffConfig(BaseModel):
    """429 backoff policy shared by the retry loop and intra-role failover.

    Defaults are active without any ``config/*.yaml`` change: the retry loop
    waits ``base_delay_s * 2**attempt`` capped at ``max_delay_s``, honours a
    provider-supplied ``Retry-After``, and adds up to 25% jitter so a batch of
    concurrent requests does not retry in lockstep.
    """

    enabled: bool = Field(
        True,
        description="Wait between 429 retries (disable to retry immediately).",
    )
    base_delay_s: float = Field(
        5.0, ge=0.0,
        description="Base delay for the exponential series (seconds).",
    )
    max_delay_s: float = Field(
        60.0, gt=0.0,
        description=(
            "Hard ceiling for a single wait (seconds). Kept below typical "
            "caller timeouts so backoff never outlives the request."
        ),
    )
    max_attempts_per_model: int = Field(
        4, ge=1,
        description="Attempts on one model before stepping to the next same-role model.",
    )
    jitter: bool = Field(
        True,
        description="Add [0, 25%] random jitter to avoid synchronized retries.",
    )


class LLMPoolConfig(BaseModel):
    """LLM model pool configuration."""

    translation: list[LLMModelConfig] = Field(default_factory=list, description="Translation models")
    judging: list[LLMModelConfig] = Field(default_factory=list, description="Judging models")
    restoration: list[LLMModelConfig] = Field(default_factory=list, description="Restoration models")
    profiling: list[LLMModelConfig] = Field(default_factory=list, description="Profiling models")
    rate_limit_backoff: RateLimitBackoffConfig = Field(
        default_factory=RateLimitBackoffConfig,
        description="429 retry/failover backoff policy.",
    )

    @model_validator(mode='after')
    def check_min_models_per_role(self) -> 'LLMPoolConfig':
        for role_field in ('translation', 'judging', 'restoration'):
            models = getattr(self, role_field, [])
            if len(models) < 2:
                raise ValueError(
                    f"'{role_field}' must have at least 2 models (primary + backup), "
                    f"got {len(models)}",
                )
        return self


class LengthRatioGateConfig(BaseModel):
    """Length ratio quality gate configuration.

    Validates that the translated length stays within a reasonable
    ratio of the source length (source_len * min <= target_len <= source_len * max).
    """

    enabled: bool = Field(True, description="Enable length ratio check")
    min: float = Field(0.5, description="Minimum source/target length ratio")
    max: float = Field(2.0, description="Maximum source/target length ratio")


class LocaleGateConfig(BaseModel):
    """Locale quality gate configuration.

    Validates that the translated output uses the expected locale
    conventions (date formats, number formats, etc.).
    """

    enabled: bool = Field(True, description="Enable locale check")
    target_locale: str = Field("en-US", description="Expected target locale (BCP-47 format)")


class QualityGateConfig(BaseModel):
    """Quality gate configuration for translation validation.

    Controls which post-translation quality gates are active and
    how they are configured. Each sub-gate can be independently
    enabled or disabled.
    """

    inline_tags: bool = Field(True, description="Verify inline tags are preserved in translation")
    terminology: bool = Field(True, description="Verify glossary terms are used correctly")
    length_ratio: LengthRatioGateConfig = Field(
        default_factory=LengthRatioGateConfig,
        description="Length ratio gate configuration",
    )
    locale: LocaleGateConfig = Field(
        default_factory=LocaleGateConfig,
        description="Locale gate configuration",
    )
    source_script_check: bool = Field(
        True,
        description="Gate 6: detect source-language script characters "
        "(e.g. CJK) that leaked into the target translation. "
        "Automatically suppressed when source text contains no "
        "CJK characters or the target locale is a CJK locale.",
    )
    protocol_artifact_check: bool = Field(
        True,
        description="Gate 7: detect LLM protocol/metadata markers "
        "(e.g. [USERTEXTSTART], [INST], [SYSTEM_PROMPT]) that "
        "reflected into the translated text as literal content.",
    )
    invented_token_check: bool = Field(
        True,
        description="Gate 8: detect model-invented glued tokens "
        "(e.g. manufacturingGovorun) that appear in neither the source "
        "nor the target language (OL#158).",
    )
    block_on_source_script_fragment: bool = Field(
        False,
        description="When True, Gate 6 (SOURCE_SCRIPT_FRAGMENT) "
        "blocks the pipeline from proceeding when CJK characters "
        "are detected in non-CJK target locales, instead of only "
        "recording a warning note.",
    )


class ProjectConfig(BaseModel):
    """Main project configuration."""

    project_id: str = Field("default-project", description="Unique project identifier")
    source_lang: str = Field("en", description="Source language code: en, zh, ja, etc.")
    target_lang: str = Field("zh", description="Target language code: zh, en, ja, etc.")
    glossary_path: str | None = Field(None, description="Path to glossary file (CSV/TBX)")
    llm_pool: LLMPoolConfig = Field(..., description="LLM model pool configuration")
    enable_lqa: bool = Field(False, description="Auto-invoke LQA judge with retry in main pipeline")
    lqa_threshold: float = Field(7.0, description="LQA judge pass threshold (0-10)")
    lqa_max_retries: int = Field(2, description="Max LQA retries (best-of-N strategy)")
    # A3 — slim-pipeline-hardening
    cache_system_prompt: bool = Field(
        True,
        description=(
            "Cache LLM completions in an in-process LRU keyed by "
            "(model, prompt_hash, temperature). Disabled automatically when "
            "temperature != 0. Re-run optimization; no first-run speedup."
        ),
    )
    max_input_size_mb: int = Field(50, ge=1, description="Reject input files larger than this (MB)")
    max_xliff_concurrent: int = Field(20, ge=1, description="Max concurrent in-flight trans-unit translations in XLIFF path")
    max_md_concurrent: int = Field(5, ge=1, description="Max concurrent in-flight trans-unit translations in MD path. Set to 1 to force the serial shield+translate path (1 translate + 1 judge call instead of per-unit calls); dramatically faster for large docs with slow judge models.")
    quality_gates: QualityGateConfig = Field(
        default_factory=QualityGateConfig,
        description="Quality gate configuration for post-translation validation",
    )
