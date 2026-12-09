# 凭据坏了怎么办（无 key / 401 / 429 / 超时）

> `AGENTS.md` 有 200 行硬顶（C3），处置表下沉到这里，入口只留一行指针。

| 症状 | 系统行为 | 怎么修 |
|:--|:--|:--|
| `Do you have ZHIPU_API_KEY set? [y/N]: Aborted.` | 非 TTY 下 `ol init` 交互提问被中止（rc=1） | 用 `ol init --non-interactive <bool>`，或先把 key 写进环境/config |
| `ol doctor` 的 `[FAIL] env vars resolve` | 引用的 `${VAR}` 在环境里不存在 | 按 `ol doctor` 打印的变量名逐个 `export`；`ol inspect-config` 能看到解析后的 `config_path` |
| HTTP `401` / `invalid api key` | 该 provider 条目失效并冷却，不会无限重试 | 换 key；确认 key 与 `base_url` 同源 |
| `429` / `rate limit` | **链内自动退避重试**（实测出现过一次 429，重试后跑完） | 持续 429 ⇒ 等 ~60s，或把该 provider 的 priority 调后、换成额度更宽的模型 |
| 连接超时 / refused | 该 provider 判死，尝试下一档 | 查 `base_url`；`127.0.0.1` 指本机，不是容器外 |
| `untranslated: N/M` 里 N 不为 0 | 有段落没译出来 | 看 stderr 的逐段报错；先修根因（key/限流），再用同样的入参重跑 |

## 实测基线

干净房间（空 `HOME`）+ 本机 OpenAI 兼容端点：

```bash
ol translate-md in.md -s zh -t en -o out
# rc=0 / 148s / untranslated 0/29
```

推理模型冷启动慢是正常现象（第一段可能等 60–90s），不是卡死。
