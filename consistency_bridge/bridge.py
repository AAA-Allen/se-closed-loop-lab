"""Backward-compatible bridge delegating directly to se_loop canonical modules."""

from __future__ import annotations

import pathlib
from dataclasses import asdict, dataclass
from typing import Any

from loop_engine.controller import ClosedLoopController, LoopResult, PatchProviderFn
from loop_engine.gates import ReviewerFn
from se_loop.artifacts import emit_oks_draft as _emit_oks_draft_canonical
from se_loop.artifacts import write_escalation
from se_loop.compiler import compile_task_spec  # noqa: F401
from se_loop.diagnoser import DiagnosisResult


@dataclass
class BridgeOutcome:
    spec_id: str
    diagnosis: DiagnosisResult
    action: str  # REPAIR_MERGED | REPAIR_ROLLED_BACK | ESCALATED_NO_PATCH | NO_OP_VERIFIED
    loop_result: LoopResult | None = None
    oks_draft_path: str | None = None
    escalation_ticket_path: str | None = None


def emit_oks_draft(diag: DiagnosisResult, loop_res: LoopResult, drafts_dir: pathlib.Path) -> pathlib.Path:
    top = diag.hypotheses[0]
    return _emit_oks_draft_canonical(
        spec_id=loop_res.spec_id,
        repo_name="target_dist_repo",
        event_id=diag.event_id,
        evidence_sha256=diag.evidence_sha256,
        binding=diag.binding,
        fault_class=top.fault_class,
        blamed_service=top.blamed_service,
        allowed_paths=list(top.blamed_files),
        rationale=top.rationale,
        violation_ids=[v.invariant_id for v in diag.violations],
        base_sha=loop_res.base_sha,
        final_sha=loop_res.final_sha,
        rounds_count=len(loop_res.rounds),
        crystallized_test_path=str(loop_res.crystallized_test_path),
        drafts_dir=drafts_dir,
    )


def run_diagnosis_to_repair(
    spec_id: str,
    diag: DiagnosisResult,
    controller: ClosedLoopController,
    patch_provider: PatchProviderFn,
    *,
    drafts_dir: pathlib.Path,
    tickets_dir: pathlib.Path,
    reviewer_fn: ReviewerFn | None = None,
    max_rounds: int = 3,
) -> BridgeOutcome:
    if diag.decision == "verified":
        return BridgeOutcome(spec_id=spec_id, diagnosis=diag, action="NO_OP_VERIFIED")

    if diag.decision != "failed" or diag.root_cause_status != "localized":
        ticket = write_escalation(
            spec_id,
            {
                "spec_id": spec_id,
                "decision": diag.decision,
                "reason": diag.reason,
                "root_cause_status": diag.root_cause_status,
                "event_id": diag.event_id,
                "binding": diag.binding,
                "evidence_sha256": diag.evidence_sha256,
                "auto_patch_attempted": False,
                "violations": [asdict(v) for v in diag.violations],
                "hypotheses": [asdict(h) for h in diag.hypotheses],
            },
            tickets_dir,
        )
        return BridgeOutcome(
            spec_id=spec_id,
            diagnosis=diag,
            action="ESCALATED_NO_PATCH",
            escalation_ticket_path=str(ticket),
        )

    spec = compile_task_spec(spec_id, diag, max_rounds=max_rounds)
    loop_res = controller.run(spec, patch_provider, reviewer_fn=reviewer_fn)

    if loop_res.status == "MERGED_AND_CRYSTALLIZED":
        draft = emit_oks_draft(diag, loop_res, drafts_dir)
        return BridgeOutcome(
            spec_id=spec_id,
            diagnosis=diag,
            action="REPAIR_MERGED",
            loop_result=loop_res,
            oks_draft_path=str(draft),
        )

    ticket = write_escalation(
        spec_id,
        {
            "spec_id": spec_id,
            "decision": diag.decision,
            "reason": diag.reason,
            "root_cause_status": diag.root_cause_status,
            "event_id": diag.event_id,
            "binding": diag.binding,
            "evidence_sha256": diag.evidence_sha256,
            "auto_patch_attempted": True,
            "loop_status": loop_res.status,
            "escalation_reason": loop_res.escalation_reason,
            "main_clean_after": loop_res.main_clean_after,
            "violations": [asdict(v) for v in diag.violations],
            "hypotheses": [asdict(h) for h in diag.hypotheses],
        },
        tickets_dir,
    )
    return BridgeOutcome(
        spec_id=spec_id,
        diagnosis=diag,
        action="REPAIR_ROLLED_BACK",
        loop_result=loop_res,
        escalation_ticket_path=str(ticket),
    )
