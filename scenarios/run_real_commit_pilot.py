"""Unbiased real-commit blind-spot pilot across local repos + external OSS Python repo (pallets/click).

Measures:
  1. Signal rate of `probe_persistence_risk` on recent real bug/fix/revert commits.
  2. False-positive rate (FPR) on recent ordinary docs/chore/style/test commits.
  3. Exact real-bug recall of all 3 proprietary probes on flow-controller's dogfood-001 chain.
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

from se_loop.probes import (  # noqa: E402
    probe_cross_enum_dispatch,
    probe_host_wiring,
    probe_persistence_risk,
)

TMP_OSS = LAB_ROOT / ".tmp-oss"
REPORT_MD = LAB_ROOT / "runs" / "real-pr-blindspot-pilot.md"
REPORT_JSON = LAB_ROOT / "runs" / "real-pr-blindspot-pilot.json"


def _rmtree(path: pathlib.Path) -> None:
    if not path.exists():
        return

    def _onexc(func, p, _exc):
        os.chmod(p, stat.S_IWRITE)
        func(p)

    shutil.rmtree(path, onexc=_onexc)


def _git(repo: pathlib.Path, *args: str) -> str:
    proc = subprocess.run(
        ["git", "-C", str(repo), *args],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=False,
    )
    return proc.stdout


def _sample_commits(repo: pathlib.Path, limit: int, *, pattern: str) -> list[tuple[str, str]]:
    out = _git(repo, "log", f"-n{limit}", "--no-merges", "--extended-regexp", "--grep", pattern, "-i", "--format=%h%x09%s")
    rows: list[tuple[str, str]] = []
    for line in out.splitlines():
        if "\t" in line:
            sha, subj = line.split("\t", 1)
            rows.append((sha.strip(), subj.strip()))
    return rows


def _commit_diff(repo: pathlib.Path, sha: str) -> str:
    return _git(repo, "show", "--no-color", "--format=", sha)


def _scan_cohort(label: str, repo: pathlib.Path, commits: list[tuple[str, str]], cohort_type: str) -> list[dict]:
    records = []
    for sha, subj in commits:
        diff = _commit_diff(repo, sha)
        hits = probe_persistence_risk(diff)
        records.append(
            {
                "repo": label,
                "cohort": cohort_type,
                "sha": sha,
                "subject": subj[:80],
                "triggered": len(hits) > 0,
                "probe_ids": [h.probe_id for h in hits],
                "samples": [h.evidence.get("sample", "") for h in hits],
            }
        )
    return records


def _replay_flow_controller_dogfood() -> list[dict]:
    fc = pathlib.Path(r"D:\AAA-My-project\flow-controller")
    # 1. Exact diff aebc913 -> 7cd3b2f (had missing host allowlist + missing evidence.py 'continue')
    diff_v1 = _git(fc, "diff", "aebc913", "7cd3b2f")
    # Simulate the pre-update Codex config (6 tools, missing flow_continue)
    tmp_cfg = LAB_ROOT / ".tmp_codex_before.toml"
    tmp_cfg.write_text(
        '[mcp_servers.flow]\nenabled_tools = ["flow_diagnose","flow_verify","flow_runs","flow_resolve","flow_expand","flow_investigate"]\n',
        encoding="utf-8",
    )
    # Extract evidence.py snapshot from 7cd3b2f into temp dir
    tmp_ev_dir = LAB_ROOT / ".tmp_fc_ev_7cd3b2f"
    tmp_ev_dir.mkdir(exist_ok=True)
    (tmp_ev_dir / "evidence.py").write_text(_git(fc, "show", "7cd3b2f:evidence.py"), encoding="utf-8")

    try:
        hw_hits = probe_host_wiring(diff_v1, [tmp_cfg])
        ce_hits = probe_cross_enum_dispatch(diff_v1, tmp_ev_dir)
        # 2. Exact diff 7cd3b2f -> 3d58300 (had untested ALTER TABLE migration!)
        diff_v2 = _git(fc, "diff", "7cd3b2f", "3d58300")
        pr_hits_v2 = probe_persistence_risk(diff_v2)
        # 3. Exact diff 3d58300 -> 8820922 (added migration & lease tests!)
        diff_v3 = _git(fc, "diff", "3d58300", "8820922")
        pr_hits_v3 = probe_persistence_risk(diff_v3)
        return [
            {
                "commit_pair": "aebc913 -> 7cd3b2f",
                "probe": "probe_host_wiring (old 6-tool Codex config)",
                "hits": [f"{h.probe_id}:{h.symbol}" for h in hw_hits],
            },
            {
                "commit_pair": "aebc913 -> 7cd3b2f",
                "probe": "probe_cross_enum_dispatch (evidence.py@7cd3b2f)",
                "hits": [f"{h.probe_id}:{h.symbol}" for h in ce_hits],
            },
            {
                "commit_pair": "7cd3b2f -> 3d58300",
                "probe": "probe_persistence_risk",
                "hits": [f"{h.probe_id}:{h.symbol}" for h in pr_hits_v2],
            },
            {
                "commit_pair": "3d58300 -> 8820922 (fixed)",
                "probe": "probe_persistence_risk",
                "hits": [f"{h.probe_id}:{h.symbol}" for h in pr_hits_v3],
            },
        ]
    finally:
        if tmp_cfg.exists():
            tmp_cfg.unlink()
        if tmp_ev_dir.exists():
            _rmtree(tmp_ev_dir)


def main() -> None:
    all_records: list[dict] = []

    # 1. Local real repos (systematic unbiased sample)
    local_repos = [
        ("OKS", pathlib.Path(r"D:\AAA-My-project\OKS"), 8),
        ("Auto-research", pathlib.Path(r"D:\AAA-My-project\Auto-research"), 8),
        ("agent-core", pathlib.Path(r"D:\AAA-My-project\agent-core"), 5),
    ]
    for label, path, n in local_repos:
        if not path.exists():
            continue
        fixes = _sample_commits(path, n, pattern="^(fix|revert|hotfix)")
        ctrls = _sample_commits(path, n, pattern="^(docs|chore|style|test)")
        all_records.extend(_scan_cohort(label, path, fixes, "fix"))
        all_records.extend(_scan_cohort(label, path, ctrls, "control"))

    # 2. External public OSS Python repo (pallets/click, shallow clone, cleaned after)
    ext_status = "not_run"
    if TMP_OSS.exists():
        _rmtree(TMP_OSS)
    click_dir = TMP_OSS / "click"
    TMP_OSS.mkdir(parents=True, exist_ok=True)
    try:
        cl = subprocess.run(
            ["git", "clone", "--quiet", "--depth", "150", "https://github.com/pallets/click.git", str(click_dir)],
            capture_output=True,
            text=True,
            timeout=45,
            check=False,
        )
        if cl.returncode == 0:
            ext_status = "cloned_pallets_click_depth_150"
            fixes = _sample_commits(click_dir, 10, pattern="(fix|revert|bug)")
            ctrls = _sample_commits(click_dir, 10, pattern="^(docs|style|chore|typing)")
            all_records.extend(_scan_cohort("pallets/click", click_dir, fixes, "fix"))
            all_records.extend(_scan_cohort("pallets/click", click_dir, ctrls, "control"))
        else:
            ext_status = f"clone_failed:{cl.stderr.strip()[:120]}"
    except Exception as exc:
        ext_status = f"clone_error:{type(exc).__name__}"
    finally:
        _rmtree(TMP_OSS)

    dogfood_replay = _replay_flow_controller_dogfood()

    fix_rows = [r for r in all_records if r["cohort"] == "fix"]
    ctrl_rows = [r for r in all_records if r["cohort"] == "control"]
    fix_hits = sum(1 for r in fix_rows if r["triggered"])
    ctrl_hits = sum(1 for r in ctrl_rows if r["triggered"])

    summary = {
        "external_status": ext_status,
        "fix_total": len(fix_rows),
        "fix_triggered": fix_hits,
        "control_total": len(ctrl_rows),
        "control_triggered_fpr": ctrl_hits,
        "dogfood_replay": dogfood_replay,
        "records": all_records,
    }
    REPORT_JSON.parent.mkdir(parents=True, exist_ok=True)
    REPORT_JSON.write_text(json.dumps(summary, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")

    md = [
        "# 真实提交盲区摸底报告（本地多仓 + 外部开源仓 `pallets/click`）",
        "",
        f"- 外部仓库采集状态：`{ext_status}`",
        f"- **`fix/revert` 队列**（系统采样、未挑题）：触发 **`{fix_hits}/{len(fix_rows)}`**",
        f"- **`docs/chore/style/test` 对照队列（测误报 FPR）**：触发 **`{ctrl_hits}/{len(ctrl_rows)}`**",
        "",
        "## 一、专有探针回放 `flow-controller` 真实缺陷链",
        "",
        "| 提交区间 | 探针 | 实际命中 |",
        "| :--- | :--- | :--- |",
    ]
    for item in dogfood_replay:
        md.append(f"| `{item['commit_pair']}` | `{item['probe']}` | `{item['hits']}` |")

    md.extend(
        [
            "",
            "## 二、跨仓 `probe_persistence_risk` 触发明细（仅列命中项）",
            "",
            "| 仓库 | 队列 | Commit | 提交摘要 | 命中探针 |",
            "| :--- | :--- | :--- | :--- | :--- |",
        ]
    )
    hit_rows = [r for r in all_records if r["triggered"]]
    if hit_rows:
        for r in hit_rows:
            md.append(f"| `{r['repo']}` | `{r['cohort']}` | `{r['sha']}` | {r['subject']} | `{r['probe_ids']}` |")
    else:
        md.append("| — | — | — | （本次采样队列中无持久化/租约关键字命中） | — |")

    md.extend(
        [
            "",
            "## 三、诚实结论",
            "- 本试点重点回答两件事：① 三个专有探针是否真能在 `flow-controller` 历史真实缺陷上精准命中且修复后清零；② 在普通 `docs/chore/style/test` 提交上的误报率（FPR）是否足够低（不会骚扰开发者）。",
            "- 完整逐条采样记录见 [real-pr-blindspot-pilot.json](./real-pr-blindspot-pilot.json)。",
        ]
    )
    REPORT_MD.write_text("\n".join(md) + "\n", encoding="utf-8")
    print(f"ext_status={ext_status} | fix={fix_hits}/{len(fix_rows)} | ctrl_fpr={ctrl_hits}/{len(ctrl_rows)}")
    for item in dogfood_replay:
        print("  REPLAY:", item["commit_pair"], item["probe"], "->", item["hits"])


if __name__ == "__main__":
    main()
