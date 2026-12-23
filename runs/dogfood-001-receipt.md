# Dogfood-001 完整闭环收据（`CLOSED_LOOP_COMPLETED` @ `8820922`）

- **目标仓库**：`D:\AAA-My-project\flow-controller`
- **提交链**：`aebc913` → `7cd3b2f`（初版 `flow_continue`）→ `3d58300`（E2/中断/会话/计量修复）→ **`8820922`**（旧库迁移回填 + `RUNNING` 租约保护），已 `ff-only` 合入 `main`，工作区干净
- **冻结基线**：`refs/tags/eval-v1-frozen` → `c3f915eaa99ee24f6f58602e874a76f9650b37de`（未改动）
- **临时工作树与分支**：`.worktrees/dogfood-001`、`.worktrees/dogfood-001-repair`、`feat/dogfood-001`、`fix/dogfood-001-repair` 均已清理

## 最终验证总账

| 检查项 | 结果 | 实证 |
| :--- | :--- | :--- |
| **主干全量回归（9 套件）** | ✅ **117/117 PASS** | `Ran 117 tests in 2.211s — OK`（合入 `main @ 8820922` 后复跑） |
| **旧库迁移幂等回填** | ✅ PASS | `test_p0_legacy_schema_migration_backfills_completed_and_interrupted`（`COMPLETED`/`INTERRUPTED`/`PENDING` 正确恢复，0 额外 GET） |
| **`RUNNING` 租约保护** | ✅ PASS | `test_p0_running_request_within_lease_returns_in_progress_not_interrupted`（租约内同目标 `in_progress`、异目标 `continuation_conflict`、不误改 `INTERRUPTED`） |
| **E2 续查补证兼容** | ✅ PASS | `evidence.py:116` 允许 `continue` 执行 `expand()` |
| **跨会话隔离** | ✅ PASS | 每 MCP `Server()` 进程独立随机 `session_token`（库内仅存 SHA-256 `owner_hash`），异进程返回 `blocked / session_mismatch` |
| **异常 GET 计量** | ✅ PASS | `finally:` 累计真实已发 GET 数，不再归零 |
| **Codex 实际宿主注册** | ✅ **7 工具已生效** | `codex mcp get flow` 实测：`enabled_tools: flow_diagnose, flow_verify, flow_runs, flow_resolve, flow_expand, flow_investigate, flow_continue` |
| **主干 MCP stdio 实启验收** | ✅ PASS | 日常 7 工具、未知 ID `blocked / unknown_pending_investigation`（0 GET）、额外参数 `-32602`、`eval_arm B/C` 严格 2 工具 |

## 闭环覆盖的 5 项复核缺陷 + 2 项二审 P0
1. Codex 宿主 `enabled_tools` 缺少 `flow_continue` → **已修复并经 `codex mcp get flow` 实测验证**
2. 续查中断无状态机 → **已修复**（`PENDING → RUNNING → COMPLETED / INTERRUPTED`，`save()` 同事务原子置 `COMPLETED`）
3. `continue` 无法做 E2 补证 → **已修复**（`evidence.py:116`）
4. 跨会话/跨进程串单 → **已修复**（`session_token` SHA-256 绑定）
5. 异常请求 `gets` 失真归零 → **已修复**（`finally:` 累计）
6. 二审 P0：旧库迁移默认重置 `PENDING` → **已修复**（按 `resolved_event_id` 与 `events` 回填）
7. 二审 P0：运行中并发请求误标 `INTERRUPTED` → **已修复**（`RUNNING_LEASE_MS = 180_000`）

## 诚实边界与后续留待项
- 本轮未发起真实云效线上网络调用（仅验证本地离线单测、MCP stdio 子进程及 `codex mcp get flow` 注册状态）；下次打开新 Codex 会话即可实际使用 7 工具。
- 已知后续改进（非本单阻塞）：① 跨进程重启触发 `session_mismatch` 后的人工恢复/接管命令；② 将“持久化迁移 + 并发/时序语义”沉淀为 `se-loop` 通用验收策略；③ OKS 经验卡仍在 `drafts/`，待需要时人工审阅晋升。
