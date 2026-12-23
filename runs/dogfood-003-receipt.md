# `dogfood-003` 交付回执 — `evidence-planner` 确定性序贯验证规划原型

- 工单：[intake/dogfood-003-evidence-planner.json](../intake/dogfood-003-evidence-planner.json)
- 实现：[se_loop/evidence_planner.py](../se_loop/evidence_planner.py) + `se-loop plan-evidence`
- 测试：[tests/test_evidence_planner.py](../tests/test_evidence_planner.py)（6/6），本地全量 **`43 passed in 46.55s`**

## 一、三组真实历史提交回放（未修改业务仓）

| 历史区间 | 规划器识别的风险面 | 排出的必补验证义务（按 `risk / cost` 排序） |
| :--- | :--- | :--- |
| `flow-controller` `aebc913..7cd3b2f`（`dogfood-001`） | `executable_code`, `mcp_tool_surface`, `public_api_contract`, `state_concurrency` | **`EV_MCP_WIRING_LIVE` (3.0)** → `EV_PUBLIC_API_COMPAT` (2.0) → **`EV_CONCURRENCY_LEASE_RACE` (1.5)** → `EV_UNIT_REGRESSION` (1.0) |
| `flow-controller` `7cd3b2f..3d58300`（`dogfood-001 repair`） | + `persistence_schema` | **`EV_MCP_WIRING_LIVE` (3.0)** → `EV_PUBLIC_API_COMPAT` (2.0) → **`EV_CONCURRENCY_LEASE_RACE` (1.5)** → **`EV_PERSISTENCE_LEGACY_MIGRATION` (1.5)** → `EV_UNIT_REGRESSION` (1.0) |
| `se-closed-loop-lab` `70d1d02..bc4a7a3`（`dogfood-002`） | `deploy_or_ci`, `executable_code`, `mcp_tool_surface`, `public_api_contract`, `python_compat` | **`EV_MCP_WIRING_LIVE` (3.0)** → `EV_PUBLIC_API_COMPAT` (2.0) → `EV_UNIT_REGRESSION` (1.0) → **`EV_PY_COMPAT_MATRIX` (1.0)** → **`EV_CI_WORKFLOW_RUN` (0.667)**（并如实标记 `OPAQUE: intake/dogfood-002-mcp-wiring-blindspots.json`） |

## 二、相比 `probes.py` 的关键改进

- **不再用正则猜“有没有 Bug”**，而是从 AST / 结构化路径识别**改动触及了哪些风险面**，再映射到可核验的证据义务。
- **修复注释 / docstring / `help=` 误触发**：`test_comment_docstring_and_help_text_do_not_trigger_persistence_obligations` 已锁定（`ALTER TABLE` / `BEGIN IMMEDIATE` 写在注释、docstring、`@click.option(..., help=...)` 中均不触发数据库或并发义务）。
- **显式停止与拒答规则**：`STOP_NO_ACTION`（纯文档/测试）、`STOP_VERIFIED`（全部义务已核验）、`CONTINUE_VERIFY`（返回最高 VOI 的 `next_best_action`）、`ABSTAIN_INSUFFICIENT_CONTEXT`（遇到未知/二进制文件 fail-closed）。

## 三、诚实局限（下一阶段待突破）

- **仍依赖人工维护的 7 条义务目录**：对**历史没见过的新盲区**（比如当年第一次漏掉 `enum` 删值），它目前只会给出 `EV_MCP_WIRING_LIVE`，还不能凭空发明第 8 条新验证维度。
- **`intake/*.json` 被标成 `OPAQUE`**：这是 fail-closed 的合理保守行为，但后续可以把工单/快照目录纳入显式分类，减少误拒答噪音。
- **尚未验证“证据回执自动签收”**：当前 `--evidence` 接收的是义务 ID 列表 JSON，下一步应让 `se-loop check` / `mcp-wiring` / GitHub Actions 自动产出**带哈希绑定的验证回执**，直接喂给 `plan-evidence` 实现真正闭环停止。
