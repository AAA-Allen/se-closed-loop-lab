# 独立于大模型的自动化软件工程控制系统方案（八环基准）

> **核心定位**：执行层直接复用 **Codex / Antigravity / Claude Code** 等 Agent Harness；控制器（`se-loop`）是**零外部 API、文件系统优先、独立于具体大模型**的自动化软件工程控制系统。Agent 只需知道：当前任务、可改范围、必须满足的约束、缺什么证据、下一步允许动作。

---

## 一、八环状态机（已写入 `se_loop/lifecycle.py` 并接入 `engine.py`）

```text
① INTAKE (需求接入与定界)
        ↓
② DESIGN (方案设计与评审)
        ↓
③ CONTRACT (开发契约与验收冻结)
        ↓
④ IMPLEMENT (隔离开发)  ◄──────────┐
        ↓                          │
⑤ VERIFY (独立测试与代码评审) ─────┘ (仅 IMPL_ERROR 且未超预算)
        ↓ (须显式 RELEASE 授权)
⑥ RELEASE (合入、发布与恢复)
        ↓
⑦ ATTEST (运行态与业务验收)
        ↓
⑧ EVOLVE (归因、回归与经验沉淀)
        ↓
    下一轮开发
```

### 十类失败分流路由（禁止所有失败都盲目回④改代码）

| `FailureClass` | 路由去向 | 策略 |
| :--- | :--- | :--- |
| `IMPL_ERROR` | ④ `IMPLEMENT` | 仅在剩余预算内重试（脱敏语义反馈） |
| `DESIGN_FLAW` | ② `DESIGN` | 立即升级重新设计（如破坏公共签名） |
| `BAD_ORACLE` | ③ `CONTRACT` | 立即升级重冻契约（如空测试或预检失败） |
| `SPEC_CONFLICT` | ① `INTAKE` | 人工澄清需求矛盾 |
| `ENV_ERROR` | ⑤ `VERIFY` | 重建环境/变基后重验（如 `base_sha` 漂移） |
| `FLAKY_TEST` | ⑤ `VERIFY` | 独立复测定性 |
| `WRONG_TARGET` | ⑥ `RELEASE` | 阻断发布并重绑目标 |
| `PROD_INCIDENT` | ⑥ `RELEASE` | 先恢复服务，再归因 |
| `TAMPER_OR_AUTH` | 终止熔断 | **首轮即终止、清 worktree、保留证据、禁止重试** |
| `MISSING_EVIDENCE` | 暂停转人工 | 补证或人工复核 |

### 五类 `TaskKind`（统一生命周期，按任务换验收）

| `TaskKind` | 当前状态 | 验收策略 |
| :--- | :--- | :--- |
| `BUGFIX` | ✅ **已实现** | 独立基线回归全绿 + 目标冻结测试单独失败（Fail-to-Pass） |
| `FEATURE` | ✅ **已实现** | 独立基线回归全绿 + 新功能验收测试单独失败 |
| `REFACTOR` | ⏳ **未实现（显式拒绝）** | 规划：前后行为等价 + 复杂度不升 |
| `PERFORMANCE` | ⏳ **未实现（显式拒绝）** | 规划：同条件配对 `AB/BA` + `EB-t` 序贯检验 |
| `MAINTENANCE` | ⏳ **未实现（显式拒绝）** | 规划：依赖/配置兼容性矩阵与构建烟测 |

---

## 二、已实现能力 vs 规划能力（严格区分，不夸大）

### ✅ 已实现（均在 `se-closed-loop-lab` 经 WSL2 测试验证）

1. **核心包与接入形态**：`se-loop 0.1.0`（零第三方运行时依赖、`pyproject.toml`、`se-loop` CLI、`se-loop-mcp` stdio 服务、`skills/se-loop/SKILL.md`、`se-loop install`）。
2. **八环状态机接入**：`se_loop/lifecycle.py` 定义 `Stage` / `TaskKind` / `FailureClass` / `Actor` / `transition_stage()`，已真实接入 `se_loop/engine.py`（未授权不得跨过 `RELEASE`；未实现 `TaskKind` 显式拒绝）。
3. **三大可信性断点修复（`prepare/check` 与 `run_closed_loop` 共用）**：
   - **独立 Fail-to-Pass 校验**（`verify_task_precondition`）：先单独跑 `tests/regression`，再单独跑 `tests/frozen/<file>`；杜绝“旧测试失败、新测试本来就过”误准入。
   - **篡改首轮立即熔断**（`evaluate_round_with_routing`）：`G1` 失败或检测到 `eval/exec` 即刻短路停跑后续门禁，直接回滚清理并落盘升级单，即便仍有重试预算。
   - **临时整合提交预验证 + `base_sha` 漂移检查**（`integrate_verified_patch`）：先在候选分支提交并跑完最终回归，合并前再次核对 `main HEAD == base_sha`；漂移或最终验证失败时，`main` SHA 严格保持不变。
4. **状态恢复与防重放**：
   - 跨重启恢复工单与重试预算持久化（不可重置）。
   - 重复调用 `check` 严格幂等（不重复合入）。
   - 失败证据保存在 `.se-loop/escalations/`，`worktree` 清理后仍可追溯。
   - `.se-loop/.gitignore = *`，防止 `git add .` 误提交隐藏 Oracle。
5. **六道门禁与经验草稿**：`G1` 锁测试、`G2` 限范围与硬编码、`G3` 静态卫生、`G3B` 公共契约/嵌套/复杂度/死路径、`G4` 隐藏随机 Oracle + `tests_executed > 0`、`G5` 零作者自述审查、语义反馈去旧行号、Mode-B OKS `drafts/`（含 `scope`、`trust_level`、`valid_time`、`relates_to`、`read_count: 0`）。

### ⏳ 规划能力（尚未实现，下一阶段按优先级推进）

1. **强物理隔离裁判**：将 `G4` 隐藏 Oracle 与 HMAC 密钥迁至独立权限用户或 `Auto-research` 断网 Docker 盲审环境（当前 `.se-loop/judge/` 仍为同机逻辑隔离）。
2. **`G5` 独立无上下文子会话盲审**：在确定性 AST 审计之上补齐 Content Check → Claim Check 双步匿名评审。
3. **其余 3 类 `TaskKind` 验收器**：`REFACTOR`（等价性）、`PERFORMANCE`（`AB/BA` + `EB-t`）、`MAINTENANCE`（兼容性矩阵）。
4. **② `DESIGN` 阶段独立架构评审卡**与**⑥ `RELEASE` 阶段 CI/CD 部署/回滚适配器**（对接 `flow-controller` 只读四跳核验与外部授权执行器）。
5. **⑧ 真实闭环验证**：打通 `drafts/ → 人工审批 → OKS wiki/ → 下一轮自动 recall`，并用 **独立延后维护题（`Future Pass@K` & `Token Tax`）+ `Editor Swap` + `read_count`** 量化是否真进化。
6. **通用仓库接入与多服务故障谱**：脱离 `distshop` 仿真，扩充 Outbox 双写漂移、Saga 补偿失败、并发丢失更新（CAS）。

---

## 三、第一单真实 Dogfood 需求（已登记，暂未实现）

- 登记文件：[dogfood-001-flow-ambiguous-continuation.json](file:///D:/AAA-My-project/se-closed-loop-lab/intake/dogfood-001-flow-ambiguous-continuation.json)
- 目标仓库：`flow-controller`（不破坏 `eval-v1-frozen`）
- 任务类型：`FEATURE`
- 需求摘要：解决 `flow_investigate` 在流水线重名（`ambiguous`）安全停止后，用户明确选定候选仍需 Agent 手动重组多次工具调用的问题——支持安全持久化待确认调查状态、校验目标绑定与防串单、接受用户确认后继续原调查并返回诊断结果。
- 当前状态：**`REGISTERED_NOT_STARTED`（等待本轮控制器验收完成后再正式启动）**。

---

## 四、来源与设计依据

- 本机已有资产：`flow-controller`、`se-closed-loop-lab`、`Auto-research`、`OKS`、`agent-core`、`oh-my-devops`。
- 外部论文与定时雷达（详见 `OKS-knowledge-base/drafts/` 12/15–12/22）：`SpaghettiCodeBench`、`Clicking the Past (arXiv:2612.33907)`、`Waiting for Gödel (2612.06167)`、`Recurva (2612.29132)`、`StackEvolve (2612.16914)`、`Group Evolution (2612.00750)`、`FEAL (2612.25628)`、`Stale Instructions (2611.09802)`、`RepoNorm (2610.07757)`、`EvoGraph (2612.28888)`、`CertMem (2612.24625)`、`StateGraph (2611.02912)`、`post-graph-rag (2612.14093)`。
