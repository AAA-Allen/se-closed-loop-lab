# `dogfood-004` 交付回执 — 堵住两条提前停止路径并接通 `EV_UNIT_REGRESSION` 自动回执

- 工单：[intake/dogfood-004-receipt-binding.json](../intake/dogfood-004-receipt-binding.json)
- 核心变更：
  - [se_loop/evidence_planner.py](../se_loop/evidence_planner.py)：`git diff --name-status -z` 完整文件清单（保留删除/重命名旧新路径、二进制、未跟踪文件）+ `requirements*.txt`/`constraints*.txt` 路由至 `EV_PY_COMPAT_MATRIX` + `intake/*.json` 保持 `OPAQUE` + 严格校验 `candidate_digest` 与 `receipt_sha256`
  - [se_loop/evidence_runner.py](../se_loop/evidence_runner.py)：`se-loop verify-evidence` 执行真实测试、解析 `tests_executed`、签发绑定候选状态的 `receipt.json`，并自带测试执行期间工作树变更检测（`candidate_mutated_during_run`）
  - [.github/workflows/mcp-wiring-selftest.yml](../.github/workflows/mcp-wiring-selftest.yml)：`verify-extras` 增加 `fetch-depth: 0`
- 本地测试：**`46 passed in 50.44s`**（其中 [test_evidence_planner.py](../tests/test_evidence_planner.py) **9/9**）

## 一、两条提前停止路径与回归证据

| 问题 | 修复后行为 | 回归用例 |
| :--- | :--- | :--- |
| 删除含公共函数模块 / 纯重命名 / 改二进制 → `files_changed=[]`, `STOP_NO_ACTION` | 全部出现在 `files_changed`（保留旧新路径），删除/重命名触发 `EV_PUBLIC_API_COMPAT` + `EV_UNIT_REGRESSION`，二进制进入 `opaque_files` 触发 `ABSTAIN_INSUFFICIENT_CONTEXT` | `test_git_delete_rename_and_binary_are_never_stop_no_action` |
| `requirements.txt` 误判为文档 | 触发 `EV_PY_COMPAT_MATRIX` | `test_requirements_txt_is_not_treated_as_docs` |
| 裸义务 ID / 篡改 / 失败 / 零测试 / 换候选仍放行 | 分别按 `bare_id_not_bound_to_candidate`、`receipt_integrity_mismatch`、`failed_execution`、`zero_tests_executed`、`stale_candidate_digest` 拒绝并保留 `missing` | `test_bare_ids_tampered_failed_and_zero_test_receipts_are_rejected` |
| **同 `HEAD` 两次改动核心验收场景** | 改 1 → `verify-evidence --worktree` 产回执 → `STOP_VERIFIED`（exit 0）；改 2（未提交、同 `HEAD`）→ 旧回执显式标为 `stale_candidate_digest` → `CONTINUE_VERIFY`（exit 1）；重跑后恢复 `STOP_VERIFIED`（exit 0） | `test_two_edit_invalidation_scenario_same_head_worktree` |

## 二、三组历史回放（绑定各自 `candidate_digest`）

- `flow-controller` `aebc913..7cd3b2f`（`58a3ecfe1aa0`）：`EV_MCP_WIRING_LIVE` → `EV_PUBLIC_API_COMPAT` → `EV_CONCURRENCY_LEASE_RACE` → `EV_UNIT_REGRESSION`
- `flow-controller` `7cd3b2f..3d58300`（`85947de85170`）：新增 `EV_PERSISTENCE_LEGACY_MIGRATION`
- `se-closed-loop-lab` `70d1d02..bc4a7a3`（`931b1c932614`）：`EV_MCP_WIRING_LIVE`、`EV_PUBLIC_API_COMPAT`、`EV_UNIT_REGRESSION`、`EV_PY_COMPAT_MATRIX`、`EV_CI_WORKFLOW_RUN` + `OPAQUE: intake/dogfood-002-mcp-wiring-blindspots.json`

## 三、诚实边界

- 当前仅 **`EV_UNIT_REGRESSION`** 接通了自动执行签收回执；`EV_MCP_WIRING_LIVE`、`EV_PERSISTENCE_LEGACY_MIGRATION`、`EV_CONCURRENCY_LEASE_RACE`、`EV_PY_COMPAT_MATRIX`、`EV_CI_WORKFLOW_RUN`、`EV_PUBLIC_API_COMPAT` 的执行器尚未接入，继续显式保持 `missing`。
- `receipt_sha256` 是**防误改完整性校验**（非带密钥 HMAC / 外部签名）：它能防止旧回执错配或无意编辑，若要防恶意自签仍需外部密钥或 CI 签名。
