"""Canonical writers for Mode-B OKS anti-pattern drafts and escalation tickets."""

from __future__ import annotations

import json
import pathlib
from datetime import datetime, timezone
from typing import Any


def emit_oks_draft(
    *,
    spec_id: str,
    repo_name: str,
    event_id: str,
    evidence_sha256: str,
    binding: str,
    fault_class: str,
    blamed_service: str,
    allowed_paths: list[str],
    rationale: str,
    violation_ids: list[str],
    base_sha: str,
    final_sha: str,
    rounds_count: int,
    crystallized_test_path: str,
    drafts_dir: pathlib.Path,
) -> pathlib.Path:
    """Emit Mode-B OKS draft with EvoGraph scope, CertMem provenance, StateGraph & Recurva fields."""
    drafts_dir.mkdir(parents=True, exist_ok=True)
    ts = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    out_path = drafts_dir / f"anti-pattern-{spec_id}.md"
    content = f"""---
type: anti-pattern
status: candidate
promotion_mode: mode_b_human_review_required
scope: repo:{repo_name}
trust_level: machine_verified_6_gates
valid_time: {ts}
created: {ts}
read_count: 0
source_event_id: {event_id}
evidence_sha256: {evidence_sha256}
binding: {binding}
fault_class: {fault_class}
blamed_service: {blamed_service}
relates_to:
  - "{fault_class}"
tags:
  - distributed-consistency
  - rsi-closed-loop
  - se-loop
  - {fault_class}
---

# {fault_class}（se-loop 全门禁验证固化）

## 适用作用域（EvoGraph 纪律）
- 作用域：`repo:{repo_name}`（未抽离为 `general` 通用卡前，严禁混入跨仓硬编码 API 示例）
- 归因服务：`{blamed_service}`
- 归因文件：{', '.join(f'`{f}`' for f in allowed_paths)}

## 证据链与偏序元数据（CertMem）
- 事件 ID：`{event_id}`
- 证据摘要：`{evidence_sha256}`
- 诊断依据：{rationale}
- 违背不变量：{', '.join(f'`{v}`' for v in violation_ids)}

## 已验证修复与回归固化
- 基线提交：`{base_sha[:7]}` → 修复提交：`{final_sha[:7]}`
- 通过轮次：{rounds_count}（`G1`, `G2`, `G3`, `G3B`, `G4+NonEmpty`, `G5-NoCommentary` 全通）
- 永久回归测试：`{crystallized_test_path}`

> **晋升边界**：本卡片仅写入 `drafts/`，须人工审阅后才可晋升至 `OKS-knowledge-base/wiki/`；`read_count` 用于审计是否发生“写而不读”。
"""
    out_path.write_text(content, encoding="utf-8")
    return out_path


def write_escalation(
    spec_id: str,
    payload: dict[str, Any],
    escalations_dir: pathlib.Path,
) -> pathlib.Path:
    escalations_dir.mkdir(parents=True, exist_ok=True)
    out = escalations_dir / f"escalation-{spec_id}.json"
    out.write_text(json.dumps(payload, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    return out
