# Dogfood-001 方案设计（Stage ② `DESIGN`）：`flow-controller` 重名续接

> 状态：**`AWAITING_DESIGN_APPROVAL`**（未修改 `flow-controller` 任何代码，待人工拍板后进入 ③ `CONTRACT` → ④ `IMPLEMENT`）
> 任务类型：`FEATURE`
> 目标仓库：`D:\AAA-My-project\flow-controller`（基准提交 `aebc913`，保护 `eval-v1-frozen` 不变）

---

## 一、现状与痛点（源码核实）

- [flow.py:100-149](file:///D:/AAA-My-project/flow-controller/flow.py#L100-L149) 的 `investigate()` 在 `resolve()` 返回 `ambiguous` 时安全停止并记账；
- [flow.py:171-173](file:///D:/AAA-My-project/flow-controller/flow.py#L171-L173) 入账时主动剥离了 `pipeline_id` / `name` / `candidates` / `run_id` / `latest_run_id`，导致**没有任何已校验的续接状态**；
- [resolve.py:94-96](file:///D:/AAA-My-project/flow-controller/resolve.py#L94-L96) 仅返回前 `SHOW=5` 个候选（本地别名场景仅含 `pipeline_id`，不含 `name`）；
- [mcp_server.py:123-126](file:///D:/AAA-My-project/flow-controller/mcp_server.py#L123-L126) 在 `eval_arm`（`B`/`C`）模式下严格锁定仅暴露 `flow_diagnose` 和 `flow_verify`。

---

## 二、最小侵入方案设计

### 1. 修改范围（Strict Blast Radius）
- **`allowed_paths`**：`["flow.py", "mcp_server.py"]`（仅 2 个文件）
- **不动**：`resolve.py`、`recent.py`、`kernel.py`、`verification.py`、`evidence.py`、`semantic.py`、`eval-v1-frozen`

### 2. SQLite 新增 `pending_investigations` 表（`open_db()`）

```sql
CREATE TABLE IF NOT EXISTS pending_investigations(
    event_id TEXT PRIMARY KEY REFERENCES events(id),
    edition TEXT NOT NULL,
    catalog_binding TEXT NOT NULL,
    resolved_by TEXT NOT NULL,
    focus TEXT NOT NULL,
    polls INTEGER NOT NULL,
    model_enabled INTEGER NOT NULL,
    candidates_json TEXT NOT NULL,  -- 仅存已校验的 pipeline_id 字符串数组（≤5），不存 query/name/日志
    created_ms INTEGER NOT NULL,
    expires_ms INTEGER NOT NULL,    -- 默认 TTL: 15 分钟 (900_000 ms)
    chosen_pipeline_id TEXT,
    resolved_event_id TEXT
);
```

- **隐私与最小化**：严格遵循 `flow.py` 既定脱敏纪律，不保存明文 `query`、流水线 `name` 或原始日志。
- **单向信任继承**：`edition`、`focus`、`polls`、`model_enabled` 全部从服务端持久化行读取，**不允许客户端在续接时覆盖**。

### 3. 逻辑抽取与 `continue_investigation()`

1. 将 `investigate()` 中“已锁定唯一 `pipeline_id` → 校验 `binding` → `Recent.list_runs` → `Flow` → `diagnose()`”抽成共享内部函数 `_run_pipeline_investigation()`，避免重复代码。
2. `investigate()` 命中 `ambiguous` 时，在同一 SQLite 事务内写入 `events` 与 `pending_investigations`。
3. 新增 `continue_investigation(db, event_id, pipeline_id, *, advisor=None, now_ms=None)`，按顺序执行 **Fail-Closed 检查（任一失败零网络请求）**：
   1. `event_id` 格式（32 位 hex）且存在于 `pending_investigations`，否则 `blocked / unknown_pending_investigation`；
   2. `now_ms <= expires_ms`，否则 `blocked / expired_pending_investigation`；
   3. 若 `resolved_event_id` 非空：
      - `chosen_pipeline_id == pipeline_id` → 幂等返回 `decision="already_continued"` + `continued_event_id`（零额外 GET、不新建重复事件）；
      - 否则 → `blocked / continuation_conflict`（防串单/篡改切换目标）；
   4. `pipeline_id` 必须精确在 `candidates_json` 内，否则 `blocked / candidate_not_in_pending_set`；
   5. 重新计算 `Resolver(edition).binding` 必须等于 `catalog_binding`（防跨组织/Region 漂移），否则 `blocked / target_mismatch`；
   6. **先原子占位再调外部只读接口**：`UPDATE pending_investigations SET chosen_pipeline_id=?, resolved_event_id=? WHERE event_id=? AND resolved_event_id IS NULL`（防并发双续接）；`rowcount != 1` 时按第 3 条重判；
   7. 新建诊断事件（带 `continued_from=event_id`），复用 `_run_pipeline_investigation()` 返回标准脱敏诊断结果。
   *(注：若原 `model_enabled=True` 且调用方传入本地模型回调 `advisor`，则延续原模型策略；不接收客户端覆盖开关。)*

### 4. MCP 工具与 CLI 接口

- **新增 MCP 工具 `flow_continue`**（`advisory=False`，`annotations={"readOnlyHint": True}`，`additionalProperties: False`）：
  - `required`: `["event_id", "pipeline_id"]`
  - **仅日常模式暴露**（日常工具数 `6 → 7`）；`eval_arm`（`B`/`C`）模式严格维持 `2` 工具（`flow_diagnose`、`flow_verify`）。
- **新增 CLI 子命令**：`flow.py continue EVENT_ID PIPELINE_ID`

---

## 三、待冻结验收用例（Stage ③ `CONTRACT` 草案，全离线 Mock）

1. **正常续接**：`ambiguous`（2 候选）→ `continue(event_id, cand2)` → 继承原 `edition`/`focus`/`polls`/`resolved_by` 并返回诊断，`continued_from=event_id`，且原 `events` 仍不含 `name`/`candidates`。
2. **未列出/伪造候选**：`continue(event_id, "999999")` → `blocked / candidate_not_in_pending_set`（0 GET）。
3. **过期拦截**：`now_ms > expires_ms` → `blocked / expired_pending_investigation`（0 GET）。
4. **未知任务**：随机 32 位 hex → `blocked / unknown_pending_investigation`（0 GET）。
5. **幂等与防冲突**：同一 `pipeline_id` 二次调用 → `already_continued`（0 GET，无重复事件）；换另一个候选二次调用 → `blocked / continuation_conflict`（0 GET）。
6. **作用域漂移**：`edition`/组织 ID 变化 → `blocked / target_mismatch`（0 GET）。
7. **MCP 参数与实验隔离**：`flow_continue` 拒绝 `edition` / `focus` / `local_model` 等额外参数；`Server(eval_arm="B"|"C")` 仍只列 `flow_diagnose` 和 `flow_verify`。
8. **基线回归**：`flow-controller` 现有 `unittest` 套件全绿（`tests_executed > 0`）。

---

## 四、开放决策（请人工拍板后进入 ③ `CONTRACT`）

1. **默认 TTL**：`15 分钟`（`900_000 ms`）是否合适？
2. **被 `truncated=true` 截断的候选（第 6+ 个）**：是否坚持严格拒绝不在已展示 5 个候选内的 `pipeline_id`？（推荐：**严格拒绝**，防止盲猜未展示目标。）
3. **执行方式**：批准后，由我在 `flow-controller` 的独立 `git worktree` 分支上以真实 Harness 方式完成 ③→④→⑤ 闭环并汇报验收结果（不碰 `eval-v1-frozen`、不强推主干）。
