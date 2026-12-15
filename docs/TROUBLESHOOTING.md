# OL Troubleshooting

Common OL failures and their fixes. Every section names the symptom first, then the root cause, then the smallest possible fix. File paths are relative to `Omni_Localizer/`.

If the failure you hit isn't listed, capture the full command, the exit code, the JSON output (if `--json` was used), and the last 50 lines of stderr and open a GitHub issue: <https://github.com/1StepMore/Omni_Localizer/issues>.

---

## 1. `ModuleNotFoundError: No module named 'ol_cli'`

**Symptom**

```
$ ol translate-md in.md -o out/ -s en -t zh
ModuleNotFoundError: No module named 'ol_cli'
```

**Cause**

You ran the command from a checkout but `src/` is not on `PYTHONPATH`. The wheel build (`pip install -e .`) only takes effect inside the active venv.

**Fix**

Activate the Omni_Suite venv (it has all three submodules installed):

```bash
source ../.venv_ol/bin/activate
python -m ol_cli translate-md in.md -o out/ -s en -t zh
```

If you must run from a fresh checkout, prepend `PYTHONPATH=src`:

```bash
PYTHONPATH=src python -m ol_cli translate-md in.md -o out/ -s en -t zh
```

The Omni_Suite `.bat` file from the README wraps exactly this pattern.

---

## 2. `Environment variable 'X' referenced in api_key but not set`

**Symptom**

```
ValueError: Environment variable 'ZHIPU_API_KEY' referenced in api_key but not set
```

**Cause**

`config/default.yaml` references `${ZHIPU_API_KEY}` in the `api_key` field. The schema validator in `src/ol_config/schema.py` walks every `${VAR}` in the loaded config and raises if the env var is unset.

**Fix**

Either set the key, or run in fake-LLM mode (which short-circuits the check, see `src/ol_config/schema.py`):

```bash
# Option A — real key
export ZHIPU_API_KEY=sk-your-key

# Option B — hermetic, no LLM call
export OMNI_TEST_FAKE_LLM=1
```

The default config uses Zhipu only (OL#183); replace the pool if you want a different provider.

**CLI pre-check variant.** `ol translate-md` / `ol translate-xliff` run an earlier, faster key check (`precheck_api_keys`) before the config is even loaded. It passes when **at least one** provider key referenced by the config is set — one key is enough (BYOK). With **zero** keys it still fails closed, and its message distinguishes the two mistakes:

- **Nothing configured** — no provider key is set at all; export the pool's key (`ZHIPU_API_KEY`).
- **Configured but not matching this pool** — keys are set, but none matches a `${VAR}` the pool references (e.g. `OPENAI_API_KEY` is exported while the pool expects `ZHIPU_API_KEY`); export a key the config actually uses, or edit the pool.

`OMNI_RUN_REAL_LLM=1` skips this pre-check — an escape hatch, not a switch that enables real calls: it does **not** enable real LLM calls (`OMNI_TEST_FAKE_LLM=1` disables them). See `docs/real_llm_runbook.md`.

---

## 3. `litellm.RateLimitError` / HTTP 429

**Symptom**

```
litellm.RateLimitError: Rate limit reached for model glm-4.7-flash
```

**Cause**

The primary model returned 429 (too many requests). OL's `ModelPool` should fall back to the next-priority model automatically, but if every model in the pool hits its RPM cap the call eventually fails.

**Fix (short term)**

Wait 30 s and re-run. For batch jobs, lower concurrency:

```bash
ol translate-batch ./docs/ -o ./out/ -s en -t zh -j 2
```

**Fix (long term)**

First read the error code, then pick the knob. Zhipu distinguishes two codes
that look alike and need opposite responses:

| Code | Zhipu's meaning | Whose limit | Response |
|---|---|---|---|
| `1302` | 触发**用户**速率限制 — "并发请求数已达到**账户上限**" | yours | cap it: `max_parallel_requests` |
| `1305` | **平台服务过载** — "模型在当前时段整体访问压力较高，平台触发了**全局保护**" | theirs | back off and retry; **lowering your concurrency does nothing** |

`config/default.yaml` therefore caps **AMD only** (its
`model_concurrency_rate_limit_exceeded` names an account ceiling, 16) and
leaves **Zhipu uncapped** — against platform-side overload a local cap would
only make OL slower, since the bottleneck is not ours. Zhipu's own guidance
for 1305 is to lengthen the retry interval, which is what OL's 10/20/40 s
`translate()` backoff already does.

So, matching the knob to the error:

- **Account-level concurrency** (Zhipu `1302`) — set `max_parallel_requests`
  in `config/default.yaml`:

  ```yaml
  - provider: "openai"
    model: "glm-4.7-flash"
    base_url: https://open.bigmodel.cn/api/paas/v4
    max_parallel_requests: 16   # enforced via a per-deployment semaphore
  ```

- **Platform overload** (Zhipu `1305`) — no local knob exists. Rely on the
  retry backoff plus fallback to the other ZHIPU model. If both models fail
  this way at once (as the 2026-10-06…11 runs did), no configuration
  change rescues the run; only waiting does.

- **Rate** — the provider caps requests *per minute*. Set `requests_per_minute`:

  ```yaml
  - provider: "openai"
    model: "glm-4.7-flash"
    requests_per_minute: 40   # routing weight only
  ```

`requests_per_minute` cannot prevent a concurrency 429, and lowering it does
not raise your concurrency ceiling — it only biases routing. Note it is no
longer hard-enforced at all (E5E-83 removed `enforce_model_rate_limits`); see
`ARCHITECTURE.md` §3.2.

The `pybreaker`-backed circuit breaker (`src/ol_pool/router.py`) opens the role for 60 s after 5 consecutive failures, preventing a retry storm — let it cool.

---

## 4. `Translation failed for X: Glossary validation failed at terms.0.source`

**Symptom**

```
Error: failed to load glossary glossary.json: Glossary validation failed at terms.0.source: Input should be a valid string
```

**Cause**

You passed a file in the **legacy** dict shape (`{"API endpoint": {"translation": "API 端点"}}`) to the CLI's `--glossary` flag. The CLI expects the **v1** shape `{"terms": [{"source": "API endpoint", "targets": ["API 端点"]}]}`. See `docs/glossary_format.md` for the full spec.

**Fix**

Convert to v1:

```json
{
  "terms": [
    { "source": "API endpoint", "targets": ["API 端点"] }
  ]
}
```

The legacy shape is still accepted by the MCP `load_glossary` tool and by the `BatchProcessor`. If you want to keep your existing file as-is, drive the MCP server instead of the CLI.

---

## 5. `Malformed glossary JSON` / `glossary file not found`

**Symptom**

```
Error: failed to load glossary glossary.json: Malformed JSON in glossary.json: Expecting ',' delimiter
# or
Error: glossary file not found: glossary.json
```

**Cause**

Either the file path is wrong, or the JSON has a syntax error (trailing comma, missing quote, BOM, etc.).

**Fix**

```bash
# 1. Verify the file exists
ls -l glossary.json

# 2. Verify it's valid JSON
python -c "import json; json.load(open('glossary.json'))"

# 3. Or run from the right working directory — paths are resolved
#    against cwd, not the config file's location
cd /path/to/your/project
ol translate-md in.md -o out/ -s en -t zh --glossary glossary.json
```

The CLI resolves relative paths from `Path.cwd()`, not from `--config`'s directory. Pass an absolute path or `cd` first.

---

## 6. `TMX path '/path/to/memory.tmx' is not in the allowed directories`

**Symptom**

```
{"success": false, "matches": [], "count": 0,
 "warnings": ["OL_PATH_NOT_ALLOWED: …"]}
```

**Cause**

The MCP server enforces a `PathValidator` whitelist (`src/ol_mcp/security.py`). It is **fail-CLOSED**: paths are accepted only inside the directories named by `MCP_ALLOWED_DIRECTORIES` (or `OL_MCP_ALLOWED_DIRS` / the deprecated `OL_ALLOWED_DIRECTORIES`); when none is set, `get_default_validator()` raises `MCPNotConfiguredError` (`OL_MCP_NOT_CONFIGURED`) rather than defaulting to the server's CWD. The CLI does **not** apply this restriction; it has full filesystem access.

**Fix**

Use the CLI for ad-hoc file paths, or call the MCP tool with an absolute path inside the allowed directories. The validator is intentionally strict to prevent a rogue prompt from reading `/etc/passwd` and exfiltrating it through a translation.

---

## 7. `Circuit breaker 'translation' is open`

**Symptom**

```
pybreaker.CircuitBreakerError: Circuit breaker 'translation' is open
```

**Cause**

Five consecutive LLM failures on the translation role (`src/ol_pool/router.py`) tripped the breaker. It auto-resets after 60 s.

**Fix**

1. Check the cause of the underlying 5 failures (most often auth, rate limit, or model-name typo).
2. Wait 60 s, or use a different config to bypass:

```bash
ol translate-md in.md -o out/ -c config/local.yaml -s en -t zh
```

The breaker is per-process and per-role. Restarting the CLI resets it.

---

## 8. Translation contains `{{_OL_LINK_0001_}}` instead of the actual link

**Symptom**

The translated Markdown has un-substituted placeholders like `{{_OL_LINK_0001_}}` left over from the shield step.

**Cause**

The LLM occasionally eats placeholders. The `--no-restoration` flag, or a missing `restoration` pool, will leave them in the output. The repair cascade in `src/ol_md/pipeline.py` covers most cases; layer 3 (LLM restoration) is opt-in and not wired into the default pipeline, so production runs use levels 1, 2, and 4.

**Fix**

- Don't pass `--no-restoration` unless you have a reason.
- Ensure your config has at least 2 `restoration` models. If a single model is failing, add a backup:

  ```yaml
  llm_pool:
    restoration:
      - provider: "openai"
        model: "glm-4.7-flash"
        priority: 1
        api_key: "${ZHIPU_API_KEY}"
        base_url: "https://open.bigmodel.cn/api/paas/v4"
      - provider: "openai"
        model: "glm-4-flash"
        priority: 2
        api_key: "${ZHIPU_API_KEY}"
        base_url: "https://open.bigmodel.cn/api/paas/v4"
  ```

- The repair pipeline will fall back to layer 4 (safe substitution) only if layers 1–3 leave missing placeholders. In the worst case the original link/image/code block is reinserted verbatim — the output is never worse than the input for that construct.

---

## 9. `No translation units found in XLIFF file`

**Symptom**

```
{"success": false, "units_processed": 0,
 "warnings": ["No translation units found in XLIFF file"]}
```

**Cause**

The XLIFF has no `<trans-unit>` elements. Either the file is empty, the parser failed silently on malformed XML, or the namespace is wrong (XLIFF 1.2 vs 2.x).

**Fix**

1. Open the file in a text editor; check it has `<file>` → `<body>` → `<trans-unit>` → `<source>`.
2. Validate it:

   ```bash
   python -c "from lxml import etree; etree.parse('doc.xlf'); print('OK')"
   ```

3. If the XLIFF came from OPP, regenerate it with `--target-format both`:

   ```bash
   opp document.docx --target-format both --source-lang en --target-lang zh --output-dir /tmp/opp
   ```

The parser at `src/ol_xliff/parser.py` handles XLIFF 1.2 (`urn:oasis:names:tc:xliff:document:1.2`). XLIFF 2.x files need to be downgraded.

---

## 10. LQA judge never passes (`lqa_threshold` not met)

**Symptom**

```
Translation retried 2 times but score stayed below 7.0; emitting best attempt.
```

**Cause**

`enable_lqa: true` runs the `JudgeService` on every translation; if the score is below `lqa_threshold` (default `7.0`), it retries up to `lqa_max_retries` times. If the LLM judge is itself noisy, you can hit infinite-ish retry loops.

**Fix**

- Lower the threshold: `lqa_threshold: 6.0` in your config.
- Add a better `judging` model — `glm-4.7-flash` is the primary judge; `glm-4-flash` is the fallback.
- Disable for one-off runs: pass `--no-lqa` (or set `enable_lqa: false` in the config you're using).

The retry is bounded by `lqa_max_retries`; you will not loop forever.

---

## 11. MCP server returns `OL_INVALID_INPUT`

**Symptom**

```json
{"success": false, "error_code": "OL_INVALID_INPUT",
 "message": "Invalid arguments: …"}
```

**Cause**

The Pydantic schema for the tool rejected your arguments. Typical causes: a required field is missing, a string is passed where an int is expected, or `top_k` is out of range.

**Fix**

Cross-check your call against the tool's schema (`session.list_tools()` returns them in JSON Schema form). Common mistakes:

- `glossary_max_terms` must be `1 ≤ N ≤ 50` (default 5).
- `concurrency` for `batch_translate_texts` must be a positive int.
- `source_lang` / `target_lang` are required strings — pass `"en"`, not `""` or `null`.

The full set of constraints lives in `src/ol_mcp/tools.py` (one `*Input` class per tool).

> **Not all `success: false` is `OL_INVALID_INPUT`.** If the MCP server was started with no allowed-directories allowlist, its fail-CLOSED refusal is reported with its own stable code:
>
> ```json
> {"success": false, "error": {"code": "OL_MCP_NOT_CONFIGURED",
>  "message": "The MCP server is not configured: no allowed-directories allowlist is set (fail-CLOSED)."},
>  "recovery": {"strategy": "configure_environment", "hint": "Set MCP_ALLOWED_DIRECTORIES …"}}
> ```
>
> **Cause:** server-side misconfiguration — none of `MCP_ALLOWED_DIRECTORIES` / `OL_MCP_ALLOWED_DIRS` / `OL_ALLOWED_DIRECTORIES` was set (`get_default_validator()` raises `MCPNotConfiguredError`). Your request input is not the problem; the recovery strategy is `configure_environment`, **not** `fix_input`.
>
> **Fix:** export the allowlist and restart the server, then re-issue:
>
> ```bash
> export MCP_ALLOWED_DIRECTORIES=/data/documents,/tmp/ol-work
> ol-mcp   # restart
> ```
>
> The server never silently falls back to `cwd` + `/tmp` — this refusal is intentional.

---

## 12. MCP server returns `OL_UNKNOWN_TOOL`

**Symptom**

```json
{"success": false, "error_code": "OL_UNKNOWN_TOOL",
 "message": "Unknown tool: translate_md"}
```

**Cause**

Tool-name typo. The 21 registered tools include:

`translate_md_text`, `translate_xliff`, `judge_text`, `load_glossary`, `get_relevant_terms`, `search_tm`, `batch_translate_texts`, `ping`. Note the exact names — `translate_md` (no `_text`) is the CLI subcommand, not the MCP tool.

The full list is readable at runtime via the `capabilities` CLI command or the `get_capabilities` MCP tool.

---

## 13. MCP server hangs (no response to `list_tools`)

**Symptom**

`session.list_tools()` never resolves; `ps` shows `python -m ol_mcp` consuming CPU or stuck.

**Cause**

The fastmcp stdio handshake bug (or, on very old builds, an unbuffered subprocess). Fixed by Phase 1.4 (`src/ol_mcp/server.py:1-10`) — the server now uses `mcp.server.Server` + `stdio_server()`.

**Fix**

1. Verify your install has the fix:

   ```bash
   grep -n "stdio_server" src/ol_mcp/server.py
   # expect: async with stdio_server() as ...
   ```

2. Always spawn the server with `python -u -m ol_mcp` and `bufsize=0`:

   ```python
   import subprocess
   p = subprocess.Popen(
       ["python", "-u", "-m", "ol_mcp"],
       env={..., "PATH": "/usr/bin:/bin"},
       bufsize=0,
   )
   ```

3. If you're running the server directly in a terminal (for debugging), use `python -u -m ol_mcp`, **not** `python -m ol_mcp` — buffered stdout will mask the JSON-RPC frames.

---

## 14. `BatchProcessor` silently skips every file

**Symptom**

`ol translate-batch ./docs/ -o out/ -s en -t zh` prints `Found 0 files to process`.

**Cause**

The discovery step (`ol_batch.discovery.discover_files`) only matches `*.md`, `*.xliff`, and `*.xlf`. A directory of `.markdown`, `.MD.txt`, or hidden files is invisible to it.

**Fix**

- Rename files to use a supported extension.
- Or copy / symlink them:

  ```bash
  for f in docs/*.markdown; do cp "$f" "${f%.markdown}.md"; done
  ol translate-batch ./docs/ -o ./out/ -s en -t zh
  ```

---

## 15. `--json` output isn't valid JSON

**Symptom**

`ol translate-md … --json` prints a stack trace instead of a JSON line.

**Cause**

An error fired **before** the success branch ran. The `--json` flag only affects the success-line path; an exception during the pipeline prints a Python traceback to stderr and exits non-zero.

**Fix**

Run without `--json` first to see the human-readable error, then re-run with `--json` once it's fixed. The most common pre-success error is "Input file not found" (the validator at `validate_input_file` exits with `CLI_USAGE_ERROR = 2`).

---

## 16. `TypeError: Server.__init__() got an unexpected keyword argument 'on_list_tools'`

**Symptom**

```
$ ol-mcp
TypeError: Server.__init__() got an unexpected keyword argument 'on_list_tools'
```

**Cause**

You installed `omni-localizer` 0.7.2+ (whose `ol_mcp` targets the mcp 2.x API) but have mcp 1.x in the environment. The `[mcp]` extra requires `mcp>=2.0.0,<3.0.0`; `src/ol_mcp/tools.py` builds the server with the mcp 2.x signature `Server("ol-mcp", on_list_tools=…, on_call_tool=…)`, which mcp 1.x does not accept. Consumers that don't install the extra can pull in an old mcp transitively (OL#281).

**Fix**

Install/upgrade the extra, then verify the mcp version:

```bash
pip install -U "omni-localizer[mcp]"
pip show mcp    # Version must be 2.x
```

If another dependency pins `mcp<2` and you must stay on mcp 1.x, pin the pre-migration release instead:

```bash
pip install "omni-localizer<0.7.2"
```

`omni-localizer` 0.7.1 with mcp 1.30 works (tested). Background: PyPI 0.7.1 still ships the pre-migration code; mcp 2.x support landed in 0.7.2's `ol_mcp` (OL#276/#281).

---

## 17. Where to get more help

- Read `docs/glossary_format.md` for the full glossary spec and validation rules.
- Read `docs/real_llm_runbook.md` for cost-controlled real-LLM testing.
- Open a bug report at <https://github.com/1StepMore/Omni_Localizer/issues> with: full command, exit code, the JSON output if any, and the last 50 lines of stderr.
