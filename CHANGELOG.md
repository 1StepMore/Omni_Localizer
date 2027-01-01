# Changelog

All notable changes to this project will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.0.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [0.7.3] — 2026-12-19

### Changed

- **OL#281 — `mcp>=2.0.0,<3.0.0` is now a base dependency of `omni-localizer`** (`pyproject.toml`): 0.7.2 shipped the mcp 2.x `ol_mcp` but declared `mcp>=2` only under the optional `[mcp]` extra, so a consumer that installed bare `omni-localizer` (e.g. AutoMedia's `[omni]` extra) could resolve `mcp` 1.x and crash at import (`TypeError: Server.__init__() got an unexpected keyword argument 'on_list_tools'`). The extra is kept (now empty) so `omni-localizer[mcp]` callers keep working.

### Fixed

- **OL#299 — the `OMNI_TEST_FAKE_LLM` echo no longer corrupts shield-placeholder lines** (`src/ol_pool/fake.py`): `_FakeModelPool.translate()` prefixed the whole source with `[zh] `, which also rewrote a leading `[OL:CUE:NNNN]` line; after unshielding, the SRT index line became `[zh] 1` and `cue_integrity_warning()` failed the unit as `CUE_COUNT_MISMATCH` (29 false-red CLI matrix cells in e2e-test-suite#507). The prefix now lands on the first non-empty, non-placeholder line only; placeholder lines pass through untouched.

## [Unreleased]

### Added

- **OL#334 — BYOM `engine=agent` plan/apply for translation** (`src/ol_pool/byom.py`, `src/cli/translate_md.py`, `src/cli/translate_xliff.py`): translation requests are hashed into a stable `req_id`, answered from a JSONL answers file (`{req_id,text}` lines), and missing ones are appended to a plan JSONL; the CLI prints `pending=N` and exits `4` until the harness fills the answers, then exits `0`. Selectable via `--engine` / `--plan` / `--answers` or `OL_LLM_ENGINE` / `OL_LLM_PLAN` / `OL_LLM_ANSWERS`.

### Changed

- **OL#336 — `engine=agent` is now the default; `litellm` moved to the optional `[llm]` extra** (`pyproject.toml`, `src/ol_pool/byom.py`): a fresh install needs zero product keys; `--engine llm` (or `OL_LLM_ENGINE=llm`) selects the legacy model-pool path and requires `pip install -e ".[llm]"` plus your own provider key.
- **OL#341 — `ol doctor` marks `env vars resolve` as `n/a (agent engine — no key needed)` under the default agent engine** (`src/cli/doctor.py`).

## [0.7.2] — 2026-12-11

### Added

- **OL#195 — `config/local.example.yaml`, the on-repo model-pool template** (`config/local.example.yaml`): the pool's single source of truth (`config/local.yaml`) is gitignored (`.gitignore:66`) and had no committed example, so a new machine could only copy another machine's file — two owner machines ran completely different pools (spark-x2.6 P1 at seconds per call vs AMD P1 at 50–58s + 429s) and validation conclusions stopped being reproducible. The template ships four roles × 2 tiers (the `LLMPoolConfig` hard minimum for translation/judging/restoration, profiling kept homogeneous), P1 `spark-x2.6` with `extra_body: {enable_thinking: false}`, P2 a cross-vendor placeholder (`${FALLBACK_API_KEY}` + `example.com` endpoint placeholder), all `api_key`s as `${ENV}` references, and the hard-won semantic comments (per-role ≥2 tiers is a hard constraint; `requests_per_minute` is the simple-shuffle routing weight, not a cap; the backup tier's weight 1 ≈ 5% of daily traffic with real failover done by priority stepping; spark-x2.6 is a thinking model — without `enable_thinking: false` content comes back empty with `finish_reason=length`; priority 2 must be a DIFFERENT vendor's credentials since same-origin keys only survive transient 429/5xx, not content-policy refusals; reasoning models like deepseek need `max_tokens ≥ 8192` or thinking eats the budget). The `.gitignore` `config/local.*.yaml` glob gained a `!config/local.example.yaml` negation so the template stays tracked.

- **OL#195 — config-template CI gate** (`scripts/check_local_example.py`, wired as a named step in the existing `test-full` job of `.github/workflows/test.yml` — no new job): `config/local.example.yaml` must parse through the real loader (`ol_config.loader.load_config` — pydantic schema + hardcoded-key SecurityError scan), every role must have ≥2 tiers, and every `api_key` must be exactly one `${ENV}` reference. Break evidence: deleting one role's P2 tier exits 1 and turns the step red. Locked hermetically by `tests/test_local_example_config.py` (which also asserts no single-machine/loopback address appears anywhere in the template).

### Changed

- **OL#195 — an env var set to the empty string is now treated as unusable, same as unset** (`src/ol_config/schema.py:_check_env_vars`, `src/ol_pool/router.py:_unresolved_env_vars`): the router's partition filter previously compared `os.environ.get(name) is None`, so a var present-but-empty survived the filter and its empty `api_key` was sent to the provider as-is — 401 / `api key not found` with no startup hint (the failure shape behind two owner machines silently running different pools). The falsy-get now matches `cli.doctor._unresolved_refs` and `cli._shared.precheck_api_keys`, which always treated `""` as absent: the empty-key tier is skipped at pool load with a warning naming the variable (never its value), and a role left with no usable tier raises `ModelPoolInitError` listing the names. Regression tests in `tests/test_router_fixes.py::TestEmptyEnvVarResolution`.

### Fixed

- **OL#276 — the mcp 2.x migration (#246) is now actually released**: the published 0.7.1 predates #246, so `omni-localizer==0.7.1` under `mcp>=2` fails at `import ol_mcp.tools` with `AttributeError: 'Server' object has no attribute 'list_tools'` (its METADATA still declares `mcp<2.0.0,>=1.0.0`, while main's `pyproject.toml` declares `mcp>=2.0.0,<3.0.0`). 0.7.2 ships #246 and the commits after it, letting OL coexist with `omni-pre-processor>=0.10` and `omni-re-formatter>=0.5`, both of which require `mcp>=2`.

## [0.7.1] — 2026-10-18

### Added

- **OL#79 — Cross-module MCP connection template** (`docs/MCP-CONNECTION-TEMPLATE.md`): comprehensive 22KB document with 7 sections — unified MCP server config for all 3 editors, pipeline decision tree (ASCII flowchart + decision table), full pipeline JSON templates with `${VARIABLE}` placeholders, per-stage error handling with retry strategies, W3C trace context propagation (`traceparent`), per-module path security checklist with env var reference, and common pitfalls table (10 items) + quick reference card covering all 34 tools across OPP/OL/ORF.

- **OL#92 — `ol init` config bootstrap wizard** (`src/cli/init.py`): interactive command generating `config/local.yaml` with the unified 3-provider LLM model pool (mimo-v2.5 via OpenCode Go, glm-4.7-flash via Zhipu, z-ai/glm-5.2 via NVIDIA NIM), auto-satisfying the ≥2-models-per-role schema constraint; writes only `${ENV_VAR}` references (never literal keys); `--config/-c`, `--preset`, `--non-interactive`, `--force` flags; prints the env vars to export and suggests `ol doctor`.

- **OL#92 — `ol doctor` config validator** (`src/cli/doctor.py`): 5-check model-pool checklist (config file exists, YAML parses, config loads, ≥2 models per translation/judging/restoration, all `${ENV_VAR}` refs resolve) with `[PASS]`/`[FAIL]` output; `--json` machine-readable mode; fails with exit 1 and a hint to run `ol init`; `hint_init_suggestion()` also emitted from translate-md/translate-xliff/batch when a broken config triggers a schema/basic error.

- **OL#58 — ships its own validation scenario library in `scenarios/`** (5 tier-2 `ol-translation` scenarios + `STANDARDS.md` + `_fixtures/`; `requires_env` = the 3 canonical real LLM provider keys, reports `unconfigured` without them), runnable from the Omni Suite root via `python scripts/validation/run_validation.py --repo ol --tier 2`.

- **OL#94 — model-pool config parity regression test** (`tests/test_model_pool_config_parity.py`): locks every `${VAR}` referenced by `config/default.yaml` to the OL `.env.example`, the in-repo scenario `requires_env` declarations, and (when the suite root is present) the suite OL-driving scenarios; asserts the `ol init` preset (`UNIFIED_POOL_PRESET` + `PRESET_ENV_VARS`) mirrors the canonical pool exactly.

- **`max_parallel_requests` — an enforced cap on concurrent in-flight requests per model** (`src/ol_config/schema.py`, wired in `src/ol_pool/router.py` alongside the existing `rpm` assignment): a provider whose ceiling is on *simultaneous* requests could not be defended against from config at all. `requests_per_minute` is the only limit OL exposed, and it is a **routing weight, not a cap** — E2E-83 deliberately removed `enforce_model_rate_limits` from the Router because the in-process token bucket rejected large requests the provider would have accepted and then left `translate()` sitting on 10/20/40 s backoffs. Both pool providers are concurrency-capped, which is exactly the shape `rpm` cannot address: AMD Radeon answers `429 model_concurrency_rate_limit_exceeded` naming a concurrency number, Zhipu answers `code 1305 该模型当前访问量过大`. The new field defaults to unset and is **omitted from `litellm_params` when unset** (an absent cap and a cap of 0 are different things, so no default is emitted); when set it becomes `litellm_params['max_parallel_requests']`, which LiteLLM 1.86.1 enforces with a per-deployment semaphore — no Router flag required. It shares the `updateLiteLLMParams` dict with `rpm`, so the two coexist. 12 tests in `tests/test_max_parallel_requests.py` cover the wiring, the opt-in contract, and schema validation; each wiring test was confirmed to fail against the un-wired code.

**Per-provider setting: AMD capped at 16, Zhipu deliberately uncapped.** The two providers 429 for different reasons, so they take opposite settings. AMD Radeon returns `model_concurrency_rate_limit_exceeded` naming a concurrency number — an **account-level** ceiling, which `max_parallel_requests: 16` can hold us under. Zhipu returns `code 1305 该模型当前访问量过大`, which its own rate-limit documentation classifies as **platform overload** ("模型在当前时段整体访问压力较高，平台触发了全局保护"), explicitly distinct from `1302` ("触发用户速率限制… 并发请求数已达到账户上限"). Against platform-side overload a client-side cap is inert — the bottleneck is not ours, so declaring one would only make OL slower. Zhipu's documented remedy for 1305 is a longer retry interval, which `translate()`'s 10/20/40 s backoff already provides. `test_canonical_pool_caps_only_the_account_limited_provider` locks the asymmetry so nobody later "corrects" Zhipu into a cap. TROUBLESHOOTING and ARCHITECTURE §3.2 now carry the 1302-vs-1305 table.

### Changed

- **OL#56 — `ol-mcp-server` console-scripts alias** (`pyproject.toml`): added `ol-mcp-server = "ol_mcp.server:main"` alongside the existing `ol-mcp` entry, matching the naming convention of OPP (`opp-mcp-server`) and ORF (`orf-mcp-server`) for uniform MCP server discovery.

- **OL#92 — Model-pool documentation sync**: `.env.example`, README BYOK example, and AGENTS.md env-var/CLI tables refreshed to the unified pool (mimo-v2.5 / glm-4.7-flash / z-ai/glm-5.2); `AGNES_API_KEY` removed as a documented provider.

- **OL#94 — user-facing model-pool surfaces reconciled to `config/default.yaml`**: `ol init` preset + env hints, OL/suite `.env.example`, `config/slim-test.yaml`, real-LLM gate/dummy-key fixtures, and OL docs (`AGENTS.md`, `README.md`, `AGENT_USAGE.md`, `docs/{ARCHITECTURE,API,TROUBLESHOOTING,real_llm_runbook}.md`) now describe the canonical Ark + Zhipu + NVIDIA pool (`ark-code-latest` / `glm-4.7-flash` / `minimaxai/minimax-m3`); retired mimo-v2.5 / z-ai/glm-5.2 / OpenCode Go / Agnes refs dropped. Parity is locked by the OL#94 regression test above.

- **OL#99 — Zhipu GLM promoted to priority 1 and the abandoned Ark channel removed**: the canonical pool is now the 2-provider `glm-4.7-flash` (p1) → `minimaxai/minimax-m3` (p2), across all four roles. The Volcengine Ark quota is exhausted in the operator's production line, so Ark at p1 meant every call first burned retry latency on a dead channel before falling back. Ark was first demoted to p3, but that was not sufficient: every keyed scenario declares `requires_env`, and the validation engine's env gate reports `unconfigured` when *any* listed var is missing — so with Zhipu + NVIDIA set and Ark unset, all 5 OL scenarios reported `unconfigured — missing env var(s): ARK_API_KEY` (0 passed, 5 unconfigured). Retaining a dead channel therefore cost a user with two working providers all validation coverage. The required env-var set is now `ZHIPU_API_KEY` / `NVIDIA_NIM_API_KEY`. Rotated together: `config/default.yaml`, `config/test_universal.yaml`, `config/slim-test.yaml`, the `ol init` preset (`src/cli/init.py`), the real-LLM cost-gate primary model, the OL#94 parity test's canonical var set, `.env.example`, `scenarios/*.yaml` `requires_env`, `real-llm-nightly.yml`, and OL docs.

- **AMD Radeon promoted to priority 1 — canonical pool is now 3 providers**: `DeepSeek-V4.1-Flash` (p1, `AMD_API_KEY`, `https://developer.amd.com.cn/radeon/api/v1`, `openai`-compatible) → `glm-4.7-flash` (p2, Zhipu) → `minimaxai/minimax-m3` (p3, NVIDIA NIM), across all four roles. Rotated together: `config/default.yaml`, `config/test_universal.yaml`, `config/slim-test.yaml`, the `ol init` preset (`src/cli/init.py`), the real-LLM cost-gate primary model (`DeepSeek-V4.1-Flash`), the OL#94 parity test's canonical var set, `.env.example`, all 5 `scenarios/*.yaml` `requires_env`, `real-llm-nightly.yml`, and OL docs (`AGENTS.md`, `README.md`, `AGENT_USAGE.md`, `scenarios/STANDARDS.md`, `docs/{ARCHITECTURE,API,TROUBLESHOOTING,real_llm_runbook}.md`, both `ol-localizer` SKILL.md copies). The required env-var set is now `AMD_API_KEY` / `ZHIPU_API_KEY` / `NVIDIA_NIM_API_KEY`. Caveat: AMD's upstream returned `504 call_upstream_timeout` on the first live probe (auth and model name both accepted), so real-LLM evidence stays pending provider recovery; `OL_REAL_LLM_RATES` must be extended with real `DeepSeek-V4.1-Flash` prices before the cost gate can price it.

- **OL#112 — core prompts moved out of code into a central prompt store** (`src/ol_pool/prompts/*.txt` + `src/ol_pool/prompts/__init__.py`, consumed by `src/ol_pool/router.py`): the translation system prompt, the translation user prompt, the judge system prompt and the judge user prompt were inline long strings in `router.py`. They decided translation quality and the scoring rubric, yet were not diffable in isolation, not versionable apart from functional commits, not unit-testable, and a copy pasted into a second module would drift with nobody noticing. Prompt text now lives one file per prompt under `src/ol_pool/prompts/`, loaded through `load_prompt()` / `render_prompt()` — **changing a prompt touches only a file under `prompts/`**. Templates use stdlib `string.Template` (`$name`) rather than `str.format`, because these prompts legitimately contain braces (`{{_OL_XTAG_*_}}`, the judge JSON schema) that `str.format` would treat as syntax. Rendering fails loud via `PromptRenderError` on a missing *or* undeclared variable, so a renamed placeholder can never silently leave a hole in a prompt. **Pure refactor: the rendered bytes are unchanged** — `tests/test_prompt_store.py` pins every default-case prompt to a SHA-256 digest captured from the pre-extraction code across 10 language-pair / glossary / TM combinations, and additionally asserts each prompt is defined in exactly one place under `src/`. Packaging updated so the `.txt` files survive a real install (`pyproject.toml` `package-data` now includes `"*.txt"`; `MANIFEST.in` ships `src/ol_pool/prompts`).

- **CLI env gates are now OR, not AND — one provider key is enough** (`src/cli/_shared.py:precheck_api_keys`, `src/cli/doctor.py:env_vars_resolve`): `ol translate-md` / `ol translate-xliff` previously required **every** `${VAR}` referenced in the config to be set, so a user holding exactly one of the two provider keys (`AMD_API_KEY` or `ZHIPU_API_KEY`) could not run OL at all — the CLI exited with `Error: required API key(s) not set in environment: …`. That contradicted OL's documented BYOK contract ("Only set env vars for providers you use"), so this is a bug fix in the user's favour, not a new feature. At least one provider key now passes the pre-check; zero keys still fail closed, and the error distinguishes "no provider key is configured at all" from "keys are configured but none is referenced by this pool" (e.g. `OPENAI_API_KEY` exported while the pool expects `AMD_API_KEY` / `ZHIPU_API_KEY`). `ol doctor`'s env check now mirrors the router's real per-role rule — the pool is usable when every role has at least one usable model — instead of "every referenced var is set". Also documented: `OMNI_RUN_REAL_LLM` (previously only in `docs/real_llm_runbook.md`) is now in the env-var tables (`AGENTS.md`, `README.md`, `AGENT_USAGE.md`, both `ol-localizer` SKILL.md copies) with its actual meaning — it **skips the API-key pre-check**, it does not enable real LLM calls — because the name reads as the opposite.

- **Dead provider removed — the canonical LLM pool shrinks from 3 providers to 2** (`config/default.yaml` and every pool surface): a live probe on 2026-09-28 returned **HTTP 410 Gone** for `minimaxai/minimax-m3` (NVIDIA NIM) — *"reached its end of life on 2026-09-09"*. It was the lowest-priority (p3) fallback in all four roles (`translation` / `judging` / `restoration` / `profiling`), so every role's last-resort route pointed at a channel that could only fail. Rather than substitute an unverified third provider — an unverified fallback fails silently and invisibly, whereas a dead one at least announces itself — the pool is now the 2 remaining providers: `DeepSeek-V4.1-Flash` (p1, AMD Radeon, `AMD_API_KEY`, `https://developer.amd.com.cn/radeon/api/v1`) → `glm-4.7-flash` (p2, Zhipu BigModel, `ZHIPU_API_KEY`, `https://open.bigmodel.cn/api/paas/v4`). `NVIDIA_NIM_API_KEY` and `minimaxai/minimax-m3` no longer appear anywhere in the pool; the pool now reads only `AMD_API_KEY` / `ZHIPU_API_KEY`. Rotated together: `config/default.yaml`, `config/test_universal.yaml`, `config/slim-test.yaml`, the `ol init` preset (`src/cli/init.py`), the OL#94 parity test's canonical var set, `.env.example`, `scenarios/*.yaml` `requires_env`, `real-llm-nightly.yml`, and OL docs (`AGENTS.md`, `README.md`, `AGENT_USAGE.md`, `scenarios/STANDARDS.md`, `docs/{ARCHITECTURE,API,TROUBLESHOOTING,real_llm_runbook}.md`, both `ol-localizer` SKILL.md copies). The `nvapi-` hardcoded-key detector in `src/ol_config/loader.py` is deliberately retained: a user may still paste an NVIDIA key into a gitignored local config, and that check must still catch it.

### Fixed

- **OL#78 — Suite AGENTS.md tool count stale** (`AGENTS.md`): updated from 8→21 in the OL AGENTS.md header, suite AGENTS.md version table, per-module cheat sheet, and MCP server description.

- **Issue #133 — `ol translate-md` now surfaces untranslated unit counts on stdout and fails when nothing was translated** (`src/cli/translate_md.py`): the human summary line gained an `[untranslated: a/b]` suffix, so a caller reading only stdout can tell how many trans-units came back as source fallback (LLM call failed or was rate-limited) rather than only seeing `Translated: …`. When **all** units were untranslated (`a == b > 0` — nothing was actually translated) the command now exits with a pipeline error; previously that case printed the same success line and exited `0`. Partial degradation still exits `0`, so `--fail-on-untranslated` keeps its "any untranslated is fatal" semantics unchanged. Locked by `tests/test_e2e_133_untranslated_visible.py`.

- **Issue #132 — `ol translate-md` no longer caches untranslated output, and treats a poisoned cache entry as a miss** (`src/cli/translate_md.py`): the content-addressed cache key mixes input + config + behavioural flags but not *whether the translation succeeded*, so a run whose LLM calls failed (or were rate-limited) wrote its source-fallback output under the same key a successful run would use. The next run of the same input then reported `Translated (cached)` and exited `0` while serving the untranslated source — `--no-cache` was the only way to get a real translation. Two guards close this: (1) when any unit came back untranslated the run skips the cache write (before every exit path, so a degraded run can never poison the cache; exit-code semantics are unchanged), and (2) a cache hit whose frontmatter records `untranslated_units > 0` is degraded to a miss and re-translated, so entries already written by an older build stop being reused. Fully-translated runs still write and hit the cache; `--no-cache` is untouched. Locked by `tests/test_e2e_132_poisoned_cache.py`.

- **Issue #135 — the `ol translate-md` cache key now includes the LLM mode, so fake-mode artifacts can never be served to a real run** (`src/cli/cache.py`): a run under the `OMNI_TEST_FAKE_LLM=1` test seam writes fake (non-translated) output into the shared content-addressed cache (`~/.omni_cache/ol/<sha256>.md`). The key mixed input + config + behavioural flags but not *which LLM mode* produced the artifact, so a later **real** run of the same input computed the SAME key, hit the fake entry, printed `Translated (cached)`, never called the model, and shipped the untranslated source. The #132 guard cannot catch this: it keys off `untranslated_units > 0`, and a fake artifact need not carry that field. `_cache_key` now mixes `fake`/`real` (derived from `OMNI_TEST_FAKE_LLM`, read at call-time like `_cache_root`) into the digest, so fake and real runs can never hit each other's entries. No migration: entries written by an older build are simply orphaned and re-translated. The #132 behaviour (never write / treat as miss when `untranslated_units > 0`) and `--no-cache` semantics are unchanged. Locked by `tests/test_e2e_135_cache_llm_mode.py`.

- **OL#57 + OL#71 — `ol translate-md` shipped untranslated source as a successful translation, invisibly.** When a trans-unit's LLM call failed (provider 429/5xx, exhausted retry budget, empty output), OL degraded gracefully by emitting the unit's **source** text and exited `0`. Nothing distinguished that from a real translation. Proven live by the suite's own human-quality bar: the 2026-10-12 scheduled run failed `pipeline-docx-md-docx` (CJK **8.46%**) and `pipeline-docx-md-epub` (**5.45%**) against `STANDARDS.md#cjk-density` (<5%), with the first paragraph reproduced verbatim in the output — carrying ASCII punctuation, which proved OL's punctuation normaliser had run over text that was never translated.

  The safety net that should have caught it was structurally blind. Gate 5 `check_source_copy` is a **per-unit** equality check, but the MD CLI called `run_quality_gates` **once per document** (`translate_md.py`), so for any partially-fallen-back document source and target necessarily differed and the gate returned `[]`. Demonstrated both directions: `check_source_copy(unit_src, unit_tgt)` → `['OL_WARN: SOURCE_COPY — …']`, `check_source_copy(full_src, full_tgt)` → `[]`. The XLIFF path already did it correctly, per unit.

  Detection is now **per unit**, comparing each unit's own output against its own source through the canonical Gate 5 comparator, which catches every fallback path — the exception handler, the whitespace-only-output path, both sequential `except` branches, and retry-manager exhaustion — with one check instead of instrumenting five sites. The degradation is retained (content is delivered, not dropped) but is no longer silent: `--json` gains `untranslated_units`, the output frontmatter gains `untranslated_units`, and one `OL_WARN: UNTRANSLATED_UNITS — N of M unit(s) …` line is appended. New opt-in `--fail-on-untranslated` exits `1` for callers that cannot accept a degraded result; the default exit code is unchanged so no existing caller breaks.

  OL#71's earlier fix for this (commit `c9a5818`, a module-level failure flag consulted by the CLI handlers) was deleted wholesale by `12679b1` — *`wip(ol): July uncommitted refactor`*, an unrelated working-tree commit — and the issue stayed closed for three months. This fix deliberately does not use module-level mutable state; `tests/test_md_untranslated_unit_reporting.py` pins the behaviour so a future refactor cannot silently drop it again.

- **Docs and a comment claimed `requests_per_minute` was hard-enforced; it has not been since E5E-83** (`docs/ARCHITECTURE.md` §3.2, `docs/TROUBLESHOOTING.md`, `docs/API.md`, `AGENTS.md`, and the `Router(...)` comment in `src/ol_pool/router.py`): ARCHITECTURE said the field is "enforced by `enforce_model_rate_limits`... raises `litellm.RateLimitError` immediately rather than waiting on a provider 429 + backoff" — describing precisely the mechanism E2E-83 deleted. `router.py` simultaneously asserted "Per-model RPM is still enforced via each model's `litellm_params['rpm']` entry", contradicting `schema.py`'s own description two files away. The practical cost of the stale text was concrete: the only tuning knob on offer led straight to the wrong fix for a concurrency 429, which is what the 2026-10-06..11 e2e-test-suite nightlies kept hitting. ARCHITECTURE §3.2 now separates the two ceilings and names the error each provider actually returns; TROUBLESHOOTING's rate-limit section now branches on which limit you are hitting and which field answers it.

- **Three permanently-red tests asserted retired providers against a gitignored file** (`tests/test_round5_e2e.py`): `test_local_yaml_nvidia_models_have_rpm_40`, `test_local_yaml_opencode_go_models_have_rpm_40` and `test_local_yaml_judge_models_have_rpm_40` required NVIDIA to carry `rpm=40` and OPENCODE_GO a low rpm, read from `config/local.yaml` — which `.gitignore` excludes. They sat under a class-level `skipif(not local.yaml.exists())`, so CI skipped them and only a maintainer's machine ran them, where they failed: NVIDIA NIM returns HTTP 410 (CHANGELOG) and OPENCODE_GO no longer appears anywhere in the product. Nothing real was buried with them — the hard-rpm mechanism they policed was removed by E2E-83 on purpose. The two survivors were also mis-scoped: `test_default_yaml_has_max_xliff_5` was named for `default.yaml` but loaded `_LOCAL_YAML_PATH`, so a check on a **tracked** file never ran in CI; and `test_modelpool_rpm_per_deployment` ended in a provider-keyed NVIDIA block. They now live in `TestCanonicalPool`, which has no skipif and so runs in CI (verified by removing `local.yaml`: 4 passed + 1 skipped, versus 6 skipped before), `test_default_yaml_has_max_xliff_5` reads the file it is named after, and the rpm test asserts the FIX-#7 wiring provider-agnostically — every deployment carries rpm in `litellm_params` and never at top level, and every value matches its configured model.

- **XLIFF pipeline: a failed trans-unit silently received the previous unit's translation** (`src/cli/translate_xliff.py`, Phase 5 result assembly): the loop over units has three branches — `TRANSLATION_FAILED`, `LQA_SKIPPED`, happy path — but only the happy path assigned `final_translation`, while the repair stage below the branch chain reads `final_translation` for **every** unit (`restore_tags(final_translation, …)` and `repaired = final_translation`). The two failure branches assigned a *different* local, `translated`, which is never read anywhere in that loop. Two consequences, both reproduced RED before this fix: (1) if the **first** unit failed, `final_translation` was never bound at all and the repair stage raised `UnboundLocalError: cannot access local variable 'final_translation'`, killing the whole pipeline instead of degrading per-unit — this is the `Pipeline error: cannot access local variable 'final_translation'` that failed `pipeline-pptx-md-pptx` in all six scheduled e2e-test-suite nightlies 2026-10-06..11; (2) if a **later** unit failed, `final_translation` still held the *previous* unit's text, so the failed unit silently received a sibling's translation — no exception raised, wrong text written into the output XLIFF. (2) is the more dangerous one and it fires on the `LQA_SKIPPED` branch, i.e. whenever the judge call fails while the translation call succeeded, which is routine under real-LLM rate limits. Both failure branches now bind `final_translation`; the dead `translated` local is gone. Locked by 3 regressions in `tests/test_xliff_failed_unit_translation_binding.py` (each confirmed to fail against the pre-fix code): all-units-fail degrades to `transport_error` instead of raising, a failed unit falls back to its **own** source text rather than a sibling's, and an `LQA_SKIPPED` unit keeps its own translation. Full OL suite: 1731 passed, 0 failed attributable to this change.

- **OL path denials now name the branch that rejected the path** (`src/ol_mcp/path_denials.py`, consumed by all 20 `validate_path` call sites; taxonomy owned by `security.py:ValidationResult.reason`): `PathValidator.validate_path` has 13 distinct rejection branches, but every caller discarded *which* branch fired and re-emitted one frozen sentence — "Path is not within the allowed directories." So "your file does not exist" was indistinguishable from "that directory is not allowlisted". The ambiguity already caused a real misdiagnosis: a maintainer filed an issue about a missing `OL_MCP_ALLOWED_DIRS` env var when the allowlist was in fact fine and the file simply had not been created (e2e-test-suite#109, then again in the `ol-path-denied` regression scenario). Two changes: (1) reasons **1-9** (allowlist containment, traversal, system dir, symlink, extension rules) keep the byte-identical `OL_PATH_DENIED` code — clients switch on that string — but now carry a message naming the branch, so an agent can tell a traversal from a system-dir hit from a blacklisted extension; (2) reasons **10-13** (missing, not-a-file, over the size cap, unreadable) are **not policy denials** — the path cleared every gate and then failed on the filesystem — so they get the new code **`FILE_NOT_FOUND`** rather than telling the agent to widen an allowlist that was already correct. That name matches what `translate_file` already returns for a missing user-supplied input and what the sibling `omni_mcp.orchestrator` uses, so an agent sees one code for "your file is not there" whichever layer noticed; it is deliberately distinct from `_ERROR_CODE_MAP`'s exception-derived `OL_FILE_NOT_FOUND`. Registered in both `RECOVERY_HINTS` and `DECLARED_ERROR_CODES` with a `fix_input` hint, so it does not join the set of codes that silently fall back to `report_bug`. Canonical messages are static strings: reasons whose `ValidationResult.error` embeds `str(e)` from `OSError`/`ValueError` (`invalid_format`, `unresolvable`, `stat_failed`) and the allowlist enumeration in `outside_allowed` are **not** interpolated into agent-visible payloads, so mount points, usernames and errno strings cannot leak. `ValidationResult.error` itself is unchanged — it stays the human diagnostic and the cross-repo parity test pins its wording drift deliberately. Locked by `tests/test_path_denial_taxonomy.py`: an AST guard asserting every `validate_path` call in `src/ol_mcp/*.py` has its result checked and routed through `denial_for`, and that no module outside `path_denials`/`_errors` may reference the containment-message constant (this second assertion is the one that generalises — it catches the bug class, not the bug); a totality test asserting `_REASON_MAP` covers exactly the reasons `security.py` emits, extracted from `security.py`'s own AST rather than a hand-copied list, with `denial_for` raising `KeyError` on an unmapped reason so a new validator branch cannot ship without a taxonomy row; and message-hygiene tests. The AST guard is wired into `.pre-commit-config.yaml` as a `repo: local` hook. **Known cost:** four reasons still carry the frozen containment sentence — `outside_allowed`, `traversal`, `symlink_escape`, and `extension_not_allowed`. The fourth is forced by shipped evidence: `scenarios/agent-surface/tool-ol-generate_report.yaml` asserts the literal containment message for `output_dir="/tmp/omni-agent-surface"`, and that path is in fact denied by the *extension* whitelist (a suffixless directory hits the extension check before the existence and is-a-file checks), not by containment. Correcting the scenario's pin to the true branch was preferred over silently breaking it, so `generate_report` keeps reporting a containment message for an extension-policy denial — the remaining instance of the original masking, and the follow-up to land when that scenario is allowed to move.

- **Gate 5 `source_copy` no longer goes blind behind frontmatter and punctuation rewriting** (`src/ol_lqa/quality_gates.py:check_source_copy`): the gate compared `source.strip() == target.strip()`, but by the time it runs on the CLI path the target has already been altered twice — a YAML frontmatter block is prepended (**on by default**; `--no-frontmatter` opts out) and punctuation post-processing mutates the very string that is passed in as the target, so `Hello, world.` arrives as `Hello， world。`. In the real 2026-09-28 run the only warning emitted was `LENGTH_RATIO`: `SOURCE_COPY` was **silent on a paragraph the LLM never translated**. Both sides are now reduced to a canonical form before comparison — a leading frontmatter block is dropped, and full-width punctuation is folded to ASCII. Two details are load-bearing: frontmatter is stripped from **both** sides (the MD channel only prepends when the source has none, so stripping only the target would compare a stripped target against an unstripped source and never fire), and folding runs **zh→en only** (the English→Chinese table covers 8 characters and no quotes, so it is not an identity and normalizing that way would be unsafe). Frontmatter *emission* is unchanged — only the comparison input. Gate ordering is deliberately unchanged: `check_locale_conventions` digit-grouping regexes consume `,` and `.`, so normalizing before gating would have silently altered locale detection. Verified with 11 new tests in `tests/test_quality_gates.py::TestCheckSourceCopy`: 3 true positives (confirmed to **fail** against the pre-fix gate) plus 8 anti-false-positive cases (confirmed green in **both** states, so the looser comparison did not make the gate fire on genuine translations); full OL suite 1557 → 1568 passed, 0 failed.

### Removed

- **`block_on_source_script_fragment` is no longer set to `true` in `config/default.yaml`, and `ol init` no longer writes it.** The flag makes Gate 6 (`SOURCE_SCRIPT_FRAGMENT`) raise `OLQualityGateBlockedError` on the XLIFF path instead of only warning — a behaviour change shipped to every user by default, while being **inert on the MD path**, which never passed the kwarg. Two paths, one config, different meanings.

  It should not be on by default because Gate 6 fires on a **single** residual CJK character (zero threshold), while this project's own citable bar deliberately tolerates more: `scenarios/STANDARDS.md#cjk-density` specifies a ratio `< 0.05` and states outright that *"up to 5% is tolerated for brand names and proper nouns that legitimately preserve source characters."* Blocking on the stricter of the two would reject documents that pass the documented standard — an 800-word English translation with one brand name left in Chinese (0.5%) would fail outright.

  Gate 6 is **not** disabled by this: `source_script_check: true` remains, so every residual CJK codepoint is still reported as an `OL_WARN: SOURCE_SCRIPT_FRAGMENT` note (verified: 28 warnings on the untranslated fixture). Only the hard block is removed. Set the flag back to `true` explicitly to restore blocking — `run_quality_gates` still honours it. For strictness prefer `ol translate-md --fail-on-untranslated`, which keys off a per-unit whole-text comparison rather than a single-character match.

  Previously the only evidence of the conflict was indirect: `tests/test_e2e_path_xliff_cli.py` had to switch from the 海尔 zh→en fixture to the English Meridian fixture because a FAKE_LLM-echoed Chinese source was *correctly blocked*, i.e. the test worked around the gate rather than the gate being correct. That docstring is updated.

## [0.7.0] — 2026-07-08

### Added

- **OL#56 — Configurable post-translation quality gates** (`src/ol_lqa/quality_gates.py`): 8 gate functions (inline tag counts, terminology consistency, length ratio, locale conventions, source copy detection, source script fragment detection, protocol artifact detection, full glossary term audit), `QualityGateConfig` schema, wired into CLI `translate-md`/`translate-xliff`/`batch` and MCP `translate_md_text`/`translate_xliff`; warnings emitted as HTML comments (MD) or `<note from="OL">` elements (XLIFF); env vars `OL_LENGTH_RATIO_MIN`, `OL_LENGTH_RATIO_MAX`, `OL_TARGET_LOCALE`.

- **Issue #44 §1 Glossary coverage report** (`src/ol_terminology/coverage.py`): new `format_coverage_report()` and `compute_coverage_stats()` (returns `CoverageStats` dataclass) post-translation statistics. Wraps the existing `verify_translation()` to produce a human-readable report: total terms, matched in source, unmatched, and match-type breakdown (Exact / Fuzzy >80% / Case-normalized). When `--coverage-threshold` is set and matched% falls below it, a `⚠ WARNING:` prefix is added. Accepts both legacy `dict[str, dict]` and the new `Glossary` dataclass. CLI: `--report-coverage` and `--coverage-threshold <0-100>` on both `ol translate-md` and `ol translate-xliff`. Non-blocking; informational only. No LLM, no network.

- **Issue #44 §2 Polish grammar instructions** (`src/ol_xliff/polish.py:_build_polish_prompt`): extended the polish consistency-check prompt with 4 new rule categories — SPELLING (e.g. 'Carrierr' → 'Carrier'), GRAMMAR (subject-verb agreement, articles, prepositions, tense), NON-STANDARD EXPRESSION (calques like 'revenue balance' → 'break-even'), and REDUNDANCY (e.g. 'always been continuously' → 'been continuously'). Also added an explicit "preserve original style and terminology" instruction to prevent over-rewriting. Backward-compatible: existing `--polish` callers see the new rules in addition to the previous 4 (term inconsistency, missing conjunction, format, quote).

- **Issue #44 §3 Cultural transformation rule** (`src/ol_terminology/rag_injector.py:build_translate_prompt`): new RULE in the translation prompt instructing the LLM to recognize culture-bound idioms and metaphors (e.g. 与狼共舞, 马到成功, 画蛇添足) and rewrite them as culturally-equivalent expressions in the target language rather than literal-translating. Examples given inline (与狼共舞 → "competing with industry giants"). The rule preserves factual content; only the metaphorical part is transformed. Applies to all language pairs where the source contains culture-bound expressions; no source-language check needed.

- **Terminology Verifier** (`src/ol_terminology/verifier.py`): pure-logic post-translation terminology checker. Compares source/target text against a verified glossary and reports `verified` / `mismatches` / `absent` / `inconsistencies` / `low_confidence`. Accepts both legacy `dict[str, dict]` and the new `Glossary` dataclass. No LLM, no network — designed for Agent-layer upstream web search + downstream lightweight check. Exposed via `ol verify-terms` CLI and `verify_terms` MCP tool.

- **T1.0 §2 Proper-noun preservation rule** in `build_translate_prompt()`: the LLM is now instructed to keep unknown proper nouns (company, product, brand, person names) in their original pinyin/Chinese characters rather than guessing an English translation.

- **T2.x §1 StyleGuide injection into translation pipeline**: `--styleguide`/`--no-styleguide` CLI flags on `ol translate-xliff`; `styleguide_path` field on MCP `TranslateXliffInput`. Loads StyleGuide JSON (output of `ol profile-doc`) and threads it through the XLIFF translation pipeline (CLI + MCP, both pipelined and concurrent paths). Cache key now includes `styleguide` and `no_styleguide` to prevent stale outputs.

- **T2.2 `ModelPool.translate(..., system_message_override=None)`** new optional parameter: replaces the default translator system message with a custom one. Used by the Polish pass to avoid role conflict with the "consistency checker" prompt.

- **T3.0 §3 `--polish` post-translation consistency pass**: new `ol_xliff/polish.py` module with `_build_polish_prompt`, `_parse_polish_response` (2-pass regex + fallback heuristic), and `polish_translated_units`. Runs a single LLM call across all translated units to fix cross-unit inconsistencies (terminology, missing conjunctions, format, quote style). CLI flag `--polish` on `ol translate-xliff`; `polish` field on MCP `TranslateXliffInput`. Budget guard at 50K chars; pool's `system_message_override` is used to switch LLM role.

- **T4.0 §4 爱上海尔 glossary fixture** at `tests/fixtures/glossary_爱上海尔.json`: 6 terms (开利→Carrier, 三翼鸟→Sanyiniao, 滚筒洗衣机→drum washing machine, 波轮洗衣机→pulsator washing machine, 朗境→Lanjing, 海尔朗境 X11→Haier Lanjing X11).

### Changed

- **T5.1 Version bumped to 0.7.0** (was 0.6.0). Three new P1 features (Issue #44 §1-§3) are backward compatible — all existing CLI flags, MCP fields, and Python APIs work unchanged.

- **T5.0 Version bumped to 0.6.0** (was 0.5.9). All changes backward compatible.

- **T2.5 Cache key derivation** now includes `styleguide`, `no_styleguide`, and `polish` for accurate cache invalidation.

- **T1.0 `rag_injector.py:72`** instruction text now includes the proper-noun preservation rule.

- **Document Profiler** (`src/ol_style/`): new `ol_style/` module providing `StyleGuide` dataclass, `ProfileCache` (file-hash based), and `profile_document()` async function. Analyzes a document's writing style via the new `profiling` LLM role and emits a structured `StyleGuide` (tone, register, target_audience, key_conventions, vocabulary, avoid, summary). Exposed via `ol profile-doc` CLI and `profile_doc` MCP tool. Profile results are cached by content hash for reuse across runs.

- **Issue #29 — YAKE is the primary term extractor**: KeyBERT removed entirely from `ol_terminology.extractor`. YAKE is now the sole extractor (was the fallback). Removes `keybert` and `transformers` from `[ml]` optional dependencies. The `sentence-transformers` dep stays (used by `ol_tm/service.py` for TM semantic search). Also fixes a previously-undetected bug: CLI/MCP `extract-terms` were sorting with `reverse=True`, which selected LEAST relevant terms under YAKE (lower = more relevant). Now sorts with `reverse=False`.

### Fixed

- **OL#99 — one unset provider key no longer disables the whole model pool** (`src/ol_pool/router.py`): `_build_model_list` resolved every model's `${VAR}` inside `__init__`, so a missing priority-1 key raised out of the `Router` call and `ModelPoolInitError` took every role down — a user holding two working providers could not use OL at all, contradicting the documented two-layer env contract. `partition_usable_models()` now skips unresolvable models with one WARNING naming the provider/model/variable, and both `_build_model_list` and `_build_fallbacks` consume the same filtered mapping (a fallback can no longer name a model the Router never received). Fail-closed is preserved where it matters: a role that loses *every* model still raises, and the message now names the role and the variables instead of only the variable. Locked by `tests/test_ol99_pool_env_fallback.py` (6 cases, verified RED against the pre-fix router).

- **OL#53 — Polish pass guards against source-language residual revert** (`src/ol_xliff/polish.py`): In zh→en direction, skips corrections that would restore source-language text, preventing the polish pass from reverting translated content back to the source.

- **OL#54 — Truncation detection extended to `finish_reason=stop`** (`src/ol_pool/router.py`, `src/ol_lqa/judge.py`): Three heuristics (trailing ellipsis, non-terminal punctuation on long inputs, `completion_tokens >= 90%` of `max_tokens`). `judge()` and `profile()` now fail-closed on `finish_reason=length`.

- **OL#55 — XLIFF Level 1 repair normalizes raw XML tags back to placeholders** (`src/ol_xliff/repair/level1.py`): Raw LLM-emitted `<x/>`, `<bx/>`, `<ex/>` tags are normalized to placeholders; Level 4 safe fallback avoids duplicating bx/ex halves already restored by Level 3.

- **Issue #31 — `extract-terms` produced noise on Chinese/Japanese docs**: Added a CJK-based post-processing filter in `ol_terminology.extractor.extract_terms()` that drops non-CJK terms when the input text contains CJK (Chinese `\u4e00-\u9fff` or Japanese kana `\u3040-\u309f\u30a0-\u30ff`). Pure English input is unaffected (regression guard). Also rejects single-character noise regardless of CJK content. Filtered out ~50% English noise on mixed-language docs (e.g., "API", "Gateway", "Service Mesh" in Chinese docs).

- **Issue #32 — ModelPool silently entered test mode**: `ModelPool.__init__` now raises `ModelPoolInitError` (subclass of `RuntimeError`) when LLM Router initialization fails (e.g., missing API key env vars), instead of silently setting `_test_mode=True` and returning placeholder translations. The original exception is preserved via `__cause__`. The CLI commands that use `OMNI_TEST_FAKE_LLM=1` (`translate-md`, `translate-xliff`, `judge-text`, `batch`, `profile-doc`) now print a one-time stderr warning to clarify that output is fake (not real translation). The warning fires once per process via a module-level guard.

- **Issue #30 — `ol judge-text` returned score=0 for all evaluations**: `ModelPool.__init__` now detects `OMNI_TEST_FAKE_LLM=1` and short-circuits to using `_FakeModelPool`, so `judge()` returns realistic 9.0 scores instead of the `{"score": 0, "reason": "placeholder"}` placeholder. `_FakeModelPool.judge()` output shape aligned with the LLM response contract (0-10 scale, includes `format_errors` and `format_preservation`). `JudgeService._remap_llm_fields()` now passes through `terminology_consistency` and `format_preservation` (previously dropped), which also fixes the pre-existing `test_judge_without_glossary_still_works` failure.

- **`profiling` LLM role** (`src/ol_config/schema.py`, `src/ol_pool/router.py`, `config/default.yaml`): added a new optional 4th LLM role. `LLMModelRole.PROFILING` is an enum value; `LLMPoolConfig.profiling` is a `list[LLMModelConfig] = []` field; `ModelPool._breakers` / `_build_model_list` / `_build_fallbacks` all include the new role. The `>= 2` models-per-role validator still applies to `translation`/`judging`/`restoration` only; `profiling` is optional and may have 0 or N models. Default config gets a `profiling:` section with one `glm-4-flash` entry.

- **`style_guide` parameter in `build_translate_prompt()`** (`src/ol_terminology/rag_injector.py`): optional `style_guide: str | None = None` parameter. When provided and non-empty, injects a `[Style Guide]` section between the glossary terms and the source text. Backward-compatible — existing callers without `style_guide` produce identical output.

- **`_FakeModelPool.profile()` test seam** (`src/ol_pool/fake.py`): added `async def profile(content, source_lang, **kwargs) -> dict` returning a deterministic StyleGuide-shaped dict. Enables hermetic tests via `OMNI_TEST_FAKE_LLM=1`.

- **New CLI subcommands** (`src/cli/verify_terms.py`, `src/cli/profile_doc.py`): `ol verify-terms --source S --target T [--glossary G] [--output O] [--confidence-threshold 0.7]` and `ol profile-doc INPUT [-o O] [--source-lang en] [--config C] [--cache-dir DIR]`.

- **New MCP tools** (`src/ol_mcp/verify_terms.py`, `src/ol_mcp/profile_doc.py`): `verify_terms` and `profile_doc` registered in `TOOL_REGISTRY` with `VerifyTermsInput` and `ProfileDocInput` Pydantic models. MCP tool count increased from 18 to 20.

### Changed

- **`fix(pyproject.toml)`: pin `sentence-transformers` upper bound** — was `>=3.0.0`, now `>=3.0.0,<4.0.0`. Prevents accidental major-version breakage (sentence-transformers 4.x will likely have breaking API changes). The Python 3.13 `import transformers` hang documented earlier still applies; see `README.md` § "Python 3.13 note" for workarounds.

### Fixed

- **Replace stale provider env vars** (`.env.example`, `AGENT_USAGE.md`, `real_llm_runbook.md`, `README.md`, `config/test_universal.yaml`): replaced 4 stale provider env vars (`MINIMAX`/`BAIDU`/`OPENAI`/`ANTHROPIC`) with current 5 (`ZHIPU`/`AGNES`/`NVIDIA_NIM`/`OPENCODE_GO`). All documentation and config references now reflect the active provider lineup.

- **Clarify two-layer env var behavior** (`AGENTS.md`, `README.md`): documented the dual-layer design — `schema.py` emits a `logging.warning()` at startup for unset env vars (non-blocking), while `router.py` raises `ValueError` when a model with missing credentials is actually invoked. Replaces the previously ambiguous "warning, not error" phrasing.

- **normalize() now protects emails, URLs, IPs, and version numbers** (`src/ol_post/punctuation.py`): added regex-based pattern protection (`_PROTECTED_RE`) that splits text on email/URL/IP/version patterns, translates only the gaps, and restores the protected spans. Previously, the period → Chinese period translation silently corrupted:
  - `alice@example.com` → `alice@example。com`
  - `https://example.com/path` → `https：//example。com/path`
  - `192.168.1.1` → `192。168。1。1`
  - `v1.2.3` → `v1。2。3`

- **ARCHITECTURE.md self-referential link** (`docs/ARCHITECTURE.md`): fixed `../docs/ARCHITECTURE.md` → `../../docs/ARCHITECTURE.md` (was resolving to itself, now correctly points to suite-level).

### Added

- **ARCHITECTURE.md cross-reference and openai-compat endpoint comments** (`ARCHITECTURE.md`, `config/default.yaml`): added cross-reference to suite-level `ARCHITECTURE.md` in the OL architecture doc. Added "openai-compat endpoint" comments for non-OpenAI providers (Zhipu, Agnes, NVIDIA NIM, Moonshot Kimi) in the default config to clarify that these providers use OpenAI-compatible APIs despite not being OpenAI.

- **Replace BAIDU model entries in test configs** (`config/test_universal.yaml`, `config/slim-test.yaml`): replaced `BAIDU` model entries (which had `account_overdue` errors) with current working providers (`glm-4-flash`, `agnes-2.0-flash`). Test configs now use functional credentials for CI/test reliability.

### Fixed

- **OL#10 — XLIFF target contains unescaped HTML from shield map** (`src/ol_buses/xliff_bus.py:write_target_back`). The function called `_escape_xml_entities()` BEFORE `restore_tags()`, so HTML content restored from the shield map (e.g. `<code>foo</code>`) was written into the `<target>` element as raw HTML — producing invalid XLIFF. Fixed by restoring first, then escaping with a new `_escape_xml_entities_preserving_xliff_tags()` helper that entity-escapes user-visible content while preserving XLIFF structural inline tags (`<x/>`, `<bx/>`, `<ex/>`) as valid XML.

## [0.5.3] - 2026-06-XX

### Unknown

- Version bumped in `pyproject.toml` to `0.5.3` but release notes were not retroactively written.

## [0.5.4] - 2026-06-XX

### Unknown

- Version bumped in `pyproject.toml` to `0.5.4` but release notes were not retroactively written.

## [0.5.5] - 2026-06-XX

### Unknown

- Version bumped in `pyproject.toml` to `0.5.5` but release notes were not retroactively written.

## [0.5.6] - 2026-06-XX

### Unknown

- Version bumped in `pyproject.toml` to `0.5.6` but release notes were not retroactively written.

## [0.5.7] - 2026-06-XX

### Unknown

- Version bumped in `pyproject.toml` to `0.5.7` but release notes were not retroactively written.

## [0.5.8] - 2026-06-XX

### Unknown

- Version bumped in `pyproject.toml` to `0.5.8` but release notes were not retroactively written.

## [0.5.9] - 2026-06-XX

### Unknown

- Version bumped in `pyproject.toml` to `0.5.9` but release notes were not retroactively written.

## [0.5.2] - 2026-06-25

### Fixed

- **OL#8 — Cache key and TM search were not language-pair aware** (Hermes audit). Four related issues, all causing silent cross-language data corruption:
  1. **CLI output file cache** (`src/ol_cli.py:_cache_key`): the hash did not include `src_lang`/`tgt_lang`, so translating the same input to two different target languages would return the first language's cached output for the second call. Fixed by adding `src_lang`/`tgt_lang` parameters to `_cache_key`/`_check_cache`/`_write_cache` and threading them through both call sites.
  2. **LLM prompt cache** (`src/ol_pool/router.py:_make_cache_key`): the hash relied on the prompt text embedding the language pair (hidden coupling). Refactored to make `source_lang`/`target_lang` explicit key dimensions, removing the implicit dependency. Fixes the same anti-pattern in both translate and judge paths.
  3. **TM search language filter** (`src/ol_tm/service.py:search`): the method signature was `search(source_text, threshold)` with NO language filter, so a TM containing both en→zh and en→fr entries would return matches from BOTH language pairs for any English query. This would silently inject French TM matches into a Chinese translation prompt. Fixed by making `src_lang`/`tgt_lang` required parameters and filtering entries before similarity computation. Updated all callers (`ol_batch/processor.py`, `ol_mcp/tools.py`, tests).
  4. **Glossary language awareness** (`src/ol_terminology/glossary_class.py`): the `Glossary` dataclass had no language metadata, so a Chinese glossary could be silently injected into a French translation. Added optional `target_lang` field (extracted from JSON/YAML top-level if present), `for_target()` validator method, and a CLI-side warning when the loaded glossary's target_lang doesn't match the requested translation target.

- **Cross-language regression test** (`tests/test_ol_cache_cross_language.py`): new test class `TestCrossLanguageNoCacheCollision` covers the file cache, prompt cache, and TM cache paths. Locks in the new contract that translating the same input to two different target languages must produce different outputs.

### Migration

- `TMService.search()` now REQUIRES `src_lang` and `tgt_lang` parameters (keyword-only). This is a breaking change to the public API. All internal callers updated. External callers (MCP clients, batch scripts) must be updated to pass the language pair.
- `Glossary.load()` now reads an optional top-level `target_lang` field. Existing glossary files without this field continue to work (target_lang is None, no validation enforced).

## [0.5.1] - 2026-06-24

### Added
- **Multi-language punctuation normalization** (`src/ol_post/punctuation.py`): refactored from
  two hardcoded functions (`normalize_to_english`, `normalize_to_chinese`) to per-language-pair
  dispatch via `normalize(text, source_lang, target_lang)`. Added Japanese (en→ja) mapping:
  `,→、` `.→。` `?→？` `!→！` `:→：` `;→；` `(→（` `)→）`. Other languages (fr/de/ru/ko) use
  ASCII punctuation that was already correct. The dispatch site in `ol_cli.py` now passes
  `source_lang` and `target_lang` to the new `normalize()` function. Existing
  `normalize_to_chinese` and `normalize_to_english` remain as backward-compatible wrappers.

## [0.5.0] - 2026-06-24

### Changed
- **ML dependencies moved to optional `[ml]` extra** (`pyproject.toml`): `keybert`, `yake`, `sentence-transformers`, `transformers` are no longer required deps. These packages cause `import transformers` to hang in Python 3.13 (circular import via `regex._regex`) and pull in ~1GB of nvidia-*/torch C extensions. They are now available via `pip install omni-localizer[ml]`. `import ol` no longer triggers the ML stack. ML features (KeyBERT term extraction, YAKE fallback, TM semantic search) raise a clean `ImportError` when the extra is not installed. The `torch>=2.0.0` dep was already in `[ml]` — unchanged.

## [0.4.7] - 2026-06-24

### Fixed
- **Issue #5 — `normalize_to_chinese` corrupts fenced code-block punctuation** (`src/ol_post/punctuation.py:54-110`): The post-translate punctuation pass called `text.translate(_EN_TO_ZH)` on the full body, which replaced ASCII `:,.();?!()` inside ```json``` / ```yaml``` / ```csv``` code fences with their full-width Chinese equivalents. The LLM never sees fence content (the shield at `src/ol_md/shield.py:CODE_PATTERN` replaces it with markers and `unshield` restores the original ASCII on the way out), so the LLM pass preserved the syntax correctly — but this post-pass then corrupted it. Output JSON / YAML / CSV inside fences became syntactically invalid even though every upstream step did the right thing. Fix: split on the same triple-backtick fence regex the shield uses, translate only the non-fence spans, leave fence content verbatim. Mirrors the shield's fence coverage exactly (no tilde-fence support, no inline-code support) so the post-pass protects the same content the LLM pass protected. The symmetric `normalize_to_english` direction is unaffected — it only ever converts Chinese punctuation back to ASCII, which is the desired behavior for code blocks too. 16 new regression tests in `tests/test_post_punctuation_code_blocks.py` pin the contract (json/yaml/csv fence preservation, multi-fence, edge cases, fence pattern shape, inline-code scope boundary, symmetric direction unchanged).

## [0.4.6] - 2026-06-24

### Fixed
- **E2E-74** (`src/ol_pool/router.py:401-450`): `ModelPool.translate()` raised `UnboundLocalError` when `context=None` (the CLI default at `ol_cli.py:1011/1038/1183/1238`) or `context=dict` (matches the type hint). It also raised `AttributeError` when `context` was a non-empty `str` because the inner `if context:` branch tried to call `context.get(...)` on a string. Real-LLM translation was completely broken. Fix: build the user prompt based on the `context` type and ALWAYS assign `prompt` before use. `context=str` is now used verbatim (previously overwritten with a fresh build, silently discarding the injected TM/glossary section).
- **E2E-77** (`src/ol_md/shield.py:5`): `MATH_PATTERN = r'\$\$([^$]+)\$\$|\$([^$]+)\$'` had greedy `[^$]+` that consumed across intermediate `$` characters. Common English text containing two or more dollar signs (`"Price: $5.99 and $10 each"`, `"Earnings: $100 today and $50$ yesterday"`, `"I have $a variable named $b"`, `"Cost is $5$ (a typo)"`) was false-positive detected as math. Fix: inline math `$..$` now requires a LaTeX marker (backslash command, `^`, or `_`) inside the run. Display math `$$..$$` is unchanged.
- **E2E-78** (`src/ol_md/shield.py:14-15, 116-127`): The marker format was `\x00OL_{TYPE}_{ID:04d}\x00` (NUL-byte delimited). Real LLMs in the wild frequently strip or mangle the NUL control character during translation, which made `unshield_markdown` silently drop the original HTML / math / code for the affected marker. Fix: switch to `[OL:TYPE:NNNN]` (ASCII-delimited, unambiguous vs markdown link / image grammar). Additionally, `unshield_markdown` now appends any content whose marker was missing under a `<!-- OL_WARN:missing_shields key1,key2,... -->` HTML comment so content is never silently lost.
- **E2E-83** (`src/ol_pool/router.py:248-281`): `ModelPool.__init__` passed `optional_pre_call_checks=['enforce_model_rate_limits']` to the litellm Router. This litellm built-in maintains a per-model RPM token bucket in-process and synchronously raises `litellm.RouterRateLimitError` when the bucket is empty. For NVIDIA free-tier models (`rpm=40`) a single 60KB (26K-token) request took ~14s and depleted most of the bucket; the next request was then rejected by the pre-call check BEFORE the actual LLM call. OL's `translate()` retry loop caught the `RouterRateLimitError` and waited 10/20/40s backoffs (cumulative ~70s) for the in-memory bucket to refill, manifesting as a "14s 原文直出" (echo) or 70s+ hard failure. Hermes confirmed: Zhipu direct curl with the same 60KB input works (82s normal translation), so the failure is at the litellm layer. Fix: dropped the pre-call check. Per-model RPM is still set in each `litellm_params['rpm']` entry; rejection now comes from the provider's HTTP 429 (handled by the existing translate() exponential backoff) instead of from litellm's in-process bucket. Also added a "Large translation request" WARNING log when combined prompt size >50K chars so callers (CLI / MCP) have visibility into slow translations.
- **Conftest litellm stub fix** (`tests/conftest.py`): The repo's test conftest stubs `litellm` as a non-package to avoid the 30-90s real litellm import cost, but the stub lacked `__path__` so `from litellm.types.router import RouterRateLimitError` (required by `src/ol_pool/router.py`) failed at module-load time. This blocked `test_model_pool_failover.py` and `test_post_mortem_fixes.py` from collecting, and would block any future test that imports `ol_pool.router`. Three minimal changes: give the litellm stub `__path__`, add `litellm.types.router` to `_PRESET_BY_NAME` with a `RouterRateLimitError` class, and give blocker-created stubs `__path__` when they are subpackages of a blocked top-level package.

## [0.4.4] - 2026-06-14

### Added
- **`ol_post.punctuation` module** (`src/ol_post/punctuation.py`): Post-translate punctuation normalizer for the zh↔en pipeline.
  - `normalize_to_english(text)`: maps full-width Chinese punctuation (U+201C/D quotes, U+2018/9 single quotes, U+FF0C fullwidth comma, U+3002 ideographic full stop, etc.) to ASCII equivalents. Implemented with `str.maketrans` for O(1) per-character mapping.
  - `normalize_to_chinese(text)`: inverse direction — maps ASCII `,.;:""''` to Chinese equivalents.
  - Pure post-processing, no LLM calls, zero API cost.
  - Wired into `_translate_md_async` in `src/ol_cli.py` (after the repair stage, before writing the output file). Dispatched on `tgt_lang` prefix. The XLIFF path is unchanged (XLIFF `<target>` text is structural and re-escaped on the way out).
  - Fixes 82/1865-char (4.4%) Chinese punctuation contamination observed in English-mode Haier DOCX output, and the symmetric ASCII-in-Chinese problem in the en→zh direction.

### Fixed
- **`GLOSSARY_TERM_LIMIT` raised 5 → 20** (`src/ol_terminology/rag_injector.py:9`): The previous 5-term cap forced the auto-glossary injector to truncate the top-10 source terms to 5, silently dropping half the consistency coverage. 20 terms at ~5 chars each fits well under the LLM context budget for typical paragraphs. The `forced_terms` bypass mechanism is unchanged — callers do not populate it.

## [0.4.2] - 2026-06-12

### Fixed
- **`ol_cli.py`**: Fixed `ConcurrencyLimiter` kwarg in `_translate_md_units_concurrent` — `max_md_concurrent` changed to `max_translation` after scheduler refactor
- **`ol_concurrency/scheduler.py`**: Added `md_semaphore` property to `ConcurrencyLimiter` for the MD concurrent translation path
- **`tests/test_ol_cli.py`**: Updated version assertion from 0.2.6 to 0.3.1
- **`tests/test_ol_cli.py`**: Marked `test_translate_md_valid_input` as `xfail` — concurrent MD path broken since `extract_and_shield_md_units` was removed from `ol_md.extractor` (needs reimplementation)
- **LQA scorer tests**: `sacrebleu` dependency installed to fix 5 `ModuleNotFoundError` failures

## [0.4.1] - 2026-06-09

### Changed
- **`ol_cli.py`**: Replaced all `: Any` type annotations (21 instances) and `-> Any` return types (4 instances) with concrete types
  - Added `TYPE_CHECKING` imports for `JudgeService`, `ModelPool`, `RetryManager`, `Glossary`
  - Added `from ol_core.dataclass import TranslationUnit` at top level
  - Used `typing.cast` for duck-typed seams (`_FakeModelPool`)
  - Zero new LSP diagnostics — only pre-existing errors remain

## [0.4.0] - 2026-06-03

### Added
- **LQA auto-invoke in CLI**: `_translate_md_async` and `_translate_xliff_async` in `ol_cli` now wrap `pool.translate` in a `RetryManager` with `JudgeService` when `config.enable_lqa` is true
  - Judges the translation result against the source; if the score falls below `lqa_threshold`, the translation is retried up to `lqa_max_retries` times
  - Opt-in via config flags; existing tests and configs are unchanged
- **LQA config fields** in `ProjectConfig` (`ol_config/schema.py`):
  - `enable_lqa: bool = False` — master switch for LQA auto-invoke
  - `lqa_threshold: float = 7.0` — minimum acceptable quality score (1-10)
  - `lqa_max_retries: int = 2` — max retry attempts when score is below threshold
- **`_escape_xml_entities()` helper** in `src/ol_buses/xliff_bus.py` for sanitizing LLM-produced XLIFF target text
  - Escapes `&`, `<`, `>`, `"`, and `'` before placeholders are restored into the `<target>` element
- **`.gitignore`**: ignore `config/local.yaml`, `config/local.*.yaml`, `config/secret.yaml`, and `config/production.yaml` so real LLM config files are never committed

### Fixed
- **Real-LLM nightly test was failing with `lxml.etree.XMLSyntaxError: xmlParseEntityRef: no name`**: LLM-produced XLIFF target text occasionally contains unescaped `&` (e.g., `R&D`, `AT&T`) which broke XML serialization on round-trip
  - Fix: `write_target_back()` now applies `_escape_xml_entities()` to the LLM target text **before** restoring placeholders, so `&` becomes `&amp;` and `lxml` can reparse the file
  - Unblocks the real-LLM nightly test (Test 3 LQA judge path)
## [0.3.5] - 2026-05-31

### Fixed
- **`XLIFFRepairPipeline.is_complete()` placeholder check** (E2E-64): `is_complete()` now checks for actual XML tag presence instead of only placeholder string/ID
  - Problem: `restore_tags()` correctly replaced `{{_OL_XTAG_bx_1_}}` with `<bx id="1" type="bold"/>`, but `is_complete()` checked for `'bx_1'` in text (not found) → returned `False` → triggered `level4_safe_fallback()` → appended duplicate tags + `<note>` → XLIFF target extraction failed → SKIPPED units
  - Fix: when `placeholder_str` not in text, check if `original_tag` (the actual XML tag) is in text as fallback before returning `False`
- **`ModelPool.translate()` prompt reinforcement**: Enhanced translation prompt to prevent LLM from echoing source text
  - Added explicit "CRITICAL: Output ONLY the {target_lang} translation" instruction
  - Changed prompt format from single-line to structured multi-part with labeled Source section
- **`ModelPool` rate-limit error handling**: Added `RouterRateLimitError` to retry-able exceptions alongside `RateLimitError`
  - MiniMax API may return `RouterRateLimitError` under load; now properly caught and retried with backoff

### Changed
- **`translate_xliff` CLI now requires explicit `--source-lang`/`--target-lang`**: When `--config` is provided, CLI language params must still be passed explicitly to override config defaults
  - Config schema defaults to `source_lang=en, target_lang=zh`; OL CLI was omitting language params and falling through to config defaults
  - Fix: always pass `--source-lang zh --target-lang en` in test harness

## [0.3.4] - 2026-05-29

### Fixed
- **`translate_xliff` double-shielding bug**: Removed redundant `shield_xliff()` call that was overwriting the shield map from parsing
  - `XliffParser.parse()` already calls `extract_inline_elements()` which shields tags and populates `unit.shield_map`
  - Calling `shield_xliff(unit.source_text)` again found no tags (already shielded) → empty shield map → `{{_OL_XTAG_*}}` placeholders not restored
  - Fix: use `unit.shield_map` directly from parsing instead of re-shielding
- **`write_target_back()` missing restore_tags call**: `unit.target_text` now passed through `restore_tags()` before writing
  - Without this call, `{{_OL_XTAG_*}}` placeholders from translation leak into final XLIFF output
  - Fix: call `restore_tags(unit.target_text, unit.shield_map)` on line 138 of xliff_bus.py
- **`translate_xliff` MCP tool bypass fix**: MCP tool now also calls `_ensure_target_tags()` before creating TranslationContext
  - MCP tool was directly reading XLIFF file without target injection, bypassing `load_xliff()`
  - Fixed by applying `_ensure_target_tags()` to `original_text` in MCP tool path
- **`translate_xliff` MCP output_path default**: When `output_path=None` (default), now generates `input_translated.xlf` instead of overwriting source file
  - Fix: use `Path.with_stem(f"{input_p.stem}_translated")` to create output filename
- **`ModelPool` OOM prevention**: Changed `ModelPool` to singleton pattern via `get_instance()` to prevent creating new litellm Router per MCP call
  - `ModelPool.__init__` now raises `NotImplementedError`
  - `ModelPool.get_instance(config_path)` returns cached instance per config path
  - Updated all callers: MCP tools, CLI commands, repair pipelines

### Investigation
- **Bug #MD-01: `translate_md_text` silent failure** (under investigation)
  - Added logging to `_translate_single()` for exception tracing
  - Added fallback to `type(e).__name__` when `str(e)` is empty
  - `_translate_single` now has try/except to ensure exceptions propagate with context
  - Root cause not yet confirmed - may be litellm or pydantic edge case

## [0.3.3] - 2026-05-28

### Fixed
- **`write_target_back()` target injection**: `load_xliff()` now pre-injects empty `<target></target>` tags for OPP-generated XLIFF files
  - OPP XLIFF only contains `<source>` elements without `<target>`
  - `write_target_back()` regex requires `<target>...</target>` to exist for replacement
  - Added `_ensure_target_tags()` helper to inject targets before creating TranslationContext
  - `write_target_back()` now reads from `ctx.original_full_text` (which has targets injected)

## [0.3.2] - 2026-05-28

### Added
- **`translate_xliff` MCP tool**: New tool for translating XLIFF files through shield → translate → repair → unshield pipeline
  - Preserves XLIFF inline elements (x, bx, ex, mrk, ph, alayout, g, ign tags) automatically
  - Uses `XliffParser`, `XliffShield`, `XLIFFRepairPipeline`, and `ModelPool` infrastructure
  - Supports `output_path` parameter — `None` = overwrite source with warning
  - Returns `{"success", "output_path", "units_processed", "warnings"}`

### Changed
- **`batch_translate_texts` assembled_document**: Return now includes `assembled_document` field joining all translated texts with `---` separator for seamless chunk reassembly

## [0.3.0] - 2026-05-25

### Added
- **MCP Server** (`src/ol_mcp/`): New package providing text-in/text-out MCP tools for agent-native localization without file I/O. 6 tools: `translate_md_text`, `judge_text`, `load_glossary`, `get_relevant_terms`, `search_tm`, `batch_translate_texts`.
- **MCP entry point** (`ol-mcp`) via `pip install -e ".[mcp]"`. Server uses stdio transport.
- **`mcp>=1.0.0`** added as optional dependency.
- **Hermes SKILL.md** updated with MCP Tools section documenting the agent-friendly interface.

### Changed
- SKILL.md now recommends MCP interface over CLI for pipeline/chapter-by-chapter use cases.

### Fixed
- `_load_env_file()` was defined but never called, causing `.env` files to be completely ignored. API keys set via `.env` would fail validation with "environment variable not set". Now `_load_env_file()` is called at the start of `load_config()` before config validation.

## [0.2.8] - 2026-05-24

### Fixed
- `_build_fallbacks()` used model ID ("openai/gpt-4o-mini") as fallback key, but litellm Router looks up by model_name (role: "translation"). Now uses role as key, so fallback lookup succeeds.

## [0.2.7] - 2026-05-24

### Fixed
- `ModelPool` fallback mechanism was completely broken: `fallbacks=[]` was never passed to litellm Router, so priority 2/3 models were never used as failovers. Now `_build_fallbacks()` correctly constructs per-role fallback chains based on priority ordering.
- `timeout=30` hardcoded in Router init overrode per-model `timeout` config. Now uses the maximum timeout across all configured models (default 180s).

### Changed
- `ModelPool` now passes `fallbacks=` and dynamic `timeout=` to litellm Router on initialization.

## [0.2.6] - 2026-05-24

### Changed
- `publish.yml` now tracks PyPI deployment in GitHub Deployments page

## [0.2.4] - 2026-05-23

### Fixed
- `_translate_md_async` and `translate_batch` now use `ModelPool()` default when `--config` not provided (previously crashed with `TypeError: path must not be None`)

## [0.2.5] - 2026-05-24

### Changed
- `LLMModelConfig.timeout` is now configurable per model (default: 60s, previously hardcoded 30s in Router)

## [0.2.3] - 2026-05-23

### Fixed
- TMService lock file handle leak: `_save()` now uses proper context manager for file locking
- Duplicate `FormatNotSupportedError` removed from `ol_buses/format_guard.py`, now imports from `ol_core.exceptions`
- `validate_config()` now performs actual validation instead of always returning True
- Added missing `Any` type import to `ol_batch/processor.py`
- Moved 8 regex patterns to module-level constants in `ol_md/shield.py` for performance
- Removed empty `test_ensemble_uses_median_aggregation` test stub
- `_generate_frontmatter()` now uses `_get_ol_version()` instead of hardcoded `"0.2.0"`
- `translate-batch` documentation added to OpenCode and Hermes SKILL.md files
- `config/test_universal.yaml` now uses OpenAI instead of MINIMAX/BAIDU for translation provider

### Added
- Content-level language detection with `--detect-language` flag for `translate-batch` (enabled by default)
- When content is detected as already being in the target language, `translate-batch` skips translation and copies the original file with `skipped: true` frontmatter metadata

### Changed
- Test assertions updated to match actual `ModelPool` defaults (`num_retries=2`, `timeout=30`)
- `pyproject.toml` litellm dependency lowered to `>=1.82.0` for broader compatibility

## [0.2.2] - 2026-05-22

### Fixed
- XLIFF nested same-type inline elements (mrk, em) now handled correctly with stack-based matching
- L4 repair fallback now appends original tag content, not placeholder markers
- L1 regex now processes all matches (count=0 instead of count=1)
- JudgeService mock score heuristic now fully documented
- ScorerService now uses sacrebleu for real BLEU scoring
- COMETService MQM error spans now stored in EvaluationResult for future analysis
- is_complete() now supports optional strict mode for content verification
- g and ign XLIFF inline tags now properly shielded

### Changed
- Added sacrebleu>=2.0 dependency for BLEU scoring

## [0.2.1] - 2026-05-22

### Fixed
- Version number inconsistency (ol_cli.py, tests, README now all use 0.2.0)
- Environment variable resolution now fails fast instead of using literal placeholder values
- Added env var validation to LLMModelConfig schema (calls _check_env_vars)
- Removed .env loading at module import time (side effect)
- Removed duplicate QueueTimeoutError class, now uses ol_concurrency.scheduler
- Added logging to silent exception handlers in level3 repair and TM service

### Changed
- CI now runs ruff and mypy in separate lint job
- CI no longer silences test failures or security audit failures with `|| true`
- Restoration pool in default.yaml now uses different model (claude-3-haiku) for actual failover
- Config test_universal.yaml now correctly uses minimax/baidu providers instead of openai

### Security
- Environment variable resolution now raises ValueError if referenced env var is not set

## [0.2.0] - 2025-01-20

### Added
- YAML frontmatter support for markdown translation output
- XLIFF header note support for translation metadata
- `--frontmatter` (default) / `--no-frontmatter` CLI options for batch and single file translation
- OpenCode and Hermes skill documentation updated

## [0.1.0] - 2025-01-01

### Added
- Initial release
- Translate markdown files using LLM APIs
- Translate XLIFF files using LLM APIs
- Model pool failover with LiteLLM router
- Content shielding for code blocks, links, images
- 4-layer semantic repair pipeline
- LLM-based translation quality judging
- Translation memory integration via hypomnema
- Span alignment for content preservation
- Agent skill support for OpenCode and Hermes
- JSON output mode for machine-readable results
## [0.4.5] - 2026-06-23

### Fixed

- **Prompt injection stripping (E2E-65)**: `level1_regex_clean()` now strips `CRITICAL/IMPORTANT/NOTE: Output ONLY the \w+ translation.` patterns from LLM output before XLIFF serialization. Defends against the LLM echoing the system-prompt instruction into the translation.
  - `src/ol_xliff/repair/level1.py`
- **Base64 image ref dedup (E2E-14)**: `_translate_single()` in MCP `tools.py` now post-processes LLM output through `_dedup_b64_image_refs()` to remove duplicate base64 image refs the LLM re-encoded inline.
  - `src/ol_mcp/tools.py`
- **XLIFF repair `is_complete()` check (E2E-64)**: `XLIFFRepairPipeline.is_complete()` now verifies actual XML tag presence when the placeholder string was consumed by `restore_tags()`, instead of only checking for the placeholder ID. Also adds `RouterRateLimitError` to retry-able exceptions in `ModelPool`.
  - `src/ol_xliff/pipeline.py`
  - `src/ol_pool/router.py`
