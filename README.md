# Omni-Localizer (OL)

AI-native localization pipeline that translates documents through intelligent LLM routing with built-in quality control.

[![Test status](https://github.com/1StepMore/Omni_Localizer/actions/workflows/test.yml/badge.svg)](https://github.com/1StepMore/Omni_Localizer/actions/workflows/test.yml)

## What It Does

- **Translate documents** (Markdown, XLIFF) through a pluggable engine — default `engine=agent` (BYOM, no product key) or `--engine llm` (your own model pool)
- **Automatic failover** — switches to backup model if primary fails
- **Quality preservation** — shields code blocks, links, images during translation
- **Configurable post-translation quality gates** — 8 gates: inline tags, terminology, length ratio, locale, source copy, script fragments, protocol artifacts, invented tokens (the terms audit is a separate `verify-terms` tool, not a pipeline gate)
- **Restoration layer** — uses LLM to restore placeholders after translation

### Test status

[![Test status](https://github.com/1StepMore/Omni_Localizer/actions/workflows/test.yml/badge.svg)](https://github.com/1StepMore/Omni_Localizer/actions/workflows/test.yml)

CI runs on the upstream [1StepMore](https://github.com/1StepMore) repo and is
currently green, driven by `.github/workflows/test.yml` (tests),
`.github/workflows/publish.yml` (release). The real-LLM run is
manual/local-only; scheduled CI is hermetic (OL#183). The
`renanzai40` backup mirrors still do not run GitHub Actions, so this badge
reflects the upstream repo only.

Run the tests locally (from this repo). `OMNI_TEST_FAKE_LLM=1` mocks LLM
calls so the suite runs without API keys:

```bash
pip install -e ".[mcp,dev]"             # 测试依赖（不在核心安装里）
OMNI_TEST_FAKE_LLM=1 pytest tests/ -q   # full in-repo suite
```

> **为什么必须先补 extras**：核心安装只保证产品可跑。
> 缺 `mcp` ⇒ 收集期 `ModuleNotFoundError: No module named 'mcp'`（8 个 error）；
> 缺 `dev` ⇒ 缺 `pytest-asyncio`，159 个 async 用例会以 `async def functions are not natively supported` 报**一片红**（看起来像产品坏了，其实只是插件没装）。

For the suite-level validation entry point (per-repo tier-1 scenario library)
and full per-repo verification guidance, see `AGENTS.md` → "How to validate
this module".

## Platform support

**Tested: Windows 11 and Linux (Ubuntu 24.04, x86_64).** Every release check runs
the full lifecycle on both — install → CLI → a real artifact → the test suite.

**macOS: not tested.** We have no macOS machine, so nothing here has been verified
on it. It is likely close to Linux (POSIX userland, system tzdata, no `chcp`), but
the differences below are unmeasured — treat any macOS run as **unverified** and
please open an issue with `uname -a` + the command + the output:

| area | macOS vs Linux |
|:--|:--|
| userland | BSD `sed -i ''`, `awk`, `date -r` differ from GNU |
| `timeout` | not shipped; needs `brew install coreutils` (then `gtimeout`) |
| filesystem | APFS default is **case-insensitive** (Linux is case-sensitive) |
| process model | `multiprocessing` defaults to `spawn` (Linux uses `fork`) |
| python | usually Homebrew's `/opt/homebrew/bin/python3`; `/usr/bin/python3` is a stub |
| accelerators | Apple Silicon has no CUDA (torch uses MPS; some steps are CPU-only) |

## Quick Start

### 1. Install

```bash
pip install -e .
```

### 2. Configure API Keys

Set the Zhipu key in your shell (the only live provider; two ZHIPU models give failover):

```bash
export ZHIPU_API_KEY=your_zhipu_api_key
export PYTHONPATH=src
```

See `.env.example` for the full list of supported provider keys.

#### Model-pool template and required env vars (OL#195)

The model pool's single source of truth is `config/local.yaml`, which is
**gitignored — the real file never enters the repo**, so every new machine
must create its own (`ol init`, or copy the tracked template
`config/local.example.yaml` and fill in the placeholders).

Required env vars for the tracked template:

| Env var | Tier |
|---|---|
| `SPARK_API_KEY` | Primary channel — four roles P1 (`spark-x2.6`, iFlytek OpenAI-compatible MaaS) |
| `FALLBACK_API_KEY` | Cross-vendor backup — four roles P2 (`config/default.yaml`'s ZHIPU pool needs `ZHIPU_API_KEY` instead) |

What a missing or empty key looks like:

- A `${VAR}` referenced by the config that is **unset or set to the empty
  string** is caught at pool load: that tier is skipped with a warning naming
  the variable (values are never printed), and a role left with **no usable
  tier** fails startup outright (`ModelPoolInitError` lists the names).
- A request that nevertheless reaches a provider with an empty key fails with
  `401` / `api key not found` — if you see that, check the variable is
  actually non-empty first.

**When a model call itself fails** (the third branch, past "no key" and
"key present"):

| What you see | Meaning | What to do |
|:--|:--|:--|
| `401` / `invalid api key` | the key is present but rejected (expired, revoked, wrong vendor) | replace the key; OL does not retry an auth failure |
| `429` / `rate limit exceeded` | the provider is throttling this key | wait ~60 s and re-run, or let the pool fall through to the next tier (it does so automatically; a run that exhausts every tier fails) |
| connection timeout / DNS error | `base_url` unreachable from this machine | check `LLM_BASE_URL` and the network; `ol doctor` reports the variable that does not resolve |

`ol doctor` prints `[FAIL] env vars resolve` plus one `fix: export …` line
naming exactly the variables to set, and a `hint:` pointing at
`ol init --non-interactive true --force` when regenerating is the better move.

CI keeps the template from drifting: `config/local.example.yaml` must parse
through `LLMPoolConfig` with ≥2 tiers per role
(`scripts/check_local_example.py`, wired into the `test-full` job).

### 3. Run

```bash
python -m ol_cli translate-md your_document.md -c config/default.yaml -s en -t zh -o output/
```

## 两种引擎 (Two Engines)

Choose the translation engine with `--engine` or `OL_LLM_ENGINE`:

- **Default — `engine=agent` (BYOM, bring your own model):** needs **0 product keys** and no `[llm]` extra. The harness does the model calls. `ol translate-md … --engine agent` writes each unanswered request to the plan JSONL (`--plan` or `OL_LLM_PLAN`), looks up `{req_id,text}` answers in the answers JSONL (`--answers` or `OL_LLM_ANSWERS`), prints `pending=N` and exits with code `4`. The harness answers the plan, then you re-run the same command — answers are picked up and the run exits `0`. Under this engine `ol doctor` reports the env-vars check as `n/a (agent engine — no key needed)`.
- **Optional — `--engine llm` (or `OL_LLM_ENGINE=llm`):** the legacy model-pool path. Requires `pip install -e ".[llm]"` plus your own provider key (see BYOK below).

```bash
# Default: engine=agent (BYOM)
OL_LLM_PLAN=/tmp/plan.jsonl OL_LLM_ANSWERS=/tmp/answers.jsonl \
  ol translate-md doc.md -s en -t zh -o out/
# exit 4 + pending=N → harness fills answers → re-run → rc 0

# Optional: own model pool
ol translate-md doc.md --engine llm -s en -t zh -o out/
```

## Configuration

## BYOK (Bring Your Own Key) Configuration

OL supports environment variable substitution in `api_key` and `base_url` 
fields using `${ENV_VAR}` syntax. You only need to set env vars for 
providers you actually use.

**Two-layer behavior:**
1. `schema.py:_check_env_vars()` WARNS at startup if a `${VAR}` is unset or empty
2. `router.py`'s partition filter (OL#195) treats an unset **or empty** var as unusable: the tier is skipped at pool load with a warning naming the variable (never its value), and a role left with no usable tier fails fast (`ModelPoolInitError`)
3. `router.py:_resolve_env_vars()` **raises `ValueError`** at runtime if a model with an unset var is actually invoked

Set `OMNI_TEST_FAKE_LLM=1` to bypass all env var checks for testing.

**BYOK gate is OR, not AND:** the CLI pre-check passes when **at least one** provider key referenced in the config is set — you do not need every provider, which is exactly what "providers you actually use" above means. With **zero** keys it still fails closed, and the error distinguishes "no provider key configured at all" from "keys are configured but none is referenced by this pool" (e.g. `OPENAI_API_KEY` exported while the pool expects `ZHIPU_API_KEY`). `ol doctor`'s env check mirrors the router's real rule: the pool is usable when **every role has at least one usable model**.

**Getting started:**
1. Run `ol init` to generate `config/local.yaml` with the canonical unified model pool. `config/local.yaml` is a **gitignored operator override** of `config/default.yaml` (2 ZHIPU models × 4 roles), not a byte-for-byte mirror: it may legitimately differ in tier count, rate limits, and timeouts.
   - `ol init` is an interactive wizard. In a non-interactive context (CI, a coding agent, a shell without a TTY) it stops at the first prompt with `Aborted.`; use `ol init --non-interactive` there, optionally with `--config <path> --preset <name> --force`.
2. Export the printed key (ZHIPU_API_KEY).
3. Run `ol doctor` to validate the config (5 checks: file exists, YAML parses, config loads, ≥2 models per role, every role has at least one usable (keyed) model).

`config/default.yaml` — canonical unified LLM pool

CI never runs this pool for real LLM (OL#183); it is for explicit local use. (the required roles; `ol init` also writes the optional `profiling:` role with the same two models):

```yaml
llm_pool:
  translation:
    - provider: "openai"
      model: "glm-4.7-flash"          # Zhipu — priority-1 primary
      priority: 1
      role: "translation"
      api_key: "${ZHIPU_API_KEY}"
      base_url: "https://open.bigmodel.cn/api/paas/v4"
      timeout: 120.0
    - provider: "openai"
      model: "glm-4-flash"            # Zhipu — priority-2 fallback
      priority: 2
      role: "translation"
      api_key: "${ZHIPU_API_KEY}"
      base_url: "https://open.bigmodel.cn/api/paas/v4"
      timeout: 120.0

  judging:
    - provider: "openai"
      model: "glm-4.7-flash"
      priority: 1
      role: "judging"
      api_key: "${ZHIPU_API_KEY}"
      base_url: "https://open.bigmodel.cn/api/paas/v4"
      timeout: 120.0
    - provider: "openai"
      model: "glm-4-flash"
      priority: 2
      role: "judging"
      api_key: "${ZHIPU_API_KEY}"
      base_url: "https://open.bigmodel.cn/api/paas/v4"
      timeout: 120.0

  restoration:
    - provider: "openai"
      model: "glm-4.7-flash"
      priority: 1
      role: "restoration"
      api_key: "${ZHIPU_API_KEY}"
      base_url: "https://open.bigmodel.cn/api/paas/v4"
      timeout: 120.0
    - provider: "openai"
      model: "glm-4-flash"
      priority: 2
      role: "restoration"
      api_key: "${ZHIPU_API_KEY}"
      base_url: "https://open.bigmodel.cn/api/paas/v4"
      timeout: 120.0
```

Each of `translation`, `judging`, and `restoration` must have **≥2 models**
(the hard constraint `ol doctor` enforces).

## CLI Commands

```bash
# Translate markdown (single file)
ol translate-md <file.md> -c <config.yaml> -s en -t zh -o output/

# Translate markdown (batch)
ol translate-batch <directory> -c <config.yaml> -s en -t zh -o output/

# Translate XLIFF
ol translate-xliff <file.xlf> -c <config.yaml> -s en -t zh -o output/

# Extract warnings from file
ol extract-warnings <file> -o warnings.md
```

## MCP Tools

For agent-native text-in/text-out translation (no file I/O):

```bash
# Install with MCP support
pip install -e ".[mcp]"

# Run the MCP server (stdio transport)
python -m ol_mcp
# or
ol-mcp
```

| Tool | Description |
|------|-------------|
| `translate_md_text` | Translate markdown text directly. Returns JSON with `translated`, `source_lang`, `target_lang`, and optional `warnings` list when quality gates fire. |
| `translate_xliff` | Translate an XLIFF file. Injects quality gate warnings as `<note from="OL">` elements in the output. |
| `load_glossary` | Load a JSON glossary file |
| `get_relevant_terms` | Extract relevant terms from text |
| `search_tm` | Search translation memory |
| `batch_translate_texts` | Batch translate multiple texts in parallel |

**Example usage** (in an MCP-capable agent):

```
Tool: translate_md_text
Parameters:
  content: "# Hello World\nThis is a test."
  source_lang: "en"
  target_lang: "zh"
```

## Output Metadata

### YAML Frontmatter (Markdown)

When translating Markdown files, OL automatically adds YAML frontmatter to the output by default:

```yaml
---
source_lang: en
target_lang: zh
original_file: input.md
processor: "OL"
version: "0.2.3"
translated_at: 2026-05-22T15:00:00Z
---

# Content follows...
```

**CLI Control:**

```bash
# Enable frontmatter (default)
ol translate-md input.md -s en -t zh -o output/

# Disable frontmatter
ol translate-md input.md -s en -t zh -o output/ --no-frontmatter
```

### XLIFF Header Note

When translating XLIFF files, OL adds a header note with translation metadata:

```xml
<?xml version="1.0" encoding="utf-8"?>
<xliff version="1.2" xmlns="urn:oasis:names:tc:xliff:document:1.2">
  <header>
    <note from="OL">Translated from en to zh by OL</note>
  </header>
  <file original="input.xlf" source-language="en" target-language="zh">
    ...
  </file>
</xliff>
```

### Batch Processing

Batch translate multiple files with the `translate-batch` command:

```bash
# Translate all markdown files in a directory (frontmatter enabled by default)
ol translate-batch ./docs/ -s en -t zh -o output/

# Disable frontmatter
ol translate-batch ./docs/ -s en -t zh -o output/ --no-frontmatter

# Control concurrency (default: 5)
ol translate-batch ./docs/ -s en -t zh -o output/ --concurrency 10

# Skip language detection (translate all files)
ol translate-batch ./docs/ -s en -t zh -o output/ --no-detect-language

# Machine-readable output for agents
ol translate-batch ./docs/ -s en -t zh -o output/ --json
```

**Language detection**: When `--detect-language` (default), files already in target language are skipped automatically with `skipped: true` frontmatter metadata.

## Key Features

| Feature | Description |
|---------|-------------|
| **Model Pool Failover** | LiteLLM router with primary + backup models per role |
| **Content Shielding** | Code blocks, links, images preserved during translation |
| **4-Layer Repair** | Regex → Span alignment → LLM restoration → Safe fallback |
| **Translation Quality** | Deterministic 8-gate LQA checks after translation (advisory warnings, no LLM judge) |
| **TM Integration** | hypomnema for translation memory lookups |
| **TM/TB/SG Automation** | Pre-injection of TM matches + glossary terms for context-aware translation |
| **Term Disambiguation** | LLM-based polyseme resolution with confidence fallback |
| **Quality Gates** | Non-blocking post-translation checks (8 pipeline gates): inline tag parity, terminology consistency, length ratio bounds, locale conventions, source copy detection, CJK script fragment detection, protocol artifact detection, invented-token detection. The full glossary term audit is a separate `verify-terms` tool, not a pipeline gate. Failures produce `OL_WARN` output. |
| **QA Rules Subset** | translate-toolkit pofilter rules (accelerators, brackets, printf, variables, xmltags) |

## Quality Assurance & Robustness

Omni-Localizer runs the **deterministic LQA layer** in the CLI pipeline: the eight quality gates (inline tags, terminology consistency, length ratio, locale conventions, source copy, source script fragments, protocol artifacts, invented tokens) produce advisory `OL_WARN` output after translation. There is no LLM judge and no score-driven auto-retry; configure the gates under `quality_gates` in the project config.

Robustness against **real LLM output quirks**: `write_target_back()` in the XLIFF bus now applies an `_escape_xml_entities()` helper to LLM-produced target text **before** placeholder restoration. Real LLMs occasionally emit unescaped `&`, `<`, or `>` (e.g., `R&D`, `AT&T`) that would otherwise cause `lxml.etree.XMLSyntaxError: xmlParseEntityRef: no name` on round-trip. This change unblocks the real-LLM nightly test.

## Post-Processing (Punctuation Normalizer)

For the zh↔en direction, the MD translator runs a deterministic post-processing step after repair, before the output file is written:

```python
from ol_post.punctuation import normalize_to_english, normalize_to_chinese
```

| Function | Maps | Direction |
|---|---|---|
| `normalize_to_english(text)` | Full-width Chinese punctuation → ASCII | zh→en |
| `normalize_to_chinese(text)` | ASCII `,.;:""''` → Chinese equivalents | en→zh |

Implemented with `str.maketrans` for O(1) per-character translation (no regex, no LLM call, zero API cost). Wired into `_translate_md_async` in `src/ol_cli.py` and dispatched on `tgt_lang` prefix. Resolves the 82/1865-char (4.4%) Chinese punctuation contamination previously observed in English-mode output, and the symmetric ASCII-in-Chinese problem in the en→zh direction.

## Architecture

- **MD Channel**: Token Stream + 3-stage semantic repair (L3 LLM restore opt-in)
- **XLIFF Channel**: translate-toolkit based
- **LLM Routing**: LiteLLM with model pool failover
- **LQA**: 8 deterministic post-translation quality gates
- **TM**: hypomnema (TMX)
- **Alignment**: span-aligner + VectorAlign
- **TM/TB/SG Automation**: Plan B pre-injection (query TM/glossary before translate(), inject into prompt)

## TM/TB/SG Automation (MVP Phase 1)

Omni-Localizer supports agent-native translation memory and terminology workflows for higher-quality, consistent translations.

### Glossary Format

JSON glossary with nested structure:

```json
{
  "API endpoint": {
    "translation": "API 端点",
    "variants": {"API endpoint": "API 端点", "API endpoints": "API 端点"},
    "confidence": 0.95
  }
}
```

### Translation Memory + Glossary Injection

When `BatchProcessor` is initialized with a `tm_service` and `glossary`:

1. TM lookup: `TMService.search()` queries source text against TMX translation memory
2. Top-3 matches (threshold 0.85) are selected
3. Relevant glossary terms are extracted via `get_relevant_terms()` (top-5, relevance-selected, not random)
4. `build_translate_prompt()` pre-injects context into the LLM prompt

### Terminology Extraction

Auto-build glossary from source texts using YAKE:

```python
from ol_terminology.extractor import extract_terms
terms = extract_terms(["source text 1", "source text 2"])
# Returns dict[str, float]: term -> importance_score
```

### Term Disambiguation

Resolve polysemous terms with LLM-based context understanding:

```python
from ol_terminology.disambiguator import disambiguate
resolved = disambiguate(text, glossary, model_pool=model_pool)
# Returns dict[str, str]: term -> resolved_translation
```

### Graceful Degradation

If TM service or glossary is unavailable, translation proceeds without context injection—no blocking errors.

### Dependencies

TM/TB/SG features require additional packages:

```bash
pip install -e ".[ml]"  # sentence-transformers + torch + yake
```

> **Python 3.13 note**: `sentence-transformers` (via its `transformers`
> dependency) may hang on import in Python 3.13 due to a circular import
> in `regex._regex`. If you hit this:
> - Set `TRANSFORMERS_OFFLINE=1` and `HF_HUB_OFFLINE=1` as workarounds, OR
> - Use Python 3.12 for ML features (the suite as a whole still requires 3.13+
>   for OPP/ORF/CLI, but TM/terminology features can run on 3.12 in an isolated
>   venv).
>
> See `CHANGELOG.md` (entry mentioning `import transformers` hang) for details.

## Pipeline — Omni Localization Suite

OL is **Step 2** of the Omni Localization Suite pipeline:

```
┌────────────────────────────────────────────────────────────────────────┐
│                     OMNI LOCALIZATION SUITE                             │
│                                                                        │
│  ┌─────────────┐    ┌─────────────┐    ┌─────────────┐               │
│  │     OPP     │───▶│     OL      │───▶│     ORF      │               │
│  │  (提取)     │    │   (翻译)    │    │   (回写)    │               │
│  └─────────────┘    └─────────────┘    └─────────────┘               │
│                                                                        │
│  Step 1: OPP        Step 2: OL            Step 3: ORF                  │
│  Extract →          Translate →           Backfill →                  │
│  MD + XLIFF +       MD + XLIFF            DOCX/PPTX                   │
│  skeleton.zip                                                    │
└────────────────────────────────────────────────────────────────────────┘
```

### Complete Workflow

```bash
# Step 1: OPP - Extract document to MD/XLIFF + skeleton.zip
opp --target-format=both --source-lang=en --target-lang=zh document.docx

# Step 2: OL - Translate to target language ← YOU ARE HERE
ol translate-md document.md -s en -t zh -o translated/

# Step 3: ORF - Backfill translated content to target format
orf apply-xliff document.docx --xliff translated/document.xlf --output result.docx
```

## Related Projects

- [OPP (Omni-Pre-Processor)](https://github.com/1StepMore/Omni_Pre_Processor) - **PREREQUISITE**. Produces MD/XLIFF that OL translates.
- [ORF (Omni-Re-Formatter)](https://github.com/1StepMore/Omni_Re_Formatter) - **NEXT STEP**. Backfills OL's translated MD/XLIFF to DOCX/PPTX.

## For AI Agents

OL processes artifacts from OPP and outputs for ORF:

| Input (from OPP) | Output (to ORF) |
|------------------|-----------------|
| `{name}.md` | `translated_{name}.md` (with YAML frontmatter) |
| `{name}.xlf` | `translated_{name}.xlf` (with `<target>` filled) |

**SKILL.md Available:** `src/.opencode/skills/ol-localizer/SKILL.md` for OpenCode agents.

## Agent Usage

Omni-Localizer can be used as a **skill** by coding agents (OpenCode, Hermes). Agents read the SKILL.md file to understand how to invoke translation.

### OpenCode

1. Add the skill to your project:
   ```bash
   cp -r src/.opencode/skills/ol-localizer <your-project>/.opencode/skills/
   ```

2. Reference it in your OpenCode configuration if needed

For detailed usage, see `src/.opencode/skills/ol-localizer/SKILL.md`

### Hermes

1. Copy or symlink the skill:
   ```bash
   cp -r src/.hermes/skills/ol-localizer ~/.hermes/skills/
   ```

2. Restart Hermes to activate

For detailed usage, see `src/.hermes/skills/ol-localizer/SKILL.md`

### Environment Variables

Configure your LLM provider API keys and quality gate overrides in your shell environment. The MCP server (`ol-mcp`) additionally **requires** `MCP_ALLOWED_DIRECTORIES` (fail-CLOSED — see the table below).

| Variable | Default | Purpose |
|----------|---------|---------|
| `ZHIPU_API_KEY` | (required for real calls) | API key for Zhipu AI (glm-4.7-flash primary, glm-4-flash fallback). CI never uses it implicitly (OL#183) |
| `OMNI_TEST_FAKE_LLM` | unset | Set to `1` to bypass real LLM calls (mock responses) |
| `OMNI_RUN_REAL_LLM` | unset | **Escape hatch — skips the API-key pre-check** (`precheck_api_keys`) that guards `ol translate-md` / `ol translate-xliff`. It does **not** enable real LLM calls (those are the default; `OMNI_TEST_FAKE_LLM=1` disables them) — the name is misleading: it bypasses a fail-fast check, it does not switch on network calls. Home: `docs/real_llm_runbook.md`. |
| `OL_CONFIG_PATH` | `config/default.yaml` | Override config file path |
| `OL_LENGTH_RATIO_MIN` | `0.5` | Minimum length ratio for Gate 3 (source/target) |
| `OL_LENGTH_RATIO_MAX` | `3.0` | Maximum length ratio for Gate 3 (source/target) |
| `OL_TARGET_LOCALE` | `en-US` | Expected target locale for Gate 4 locale checks |
| `MCP_ALLOWED_DIRECTORIES` (or `OL_MCP_ALLOWED_DIRS`) | (none) | **Required for the MCP server** (`ol-mcp`). Comma-separated directory allowlist. **Fail-CLOSED**: if unset and the deprecated `OL_ALLOWED_DIRECTORIES` is also unset, the server raises `MCPNotConfiguredError` (error code `OL_MCP_NOT_CONFIGURED`) at startup instead of silently defaulting to `cwd` + `/tmp`. MCP tool calls surface `error.code == "OL_MCP_NOT_CONFIGURED"` with recovery strategy `configure_environment` — set the allowlist env var, not your input. |

### Testing the Agent Integration

**Verify skill files exist:**
```bash
ls src/.opencode/skills/ol-localizer/SKILL.md
ls src/.hermes/skills/ol-localizer/SKILL.md
```

**Test JSON output (machine-readable for agents):**
```bash
# Single file
python -m ol_cli translate-md input.md -c config/default.yaml -s en -t zh -o output/ --json

# Batch (agents can parse summary from output)
python -m ol_cli translate-batch ./docs/ -c config/default.yaml -s en -t zh -o output/ --json
```

Expected JSON output (single):
```json
{"success": true, "input_file": "input.md", "output_file": "output/input.md", "source_lang": "en", "target_lang": "zh"}
```

Expected JSON output (batch):
```json
{"success": true, "duration_seconds": 12.5, "total_files": 10, "succeeded": 9, "failed": 1}
```

**Run skill tests:**
```bash
pytest tests/test_opencode_skill.py tests/test_hermes_skill.py -v
```

**Verify --json flag in help:**
```bash
python -m ol_cli translate-md --help | grep json
```

---

## Validation Master Plan

A comprehensive validation master plan for OL is available in the Omni Suite docs at `../docs/OL_VALIDATION_MASTER_PLAN.md`. It covers **17 user questions** across **79 executable scenarios** in the scenario-per-question format (user question → executable scenarios → binary verdict):

| Part | Focus | Questions |
|------|-------|-----------|
| 1 | Core Translation Pipeline (MD + XLIFF) | Q1-OL — Q4-OL |
| 2 | Quality Gates & LQA | Q5-OL — Q6-OL |
| 3 | MCP Surface Mastery (20 MCP tools) | Q7-OL |
| 4 | Agent-as-User Workflows | Q8-OL — Q9-OL |
| 5 | CLI Surface Mastery | Q10-OL |
| 6 | Error & Boundary Matrix | Q11-OL — Q12-OL |
| 7 | Production Validation | Q13-OL |
| 8 | **Real LLM API Configuration & E2E Tests** | Q14-OL — Q17-OL |

**Part 8 (Q14-OL — Q17-OL)** tests the full pipeline with **real LLM APIs** (no FAKE_LLM):
- **Q14-OL**: Configure real API keys and verify connectivity
- **Q15-OL**: Translate and verify quality with real LLM (quality gates)
- **Q16-OL**: Full E2E pipeline with real APIs (MD + XLIFF paths)
- **Q17-OL**: Diagnose and self-heal API configuration issues

**How to use:**
1. Open `../docs/OL_VALIDATION_MASTER_PLAN.md` (from the Suite root)
2. Pick a user question from the table of contents
3. Execute each scenario as a CLI command or Python snippet
4. Record the actual result and derive a binary verdict

For Part 8 scenarios, unset `OMNI_TEST_FAKE_LLM` and configure real API keys first. Each scenario includes expected output and cost warnings.

## License

MIT