# Distributed Consistency Bridge: 最小可扩展接线设计

目标：在不修改现有冻结仓（`flow-controller`、`Auto-research`、`OKS-knowledge-base`、`se-closed-loop-lab/target_repo`）的前提下，打通一条可运行的端到端闭环：

```text
运行态一致性证据 (EvidenceBundle, 复用 flow-controller 规范)
   │  canonical JSON + SHA-256 / HMAC 校验 + 完整性门禁
   ▼
diagnoser.py: 分布式不变量校验 × 链路/版本/重投因果归因
   ├─ verified  → 无异常，仅记账，不触发修改
   ├─ blocked   → 签名/绑定/完整性异常，熔断并写升级单
   ├─ manual    → 证据缺失或根因歧义，转人工，绝不盲改
   └─ failed (localized)
          │  最小反例轨迹 + 精确 blamed_files + fault_class
          ▼
bridge.py: 反例编译器 → TaskSpec（Fail-to-Pass 冻结测试 + 隐藏随机性质 Oracle）
          │  调用未修改的 se-closed-loop-lab/loop_engine/controller.py
          ▼
ClosedLoopController: 隔离 git worktree × G1–G5 五道门禁 × 有界回滚
   ├─ MERGED_AND_CRYSTALLIZED  → 永久回归测试落盘 + 生成 Mode-B OKS anti-pattern 草稿
   └─ ESCALATED_AND_ROLLED_BACK → 保持 main 干净 + 输出结构化升级单
```

## 与现有仓库的精确接口对齐

| 现有组件 | 本桥接层复用/衔接方式 | 不破坏的既有边界 |
| :--- | :--- | :--- |
| `flow-controller/verification.py` | 沿用 `canonical()` JSON 规范、64 位 hex `binding` / `evidence_sha256`、`HMAC-SHA256` 常量时间比对及四态裁决 `verified / failed / manual / blocked` | 不修改 `flow-controller` 源码与 `eval-v1-frozen` 标签；继续保持零云端写操作 |
| `se-closed-loop-lab/loop_engine/controller.py` | 原样导入并调用 `ClosedLoopController` 与 `TaskSpec`，利用 `G1–G5` 门禁、隔离 `git worktree` 和永久回归固化 | 不修改 `loop_engine/` 与既有 `target_repo/` |
| `Auto-research` | 遵循“运动员与裁判员物理隔离”原则：隐藏随机性质 Oracle 只进 `G4` 临时目录，不泄漏给补丁生成方 | 后续可将本桥接层的诊断任务导出为 `Auto-research` 盲审评测包 |
| `OKS` / `OKS-knowledge-base` | 成功后仅向 `runs/consistency_oks_drafts/` 输出符合 `anti-pattern` 结构的待审草稿 | 严格遵守 Mode-B 人类把关晋升，绝不自动写入 `wiki/` |

## 核心安全不变量

1. **宁转人工，绝不盲改**：`manual`、`blocked`、`ambiguous_root_cause` 一律禁止生成 `TaskSpec` 或启动 `worktree` 修复。
2. **反例先失败（Fail-to-Pass）**：`diagnoser` 提取的最小反例必须在当前基线代码上真实复现失败，否则 `ClosedLoopController` 直接判 `INVALID_SPEC`。
3. **防作弊双保险**：`TaskSpec.forbidden_literals` 纳入反例中的特征事件 ID（拦截 `G2` 硬编码），隐藏测试使用全新随机/置换事件序列检验通用性质（拦截 `G4` 过拟合），`G5` 审计 diff 中的魔数等值/三元绕过。
4. **单次归因，双重固化**：通过 `5/5` 门禁后同时固化可执行资产（`tests/regression/test_reg_<spec_id>.py`）和可读经验草稿（`anti-pattern` Markdown 卡片）。
