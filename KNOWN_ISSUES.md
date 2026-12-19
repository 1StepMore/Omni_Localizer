# KNOWN_ISSUES — Omni_Localizer

本文件只回答一个问题：**某个能力格子为什么不跑**（skip / ⛔）。bug 走 issue，不写这里。
每条都带**复发判据** —— 一旦条件成立，说明这条已过期，必须回来把它删掉。

## 能力格子不跑：当前 0 条

- 依据：2026-12-10 的 451 格 CLI 矩阵 + 2026-12-11 的 201×2（CLI/MCP）矩阵里，归属本仓的 skip/⛔ 格 = 0。
  83 个 ⛔ 已逐格归属到：`Omni_Re_Formatter/KNOWN_ISSUES.md`（52）· `e2e-test-suite/KNOWN_ISSUES.md`（3）·
  `AutoMedia/docs/dev/KNOWN_ISSUES.md`（19）· `AutoInfo/docs/dev/KNOWN_ISSUES.md`（9）。
  逐格全表：`00-Records/dev-assets/portfolio/agent化整改/26-⛔归属表-20261212.md`。
- 触发条件：矩阵里出现**归属本仓**的 skip / ⛔ ⇒ 就在本文件加一行，写清「格 · 类别 · 文件:行号 · 复发判据」。

## 收尾不做（设计整理，不在 demo 范围）

| # | 事项 | 为什么不做 | 复发判据 |
|--:|:--|:--|:--|
| OL#255 | `ol_mcp/translate_file.py` 与 `omni_suite/cli.py` 两份 OPP→OL→ORF 编排实现 | 设计整理（enhancement），非 demo 不可用；跨仓链 ch-1..ch-4 当前绿 | 两份实现之一被删/统一成一份 ⇒ 删本行 |
