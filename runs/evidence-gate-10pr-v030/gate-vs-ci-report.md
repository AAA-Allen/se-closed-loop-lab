# 10-PR 冻结样本 Gate vs 既有 CI 机械对照报告

> **诚实声明（盲法隔离）**：本报告对比的是 **已锁定外部策略（`f363942`）在冻结 `base_sha...head_sha` 上的机械触发结果** vs **GitHub API 实测的既有 CI check-runs**。
> 原 [blind-ballot.csv](./blind-ballot.csv) 保持 **0/10 未改动**，供后续独立人类维护者盲标；本报告中的定性判断属 **非独立 AI 复核**，不替代人类盲标。

- 样本清单：`sample.json`（SHA-256 `272b9ee5b65503d645c86dd254f7fec9db06fb90d450051c87c27bc18070dbc6`）
- 锁定策略：
  - `pytest-dev/pytest`：`156468f2c85a...`（4 条义务）
  - `huggingface/huggingface_hub`：`a973744659c3...`（5 条义务）
- 原始数据：[gate-vs-ci-raw.json](./gate-vs-ci-raw.json)（10/10 API 抓取零报错）

## 一、样本类别分布（如实披露）

- `pytest-dev/pytest`（5 个，全 open）：全部修改 `src/` + `testing/` + `doc/`/`changelog/`（日常 bugfix / feature / backport）。
- `huggingface/huggingface_hub`（5 个：2 open / 3 merged）：1 个 bot 更新推理类型、1 个 sandbox 实验、1 个 `hf_api.py` 单文件（无测试文件）、1 个 `cli/download.py` 单文件（无测试文件）、1 个翻译 README 文档修改。
- **目标盲区类别自然命中数**：数据库迁移 **0/10**、MCP 契约/白名单 **0/10**、`pyproject.toml`/`requirements*.txt` 依赖变更 **0/10**（按协议保留原槽位，未事后补抽替换）。

## 二、逐条对照表

| # | PR | 变更规模 | 锁定策略触发的义务 | 既有 CI check-runs 数 | 非 `success/skipped` 项 | 相对既有 CI 评价 |
| :---: | :--- | :---: | :--- | :---: | :--- | :--- |
| 1 | `pytest#15718` | 4 文件 | `CORE`, `DOCTESTS`, `LINTING` | 68 | `check(failure)` + 2 cancelled | **重合**（既有 CI 已跑全矩阵 + doctesting） |
| 2 | `hf_hub#5656` | 36 文件 | 全部 5 条 | 59 | `build_pr_documentation`, `api(3.10/3.15)`, `check_code_quality` | **重合**（既有 CI 已跑全部 5 条 + Windows/Ubuntu 全矩阵） |
| 3 | `pytest#15717` | 7 文件 | `CORE`, `DOCTESTS`, `LINTING` | 35 | 无 | **重合** |
| 4 | `pytest#15716` | 4 文件 | `CORE`, `DOCTESTS`, `LINTING` | 34 | `pluggy(py310 ubuntu/win)` | **重合**（既有 CI 反而多测了 `pluggy` 矩阵） |
| 5 | `pytest#15714` | 3 文件 | `CORE`, `DOCTESTS`, `LINTING` | 35 | `codecov/patch` | **重合** |
| 6 | `pytest#15713` | 4 文件 | `CORE`, `DOCTESTS`, `LINTING` | 35 | 无 | **重合** |
| 7 | `hf_hub#5654` | 2 文件 (`sandbox.md`, `_sandbox.py`) | `BASE_IMPORT`, `STATIC_ALL`, **`CLI_REF_SYNC`**, `MYPY` | 30 | `api(3.10/3.15 ubuntu/win)` | **误拦 1 项**：`docs/**` 粗粒度 glob 误触发 `HF_CLI_REFERENCE_SYNC` |
| 8 | `hf_hub#5652` | 1 文件 (`hf_api.py`, merged) | `BASE_IMPORT`, `STATIC_ALL`, `MYPY` | 31 | `build-windows(3.15, api)` | **重合/漏配**：策略未登记 `api` 测试集，既有 CI 已跑 |
| 9 | `hf_hub#5649` | 1 文件 (`cli/download.py`, merged) | `BASE_IMPORT`, `STATIC_ALL`, `CLI_REF_SYNC`, `MYPY` | 27 | `Pin check`, `windows(3.10, transfer)` | **重合**（既有 CI 额外查了 `Pin check`） |
| 10 | `hf_hub#5648` | 4 份翻译 README (merged) | `[]` | 27 | `Pin check` | **重合**（纯文档放行，无误拦） |

## 三、核心统计与诚实结论

- **相对成熟既有 CI 的新增有效覆盖（增量捕获）**：**`0 / 10`**。
- **策略粗粒度误触发**：**`1` 项**（`hf_hub#5654`：改 `docs/source/en/guides/sandbox.md` 误触发 `HF_CLI_REFERENCE_SYNC`）。
- **既有 CI 覆盖而锁定策略漏配的检查**：`pytest` 的多 OS / `pluggy` / `xdist` / `freeze` / `codecov` 矩阵；`hf_hub` 的 `api` / `transfer` 测试集与 `Pin check (SHA + comment)`。
- **对照止损标准**：未同时满足“增量 = 0 且误拦 ≥ 2”，但**增量确实为 `0/10`**——直接印证了先前判断：
  1. **对已经拥有 27–68 条成熟 CI 的头部开源仓**（`pytest`、`huggingface_hub`），外挂 `Evidence Gate` **几乎没有安装理由**。
  2. **真正值得装 `Evidence Gate` 的是另一类仓库**：CI 还很薄/不均匀、且由 Coding Agent 高频改代码的仓库（如 `flow-controller`、内部 Agent/MCP 服务、创业期业务仓）——那里**普通单测绿灯后，确实没人替你盯 `mcp-wiring`、旧库迁移、并发租约和 Python 3.10 兼容**。
- **后续若继续验证 ②**：不要再拿 `pytest`/`hf_hub` 这类重 CI 仓测增量，应改选 **AI 高频改代码的薄 CI 真实仓** 跑前瞻对照表 [prospective.csv](./prospective.csv)（主指标：每单人工催验次数、主动复核分钟数）。
