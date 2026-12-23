# 领域匹配外部开源仓盲测报告

## 一、仓库采集状态

| 仓库 | 状态 | fix | control | pickaxe `ALTER TABLE` | pickaxe `BEGIN IMMEDIATE` |
| :--- | :--- | :---: | :---: | :---: | :---: |
| `simonw/sqlite-utils` | `ok` | 15 | 10 | 3 | 2 |
| `simonw/datasette` | `ok` | 15 | 10 | 5 | 2 |
| `jlowin/fastmcp` | `ok` | 15 | 10 | 0 | 0 |
| `modelcontextprotocol/python-sdk` | `ok` | 15 | 10 | 0 | 1 |

## 二、汇总触发率（未挑题）

- **Cohort A — `fix/revert/bug/race/lock/migrat/schema`**：触发 **`0/60`**
- **Cohort A — `docs/chore/style/typing/test/ci` 对照队列（FPR）**：触发 **`0/40`**
- **Cohort B — `-S 'ALTER TABLE'` 命中队列**：触发 **`0/8`**
- **Cohort B — `-S 'BEGIN IMMEDIATE'` 命中队列**：触发 **`0/5`**

## 三、全部命中明细（供人工逐条判 TP / FP）

| 仓库 | 队列 | Commit | 文件 | 探针 | 命中片段 |
| :--- | :--- | :--- | :--- | :--- | :--- |
| — | — | — | — | — | （无命中） |

## 四、零命中根因诊断（关键发现）
对 `pickaxe` 队列的 9 个代表性提交做了逐行只读拆解：

| 提交 | 命中代码行数 | 抑制关键词 | 真实原因判定 |
| :--- | :---: | :--- | :--- |
| `python-sdk@c1e6ce9` | 1（真实 `db.execute("BEGIN IMMEDIATE")`） | `lease, interrupted, concurrent` | **真阴性**：该 PR 确实自带了租约/中断/并发测试 |
| `sqlite-utils@f726ea4` | 1（**注释** `# Since SQLite 3.25 ALTER TABLE...`） | `legacy, alter table` | **隐患暴露**：正则误扫了注释，仅因测试里恰好有 `alter table` 才未误报 |
| `sqlite-utils@5d123f0` | 8（含 **docstring 和 `--help` 文案** + 1 条真实 `ALTER TABLE`） | `alter table` | **隐患暴露**：正则混扫 docstring/CLI 帮助文本 |
| `datasette@02fba10` | 1（**docstring** `The part of a CREATE TABLE...`） | `alter table` | **隐患暴露**：正则误扫 docstring |
| `sqlite-utils@b702a51`, `509d87b`, `0c369a4`; `datasette@b5277f0`, `312f41b` | 0 | — | 命中位于测试/文档/删除行，非新增业务代码 |

## 五、诚实结论与方法边界
- **误报控制**：Cohort A 对照队列 `0/40` 零误报；Cohort B 唯一真实 SQLite 写事务（`python-sdk@c1e6ce9`）被正确识别为已有测试。
- **泛化召回率极低（`0/60`）**：`sqlite-utils@e3fcd09`、`datasette@a384ab4`、`fastmcp@15de9c8`、`python-sdk@9d5ac14` 等真实修复涉及语义/状态/缓存竞争，不含窄字面量关键词（`ALTER TABLE` / `BEGIN IMMEDIATE` / `SET state='RUNNING'`）。
- **正则扫描的真实缺陷**：`probe_persistence_risk` 当前基于文本行正则，会误把注释、docstring、CLI `help=` 文案当成 SQL 变更；下一步必须改为 **AST 作用域扫描**（只检查调用参数/非注释文档字符串外的 SQL 表达式）。
- `probe_host_wiring` 需要目标仓库对应的宿主配置（如 Codex `config.toml`），本次外部仓库盲测未虚构配置，未计入外部召回率。
- `probe_cross_enum_dispatch` 目前仅扫描仓根目录 `*.py` 中的 `data['operation'] in (...)` 与 `save(..., 'op')` 形式，对外部仓无泛化命中。
- 完整 JSON 见 [oss-domain-blindtest.json](./oss-domain-blindtest.json)。
