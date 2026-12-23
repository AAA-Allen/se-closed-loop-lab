"""Domain-matched external OSS blind test for se_loop.probes.

Targets 4 real Python OSS repos that actually exercise SQLite migrations,
concurrency/transactions, and MCP tool registration:
  - simonw/sqlite-utils
  - simonw/datasette
  - jlowin/fastmcp
  - modelcontextprotocol/python-sdk

Measures two strictly separated cohorts per repo:
  1. Unbiased recent commits (`fix/bug/revert` vs `docs/chore/style/typing/test/ci` control)
     for natural trigger rate and control FPR.
  2. Targeted `-S` scan (`ALTER TABLE`, `BEGIN IMMEDIATE`) to audit probe precision
     when diffs actually touch SQLite migrations or immediate write transactions.

Note: Shallow clones live transiently under .tmp-oss-blind/ on D: and are deleted
immediately after each repo finishes.
"""

from __future__ import annotations

import json
import os
import pathlib
import shutil
import stat
import subprocess
import sys

LAB_ROOT = pathlib.Path(__file__).resolve().parent.parent
if str(LAB_ROOT) not in sys.path:
    sys.path.insert(0, str(LAB_ROOT))

from se_loop.probes import probe_cross_enum_dispatch, probe_persistence_risk  # noqa: E402

TMP_DIR = LAB_ROOT / ".tmp-oss-blind"
REPORT_MD = LAB_ROOT / "runs" / "oss-domain-blindtest.md"
REPORT_JSON = LAB_ROOT / "runs" / "oss-domain-blindtest.json"

REPOS: list[tuple[str, str, int]] = [
    ("simonw/sqlite-utils", "https://github.com/simonw/sqlite-utils.git", 250),
    ("simonw/datasette", "https://github.com/simonw/datasette.git", 250),
    ("jlowin/fastmcp", "https://github.com/jlowin/fastmcp.git", 250),
    ("modelcontextprotocol/python-sdk", "https://github.com/modelcontextprotocol/python-sdk.git", 250),
]


def _rmtree(path: pathlib.Path) -> None:
    if not path.exists():
        return

    def _onexc(func, p, _exc):
        os.chmod(p, stat.S_IWRITE)
        func(p)

    shutil.rmtree(path, onexc=_onexc)


def _git(repo: pathlib.Path, *args: str, timeout: int = 30) -> str:
    proc = subprocess.run(
        ["git", "-C", str(repo), *args],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=timeout,
        check=False,
    )
    return proc.stdout


def _parse_log(out: str) -> list[tuple[str, str]]:
    rows: list[tuple[str, str]] = []
    seen: set[str] = set()
    for line in out.splitlines():
        if "\t" not in line:
            continue
        sha, subj = line.split("\t", 1)
        sha = sha.strip()
        if sha and sha not in seen:
            seen.add(sha)
            rows.append((sha, subj.strip()))
    return rows


def _sample_grep(repo: pathlib.Path, limit: int, pattern: str) -> list[tuple[str, str]]:
    return _parse_log(
        _git(
            repo,
            "log",
            f"-n{limit}",
            "--no-merges",
            "--extended-regexp",
            "--grep",
            pattern,
            "-i",
            "--format=%h%x09%s",
        )
    )


def _sample_pickaxe(repo: pathlib.Path, limit: int, needle: str) -> list[tuple[str, str]]:
    return _parse_log(
        _git(
            repo,
            "log",
            f"-n{limit}",
            "--no-merges",
            "-S",
            needle,
            "--format=%h%x09%s",
        )
    )


def _scan_commits(label: str, repo: pathlib.Path, commits: list[tuple[str, str]], cohort: str, *, include_cross_enum: bool = False) -> list[dict]:
    out: list[dict] = []
    for sha, subj in commits:
        diff = _git(repo, "show", "--no-color", "--format=", sha)
        hits = list(probe_persistence_risk(diff))
        if include_cross_enum:
            hits.extend(probe_cross_enum_dispatch(diff, repo))
        out.append(
            {
                "repo": label,
                "cohort": cohort,
                "sha": sha,
                "subject": subj[:100],
                "triggered": len(hits) > 0,
                "findings": [
                    {
                        "probe_id": h.probe_id,
                        "severity": h.severity,
                        "file_path": h.file_path,
                        "symbol": h.symbol,
                        "sample": str(h.evidence.get("sample", h.message))[:140],
                    }
                    for h in hits
                ],
            }
        )
    return out


def main() -> None:
    repo_statuses: list[dict] = []
    records: list[dict] = []

    _rmtree(TMP_DIR)
    TMP_DIR.mkdir(parents=True, exist_ok=True)
    try:
        for label, url, depth in REPOS:
            slug = label.replace("/", "__")
            dest = TMP_DIR / slug
            print(f"[clone] {label} (depth={depth}) ...", flush=True)
            try:
                cl = subprocess.run(
                    ["git", "clone", "--quiet", "--depth", str(depth), url, str(dest)],
                    capture_output=True,
                    text=True,
                    timeout=90,
                    check=False,
                )
            except Exception as exc:
                repo_statuses.append({"repo": label, "status": f"clone_error:{type(exc).__name__}"})
                print(f"  ERROR: {type(exc).__name__}", flush=True)
                continue
            if cl.returncode != 0:
                err = cl.stderr.strip().splitlines()[-1][:120] if cl.stderr.strip() else f"rc={cl.returncode}"
                repo_statuses.append({"repo": label, "status": f"clone_failed:{err}"})
                print(f"  FAILED: {err}", flush=True)
                continue

            fixes = _sample_grep(dest, 15, "(fix|revert|bug|race|lock|migrat|schema)")
            ctrls = _sample_grep(dest, 10, "^(docs|chore|style|typing|test|ci)")
            pk_alter = _sample_pickaxe(dest, 5, "ALTER TABLE")
            pk_begin = _sample_pickaxe(dest, 5, "BEGIN IMMEDIATE")

            records.extend(_scan_commits(label, dest, fixes, "fix", include_cross_enum=True))
            records.extend(_scan_commits(label, dest, ctrls, "control", include_cross_enum=True))
            records.extend(_scan_commits(label, dest, pk_alter, "pickaxe_alter_table"))
            records.extend(_scan_commits(label, dest, pk_begin, "pickaxe_begin_immediate"))

            repo_statuses.append(
                {
                    "repo": label,
                    "status": "ok",
                    "counts": {
                        "fix": len(fixes),
                        "control": len(ctrls),
                        "pickaxe_alter_table": len(pk_alter),
                        "pickaxe_begin_immediate": len(pk_begin),
                    },
                }
            )
            print(
                f"  ok: fix={len(fixes)}, ctrl={len(ctrls)}, pk_alter={len(pk_alter)}, pk_begin={len(pk_begin)}",
                flush=True,
            )
            _rmtree(dest)
    finally:
        _rmtree(TMP_DIR)

    def _agg(cohort: str) -> tuple[int, int]:
        rows = [r for r in records if r["cohort"] == cohort]
        return sum(1 for r in rows if r["triggered"]), len(rows)

    fix_h, fix_n = _agg("fix")
    ctrl_h, ctrl_n = _agg("control")
    alt_h, alt_n = _agg("pickaxe_alter_table")
    beg_h, beg_n = _agg("pickaxe_begin_immediate")

    summary = {
        "repos": repo_statuses,
        "totals": {
            "fix": {"triggered": fix_h, "total": fix_n},
            "control": {"triggered": ctrl_h, "total": ctrl_n},
            "pickaxe_alter_table": {"triggered": alt_h, "total": alt_n},
            "pickaxe_begin_immediate": {"triggered": beg_h, "total": beg_n},
        },
        "records": records,
    }
    REPORT_JSON.parent.mkdir(parents=True, exist_ok=True)
    REPORT_JSON.write_text(json.dumps(summary, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")

    md = [
        "# 领域匹配外部开源仓盲测报告",
        "",
        "## 一、仓库采集状态",
        "",
        "| 仓库 | 状态 | fix | control | pickaxe `ALTER TABLE` | pickaxe `BEGIN IMMEDIATE` |",
        "| :--- | :--- | :---: | :---: | :---: | :---: |",
    ]
    for st in repo_statuses:
        c = st.get("counts") or {}
        md.append(
            f"| `{st['repo']}` | `{st['status']}` | {c.get('fix', '-')} | {c.get('control', '-')} | "
            f"{c.get('pickaxe_alter_table', '-')} | {c.get('pickaxe_begin_immediate', '-')} |"
        )

    md.extend(
        [
            "",
            "## 二、汇总触发率（未挑题）",
            "",
            f"- **Cohort A — `fix/revert/bug/race/lock/migrat/schema`**：触发 **`{fix_h}/{fix_n}`**",
            f"- **Cohort A — `docs/chore/style/typing/test/ci` 对照队列（FPR）**：触发 **`{ctrl_h}/{ctrl_n}`**",
            f"- **Cohort B — `-S 'ALTER TABLE'` 命中队列**：触发 **`{alt_h}/{alt_n}`**",
            f"- **Cohort B — `-S 'BEGIN IMMEDIATE'` 命中队列**：触发 **`{beg_h}/{beg_n}`**",
            "",
            "## 三、全部命中明细（供人工逐条判 TP / FP）",
            "",
            "| 仓库 | 队列 | Commit | 文件 | 探针 | 命中片段 |",
            "| :--- | :--- | :--- | :--- | :--- | :--- |",
        ]
    )
    any_hit = False
    for r in records:
        for f in r["findings"]:
            any_hit = True
            sample = f["sample"].replace("|", "\\|").replace("\n", " ")
            md.append(
                f"| `{r['repo']}` | `{r['cohort']}` | `{r['sha']}` | `{f['file_path']}` | `{f['probe_id']}` | `{sample}` |"
            )
    if not any_hit:
        md.append("| — | — | — | — | — | （无命中） |")

    md.extend(
        [
            "",
            "## 四、方法边界说明",
            "- `probe_host_wiring` 需要目标仓库对应的宿主配置（如 Codex `config.toml`），本次外部仓库盲测未虚构配置，未计入外部召回率。",
            "- `probe_cross_enum_dispatch` 目前仅扫描仓根目录 `*.py` 中的 `data['operation'] in (...)` 与 `save(..., 'op')` 形式，对外部仓的泛化能力将在结果中如实暴露。",
            "- 完整 JSON 见 [oss-domain-blindtest.json](./oss-domain-blindtest.json)。",
        ]
    )
    REPORT_MD.write_text("\n".join(md) + "\n", encoding="utf-8")
    print(
        f"SUMMARY | fix={fix_h}/{fix_n} | ctrl_fpr={ctrl_h}/{ctrl_n} | "
        f"pk_alter={alt_h}/{alt_n} | pk_begin={beg_h}/{beg_n}",
        flush=True,
    )


if __name__ == "__main__":
    main()
