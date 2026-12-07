# Omni_Localizer · 翻译契约（条款卡 v1）

> OL 的判定层清单。OL 是流水线中段：OPP 提取完的文字到这里，译文再交给 ORF 重建格式。

## 规则

### R1 未翻译单元 → fail-closed（H2）

- **条款**：重试后仍有单元未翻译 ⇒ **删除部分产物**、`exit != 0`、错误里列出 unit id；只有显式 `--allow-untranslated` 才保留降级产物。
- **为什么**：混着原文的译稿看起来是成品，下游（发布/交付）无法分辨，坏结果会一路流出去。
- **代码**：`src/cli/translate_md.py`（`_untranslated_units` 判定后 `typer.Exit(PIPELINE_ERROR)`）。
- **测试**：未翻译相关用例 + `tests/test_cli_quality_gates.py`。

### R2 质量门只警告不阻断（H2，边界明确）

- **条款**：质量门（quality gates）发现问题 ⇒ 在输出里追加 warning，`exit 0`；**不阻断交付**。真正阻断的只有 R1。
- **为什么**：质量门的判据是启发式，误报率高；拿它当闸会把正常译稿卡死。而 R1 是确定性事实（有没有译文）。
- **代码**：`src/cli/_warning_extractor.py`、`src/cli/judge_text.py`、`src/ol_lqa/judge.py`。
- **测试**：`tests/test_cli_quality_gates.py`（md/xliff × 警告追加 / 关闭后无警告 / 缺配置用默认值）。

### R3 占位符必须保留（H2）

- **条款**：原文里的 `{{_OL_*_*}}` 占位符在译文里必须保留；缺失由 Restorer 补齐，补不上要报出来。
- **为什么**：占位符对应 ORF 重建格式时的锚点，丢一个就丢一段样式或图片位置。
- **代码**：`src/ol_restoration/`（`Restorer`、`extract_placeholders`）、`src/cli/translate_md.py::_apply_post_translate_restoration`。
- **测试**：`tests/test_restoration.py`、`tests/test_llm_restorer_interface.py`。

### R4 缓存不得让「假结果」进真实缓存（H3/H4）

- **条款**：测试或 FAKE_LLM 模式产生的译文，绝不能写进用户真实缓存 `~/.omni_cache/ol/`；缓存键必须包含影响译文的全部配置（模型、语言对、术语表、LQA 开关、frontmatter 开关、并发度）。
- **为什么**：这台机器上真出过事 —— `~/.omni_cache/ol.bak-20261017-2123-fakeLLM中毒`。缓存一旦被假译文污染，之后每次命中都是错的，而且看起来「很快、很成功」。
- **代码**：`src/cli/cache.py`。
- **测试**：`tests/test_e2e_132_poisoned_cache.py`、`tests/test_e2e_135_cache_llm_mode.py`、`tests/test_ol_cache.py`。

### R5 成功即意味着输出文件存在（H2）

- **条款**：打印 `Translated: ...` 之前，输出文件必须已写盘。当前实现靠 `write_text` 抛异常兜底（写失败 ⇒ 非零退出），属于隐式成立。
- **现状**：无显式 `exists()` 闸。**这是观察项不是缺口** —— 与 ORF 的差别在于 ORF 调的是外部进程（退出码 0 不代表写盘），OL 是自己写文件。
- **若将来改成调外部进程/异步写盘**：必须补显式闸，否则重演 ORF #122。
- **代码**：`src/cli/translate_md.py`（`write_text` 落盘后才打印 `Translated:`）。
- **测试**：`tests/test_ol_cli.py::test_translate_md_valid_input` —— **弱点**：只断言 `exit_code == 0` 和输出里有 `Translated`，没有断言输出文件存在且内容被翻译（P2 待加强）。

## 明确不做

| 项 | 结论 | 依据 |
|:--|:--|:--|
| 译文「好不好」的自动判定 | 只出 warning | 启发式误报高，阻断会卡死正常稿 |
| 自动重译直到质量门通过 | 不做 | 成本无上限（H5），且判据本身不可靠 |
