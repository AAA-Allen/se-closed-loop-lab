# 拿来主义实测报告：现成开源工具 vs `flow-controller` 真实提交链

> 测试对象：`D:\AAA-My-project\flow-controller` 的真实演化提交链（`aebc913 → 7cd3b2f → 3d58300 → 8820922`，全部在独立只读临时克隆 `.tmp-bench/` 中执行，**原仓库零改动**）。
> 实装环境：`D:\AAA-My-project\se-closed-loop-lab\.venv-tools`（`griffe 2.5.0`、`diff-cover 12.0.0`、`coverage 7.18.0`、`hypothesis 6.177.3`、`pytest 9.2.0`）。
> 未测项：`mutmut` 因 WSL2 侧 PyPI/代理超时且 `mutmut` v3 依赖 Linux `fork`，本轮**未执行**。

---

## 一、实测结果总表

### 1. `griffe` 公共 API 破坏性变更检测（替代手写 `G3B` 签名检查）

| 提交区间 | `flow` | `mcp_server` | `evidence` | 耗时 | 对比手写 `G3B` |
| :--- | ---: | ---: | ---: | ---: | :--- |
| `aebc913 → 7cd3b2f` | **0** | **0** | **0** | `1.11s` | 手写初版曾误报 `investigate`、`save` 签名破坏；`griffe` **零误报** |
| `7cd3b2f → 3d58300` | **0** | **0** | **0** | `1.10s` | 零误报 |
| `3d58300 → 8820922` | **0** | **0** | **0** | `1.05s` | 零误报 |
| `aebc913 → 8820922` | **0** | **0** | **0** | `1.02s` | 零误报 |

### 2. `coverage --branch` + `diff-cover`（仅看 Diff 新增/修改行的真实覆盖率）

| 提交区间 | 测试结果 | `diff-cover` 覆盖率 | 未覆盖行数 | 耗时 | **直接击中的真实历史缺陷** |
| :--- | :--- | ---: | ---: | ---: | :--- |
| `aebc913 → 7cd3b2f` | `111/111 PASS` | **`76%`**（`flow.py 74.1%`） | `37 / 155` | `3.61s` | **精确标红 `flow.py:261-262`**（`except Problem: ... gets=0`）——正是独立一审 P1！ |
| `7cd3b2f → 3d58300` | `115/115 PASS` | **`86%`**（`flow.py 85.1%`） | `15 / 115` | `3.28s` | **精确标红 `flow.py:78`**（`ALTER TABLE pending_investigations ADD COLUMN ...`）——正是独立二审 P0（旧库迁移重置 `PENDING`）！ |
| `3d58300 → 8820922` | `117/117 PASS` | **`94%`**（`flow.py 94.1%`） | `1 / 17` | `3.14s` | 仅剩 `flow.py:243`（`has_event` 自愈分支）未覆盖 |
| `aebc913 → 8820922` | `117/117 PASS` | **`81%`**（`flow.py 79.4%`） | `41 / 221` | `3.18s` | 仍可见 CLI `_dispatch_cli` 等边界行未覆盖 |

*(关键原始未覆盖行摘录：)*
- `7cd3b2f flow.py:261-262`: `except Problem as exc:` → `result = dict(..., gets=0)`
- `3d58300 flow.py:78`: `db.execute(f"ALTER TABLE pending_investigations ADD COLUMN {name} {ddl}")`

---

## 二、哪些“现成工具”仍然抓不住？（真正属于我们的 20% 差异化）

| 真实缺陷（源自 `dogfood-001` 两轮复核） | `griffe` | `diff-cover` | 为什么漏掉 / 谁才能抓住 |
| :--- | :---: | :---: | :--- |
| `investigate/save` 新增可选默认参数不误报 | ✅ 零误报 | — | 直接复用 **`griffe`** |
| `7cd3b2f` `gets=0` 异常处理从未测到 | — | ✅ **直接标红** | 直接复用 **`diff-cover`** |
| `3d58300` `ALTER TABLE` 迁移分支从未测到 | — | ✅ **直接标红** | 直接复用 **`diff-cover`** |
| `7cd3b2f` Codex `~/.codex/config.toml` 白名单漏 `flow_continue` | ❌ | ❌ | **跨边界宿主/配置连通性探针**（我们的核心 20%） |
| `7cd3b2f` `evidence.py:116` 漏 `"continue"` | ❌ | ❌ | **跨模块枚举/操作契约测试** |
| `7cd3b2f` 崩溃中断无状态机恢复 | ❌ | ❌ | **故障注入 / `Hypothesis` 状态机测试** |
| `3d58300` `RUNNING` 并发误判 `INTERRUPTED` | ❌ | ❌ | **租约/并发交错语义探针** |

---

## 三、工程裁决（马上就能做减法）

1. **立刻砍掉手写签名解析**：用 `griffe`（`1.0s`、零误报、ISC 协议）替代 `se_loop/gates.py` 里手写的 `_extract_public_signatures` / `_is_signature_compatible`。
2. **立刻接入 `coverage --branch` + `diff-cover`**（`3.2s`、Apache-2.0）：作为默认 PR 门禁，直接把“**115/115 全绿但新写的迁移/异常分支一行没跑**”当场亮红灯！
3. **集中火力只自研现成工具盲的 2 块**：
   - ① **基线隔离重放 + 失败分层裁决**；
   - ② **风险触发专项探针**：*旧快照迁移回放*、*租约/中断恢复*、*新增工具/路由 ↔ 宿主配置连通性*。
4. **后续补齐**：修复 WSL2 侧 PyPI/代理后，再把 **`mutmut`（增量变异测试）** 与 **`Hypothesis`（状态机测试）** 并入对照表。
