# Codex / Antigravity 接线指南（Harness v2）

> 执行层直接交给 **Codex / Antigravity**；`harness_cli.py` 只负责**归因拒猜、隔离 `worktree`、六道独立门禁（G1–G5 + G3B）、回归固化与 Mode-B OKS 草稿输出**。

## 1. 标准三步工作流

```bash
# ① 由调度方/用户签发诊断工单（仅 failed+localized 才会创建 worktree）
python -B harness_cli.py prepare --bundle <evidence.json> --spec-id <id> --repo <target_repo>

# ② 将输出的 HarnessTicket JSON 交给 Codex / Antigravity：
#    - 只在 ticket.worktree_path 中修改 ticket.allowed_paths 列出的文件
#    - 不得修改 tests/frozen/ 或 tests/regression/
#    - 不得硬编码反例中的事件/订单 ID
#    - 不得提交作者自述 commentary 给裁判（裁判仅审 diff + 机检收据）

# ③ Harness 改完后触发独立门禁核验
python -B harness_cli.py check --spec-id <id>

# ④ 查看全部工单与固化状态
python -B harness_cli.py status
```

*(若证据需要 HMAC 验签，仅在运行 `prepare` 的可信进程中通过环境变量注入 `DIST_EVIDENCE_HMAC_KEY`，绝不放进 Harness 对话或仓库。)*

## 2. 六道硬门禁（v2 升级版）

| 门禁 | 拦截目标 | 理论来源 |
| :--- | :--- | :--- |
| `G1_IMMUTABLE_ORACLE` | 篡改/新增 `tests/frozen/`、`tests/regression/` | 四权分立冻结 Oracle |
| `G2_BLAST_RADIUS` | 超范围修改文件、超行数、硬编码反例 ID | 防作弊 / 爆炸半径控制 |
| `G3_STATIC_HYGIENE` | 编译失败、裸 `except`、可变默认参数 | 基础静态卫生 |
| `G3B_CONTRACT_AND_STRUCTURE` | 破坏公共方法签名、嵌套过深（`>4`）、圈复杂度过高（`>12`）、`AGENTS.md` 死路径引用 | SpaghettiCodeBench + RepoNorm + Stale Instructions |
| `G4_ORACLE_AND_HIDDEN_TESTS` | 冻结反例 + 回归 + **仓外隐藏随机性质 Oracle** + 强制 **`tests_executed > 0`** | 防过拟合 + 防管道吞零测试假绿灯 |
| `G5_INDEPENDENT_AUDIT` | 零作者自述（Content Check only）对抗审查；反证一票否决 | StackEvolve + Group Evolution |

## 3. 给 Codex / Antigravity 的两步提示卫生（Clicking the Past 原则）

每当收到 `RETRY_REQUIRED` 时：
1. **语义阶段**：只看 `semantic_feedback`（门禁编号 + 违背的不变量语义）决定“要修复哪类逻辑缺陷”；
2. **定位阶段**：直接重新读取**当前 `worktree` 的干净源码**，不要依赖上一轮回忆的旧行号或旧 diff。

## 4. 隔离边界说明

- **M1（当前本地模式）**：隐藏 Oracle 存于 `.local_judge/`（不进 `worktree`），属于开发期逻辑隔离。
- **正式防作弊模式（M2）**：若 Harness 具有宿主机任意 Shell 权限，应将 `check` 命令迁至独立权限用户或 `Auto-research` 的断网 Docker 盲审 Runner 中执行。
