# `dogfood-002` 交付回执 — `mcp-wiring` 三个盲区与 Python 3.10 兼容性修复

- 工单：[intake/dogfood-002-mcp-wiring-blindspots.json](../intake/dogfood-002-mcp-wiring-blindspots.json)
- 基线提交：`70d1d02`
- 本地测试：**`37 passed in 45.98s`**（`.venv-tools`，Python 3.12）
- 真实宿主复核：`se-loop mcp-wiring --strict --server flow --host config.toml -- ...` → `PASS | live_tools=7 | errors=0 | warnings=0`（`STRICT_EXIT=0`）

## 一、修复明细

| 编号 | 缺陷 | 修复 | 回归测试 |
| :--- | :--- | :--- | :--- |
| `MW-1` | 整个服务未注册仅 `warning`（PASS / exit 0） | 新增 `--strict`（CLI 与 `action.yml`），严格模式下 `HOST_MISSING_SERVER` 升级为 `error` 阻断 CI | `test_missing_server_warns_by_default_and_blocks_under_strict` |
| `MW-2` | `enabled=false` / `disabled=true` 静默放行 | 无论是否 `--strict`，均直接报 `HOST_SERVER_DISABLED`（`error`） | `test_disabled_server_always_fails_without_strict` |
| `MW-3` | 枚举删值、`const` 变更、联合类型收窄漏报 | 新增 `CONTRACT_ENUM_VALUE_REMOVED`（`error`）、`CONTRACT_CONST_CHANGED`（`error`）、`CONTRACT_ENUM_ADDED`（`warning`）、联合类型子集收窄报 `CONTRACT_PARAM_TYPE_CHANGED`（`error`）；新增枚举值保持放行 | `test_contract_diff_catches_enum_removal_const_change_and_union_narrowing` |
| `MW-4` | 声明 `>=3.10` 却直接 `import tomllib`（3.11+） | `pyproject.toml` 加入 PEP 508 条件依赖 `tomli>=2.0; python_version < '3.11'`；`mcp_wiring.py` / `probes.py` 安全回退，缺失时导入不崩溃且报明确错误；CI 增加 Python `3.10` 矩阵 | `test_python310_missing_tomllib_fails_gracefully` + CI `verify-extras` Python `3.10 / 3.12` |

## 二、诚实回答三个元问题

### 1. 控制器能否在开发前自动识别需要哪些验收证据？
- **还不能。** 这 4 个盲区（`HOST_MISSING_SERVER`、`enabled=false`、枚举删值、`tomllib` 3.10 兼容）全部由**人工独立故障注入审计**发现，不是 `se-loop` 自动推导出来的。
- 当前控制器能做的是：**在已知规则里执行确定性门禁**；**不能**自动从变更特征推导出“哪些新维度的反例还没测”。这正是下一阶段值得引入“证据缺口推导 + 序贯验证预算”的真正空白点。

### 2. Agent 能否在没有人工反复提醒的情况下完成修复？
- **能（在证据清单明确后）。** 收到 4 条具体反例后，Agent 一次性完成了需求登记、源码修复、PEP 508 依赖与 CI 矩阵配置、4 组反例回归测试、文档更新和本地 `--strict` 实测，未出现中途反复纠偏或伪造通过。

### 3. `dogfood-001` 沉淀的经验能否实际减少这一次的人工作业？
- **部分有效。** 本轮直接复用了 `dogfood-001` 的两类模式：① **BOM 编码处理**（`probes.py` 同步升级 `utf-8-sig`）；② **“先做故障注入反例，再跑真实宿主/真实 CI 验收”**的验证顺序，没有再只看单元绿灯就宣告完成。
- 但**未验证 OKS 自动召回收益**：本次并不是由 OKS 检索自动把经验注入给 Agent，而是延续在同一会话/手工流程里。
