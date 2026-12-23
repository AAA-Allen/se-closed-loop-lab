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

| # | PR | 变更规模 | 锁定策略触发的义务 | 既有 CI check-runs（总数 / 去重名） | 非 `success/skipped` 项 | 相对既有 CI 机械记录 |
| :---: | :--- | :---: | :--- | :---: | :--- | :--- |
| 1 | `pytest#15718` | 4 文件 | `CORE`, `DOCTESTS`, `LINTING` (3) | 68 / 35 | `check(failure)` + 2 cancelled | **待核断言**（见同名运行记录） |
| 2 | `hf_hub#5656` | 36 文件 | 全部 5 条 (5) | 59 / 31 | `build_pr_documentation`, `api(3.10/3.15)`, `check_code_quality` | **待核断言** |
| 3 | `pytest#15717` | 7 文件 | `CORE`, `DOCTESTS`, `LINTING` (3) | 35 / 35 | 无 | **待核断言** |
| 4 | `pytest#15716` | 4 文件 | `CORE`, `DOCTESTS`, `LINTING` (3) | 34 / 34 | `pluggy(py310 ubuntu/win)` | **待核断言**（既有 CI 含 `pluggy` 矩阵） |
| 5 | `pytest#15714` | 3 文件 | `CORE`, `DOCTESTS`, `LINTING` (3) | 35 / 35 | `codecov/patch` | **待核断言** |
| 6 | `pytest#15713` | 4 文件 | `CORE`, `DOCTESTS`, `LINTING` (3) | 35 / 35 | 无 | **待核断言** |
| 7 | `hf_hub#5654` | 2 文件 (`sandbox.md`, `_sandbox.py`) | `BASE_IMPORT`, `STATIC_ALL`, **`CLI_REF_SYNC`**, `MYPY` (4) | 30 / 30 | `api(3.10/3.15 ubuntu/win)` | **疑似多余 1 项**：`docs/**` 粗粒度 glob 触发 `HF_CLI_REFERENCE_SYNC` |
| 8 | `hf_hub#5652` | 1 文件 (`hf_api.py`, merged) | `BASE_IMPORT`, `STATIC_ALL`, `MYPY` (3) | 31 / 31 | `build-windows(3.15, api)` | **待核断言**（策略未登记 `api` 测试集） |
| 9 | `hf_hub#5649` | 1 文件 (`cli/download.py`, merged) | `BASE_IMPORT`, `STATIC_ALL`, `CLI_REF_SYNC`, `MYPY` (4) | 27 / 27 | `Pin check`, `windows(3.10, transfer)` | **待核断言**（既有 CI 含 `Pin check`） |
| 10 | `hf_hub#5648` | 4 份翻译 README (merged) | `[]` (0) | 27 / 27 | `Pin check` | 纯文档未触发策略义务 |

## 三、核心统计与诚实结论

- **共触发验证义务**：**`31` 项**（两份锁定策略在 10 对冻结 SHA 上全部可复现）。
- **相对既有 CI 的增量捕获**：**机械对照中，尚未确认任何一项增量**（原始记录仅含 check-run 名称、状态与结论；如 `pytest#15718` 共有 68 条记录、35 个去重名称，`hf_hub#5656` 有 59 条 / 31 个去重名称。要认定 31 项义务是否分别被既有 CI 覆盖，还需核对具体 workflow 步骤或测试断言）。
- **疑似多余检查**：**`1` 项**（`hf_hub#5654` 的 `sandbox.md` 因 `docs/**` 触发 `HF_CLI_REFERENCE_SYNC`；是否有必要由独立维护者判定，机械回放未观察到其实际阻断交付）。
- **既有 CI 出现而锁定策略未登记的检查**：`pytest` 的多 OS / `pluggy` / `xdist` / `freeze` / `codecov` 矩阵；`hf_hub` 的 `api` / `transfer` 测试集与 `Pin check (SHA + comment)`。
- **当前进度与止损状态**：人工盲标 **0/10**（已打独立盲标包 `evidence-gate-10pr-blind.zip`，未暴露机械报告），前瞻日常任务 **0 单**；**协议止损条件仍待判定**。
- **下一步**：① 保留这 10 单供独立维护者盲标；② 将下一轮工程投入转向 **无 CI 的薄验证真实仓 `flow-controller`**，用 [prospective.csv](./prospective.csv) 实测每单人工催验次数与主动复核分钟数。
