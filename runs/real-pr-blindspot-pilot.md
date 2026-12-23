# 真实提交盲区摸底报告（本地多仓 + 外部开源仓 `pallets/click`）

- 外部仓库采集状态：`cloned_pallets_click_depth_150`
- **`fix/revert` 队列**（系统采样、未挑题）：触发 **`1/30`**
- **`docs/chore/style/test` 对照队列（测误报 FPR）**：触发 **`0/28`**

## 一、专有探针回放 `flow-controller` 真实缺陷链

| 提交区间 | 探针 | 实际命中 |
| :--- | :--- | :--- |
| `aebc913 -> 7cd3b2f` | `probe_host_wiring (old 6-tool Codex config)` | `['HOST_WIRING_MISSING_TOOL:flow_continue']` |
| `aebc913 -> 7cd3b2f` | `probe_cross_enum_dispatch (evidence.py@7cd3b2f)` | `['CROSS_ENUM_MISSING_OPERATION:continue']` |
| `7cd3b2f -> 3d58300` | `probe_persistence_risk` | `['PERSISTENCE_UNVERIFIED_MIGRATION:schema_migration']` |
| `3d58300 -> 8820922 (fixed)` | `probe_persistence_risk` | `[]` |

## 二、跨仓 `probe_persistence_risk` 触发明细（仅列命中项）

| 仓库 | 队列 | Commit | 提交摘要 | 命中探针 |
| :--- | :--- | :--- | :--- | :--- |
| `Auto-research` | `fix` | `5bd9883` | Fix BoolQ comparison protocol and guarded study driver | `['PERSISTENCE_UNVERIFIED_MIGRATION']` |

## 三、诚实结论与人工复核
- **三个历史真实缺陷全中、修复后清零**：在 `flow-controller` 的 `dogfood-001` 真实提交链上，`probe_host_wiring` 命中缺失的 `flow_continue`、`probe_cross_enum_dispatch` 命中 `evidence.py@7cd3b2f` 漏掉的 `continue`、`probe_persistence_risk` 命中 `7cd3b2f → 3d58300` 未测试的 `ALTER TABLE` 迁移，并在补测后的 `3d58300 → 8820922` 清零（注意：这是同源历史回放，证明回归覆盖，不代表泛化召回率）。
- **对照队列误报率**：`docs/chore/style/test` 采样 **`0/28`** 误报。
- **跨仓 `fix` 队列唯一命中为人工复核误报**：`Auto-research@5bd9883` 命中的是只读校验语句 `PRAGMA table_info(...)`，不是 schema 迁移。已在 `se_loop/probes.py` 中移除裸 `PRAGMA table_info` 触发规则并补充单测锁定，防止后续扰民。
- **采样域局限（关键）**：
  - `pallets/click` 是纯 CLI 库（无 SQLite、无 MCP、无宿主白名单），因此 `0/10` 属于**领域不匹配**，不能证明外部无盲区。
  - `OKS@4e4843b`（`_file_lock`）与 `OKS@ffccef1`（FTS5 原子刷新）本身已附带并发测试，未触发属正常；当前试点未在外部 **SQLite / MCP / 状态机租约** 类开源仓上验证泛化召回率。
  - `mutmut` 变异测试仍未运行（受限于 WSL2 侧 PyPI/代理不可达且 v3 依赖 Linux `fork`）。
- 完整逐条采样记录见 [real-pr-blindspot-pilot.json](./real-pr-blindspot-pilot.json)。
