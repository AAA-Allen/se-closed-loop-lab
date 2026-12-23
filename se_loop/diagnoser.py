"""Causal blame localizer with fail-closed abstention on missing or ambiguous evidence."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from .evidence import EvidenceBundle, InvariantViolation, check_invariants, verify_bundle_integrity


@dataclass
class FaultHypothesis:
    fault_class: str
    score: float
    blamed_service: str
    blamed_files: list[str]
    evidence_anchors: list[str]
    rationale: str


@dataclass
class DiagnosisResult:
    event_id: str
    binding: str
    evidence_sha256: str
    decision: str  # verified | failed | manual | blocked
    reason: str
    root_cause_status: str  # none | localized | ambiguous | unavailable
    violations: list[InvariantViolation] = field(default_factory=list)
    hypotheses: list[FaultHypothesis] = field(default_factory=list)
    minimal_counterexample: dict[str, Any] | None = None


def _extract_dup_counterexample(payload: dict[str, Any], dup_event_id: str) -> dict[str, Any]:
    deliveries = [d for d in payload.get("delivery_trace", []) if str(d.get("event_id")) == dup_event_id]
    sample_event = next(
        (e for e in payload.get("ledger_entries", []) if str(e.get("event_id")) == dup_event_id),
        {},
    )
    return {
        "fault_class": "duplicate_delivery_double_debit",
        "event_id": dup_event_id,
        "account_id": sample_event.get("account_id", "acct-1"),
        "amount": int(sample_event.get("amount", 100)),
        "delivery_count": max(2, len(deliveries)),
        "trace_anchors": [f"delivery:{d.get('attempt', idx)}:{dup_event_id}" for idx, d in enumerate(deliveries, 1)],
    }


def _extract_ooo_counterexample(payload: dict[str, Any], order_id: str) -> dict[str, Any]:
    hist = payload.get("order_applied_history", {}).get(order_id, [])
    return {
        "fault_class": "out_of_order_state_regression",
        "order_id": order_id,
        "sequence": [
            {
                "event_id": str(s.get("event_id")),
                "version": int(s.get("version")),
                "status": str(s.get("status")),
                "total": int(s.get("total", 0)),
            }
            for s in hist
        ],
    }


def diagnose_bundle(
    bundle: EvidenceBundle,
    *,
    hmac_key: str | None = None,
) -> DiagnosisResult:
    """Verify integrity, run invariants, and localize causal blame without guessing."""
    ok, blocked_reason = verify_bundle_integrity(bundle, hmac_key=hmac_key)
    if not ok:
        return DiagnosisResult(
            event_id=bundle.event_id,
            binding=bundle.binding,
            evidence_sha256=bundle.evidence_sha256,
            decision="blocked",
            reason=blocked_reason or "integrity_failed",
            root_cause_status="unavailable",
        )

    if not bundle.trace_complete or bundle.missing_sources:
        return DiagnosisResult(
            event_id=bundle.event_id,
            binding=bundle.binding,
            evidence_sha256=bundle.evidence_sha256,
            decision="manual",
            reason=f"incomplete_evidence:{','.join(bundle.missing_sources) or 'trace_truncated'}",
            root_cause_status="unavailable",
        )

    violations = check_invariants(bundle.payload)
    if not violations:
        return DiagnosisResult(
            event_id=bundle.event_id,
            binding=bundle.binding,
            evidence_sha256=bundle.evidence_sha256,
            decision="verified",
            reason="all_invariants_passed",
            root_cause_status="none",
        )

    v_ids = {v.invariant_id for v in violations}
    hypotheses: list[FaultHypothesis] = []
    redelivered_ids = {
        str(d.get("event_id"))
        for d in bundle.payload.get("delivery_trace", [])
        if int(d.get("attempt", 1)) >= 2
    }

    if "INV_IDEMPOTENT_EVENT_EFFECT" in v_ids:
        dup_v = next(v for v in violations if v.invariant_id == "INV_IDEMPOTENT_EVENT_EFFECT")
        overlap = sorted(set(dup_v.entities) & redelivered_ids)
        score = 0.94 if overlap else 0.72
        anchors = [f"INV_IDEMPOTENT_EVENT_EFFECT:{e}" for e in dup_v.entities]
        if "INV_BALANCE_CONSERVATION" in v_ids:
            anchors.append("INV_BALANCE_CONSERVATION")
        anchors.extend(f"redelivery:{e}" for e in overlap)
        hypotheses.append(
            FaultHypothesis(
                fault_class="duplicate_delivery_double_debit",
                score=score,
                blamed_service="ledger_svc",
                blamed_files=["src/distshop/ledger_svc.py"],
                evidence_anchors=anchors,
                rationale=(
                    "At-least-once redelivery matches duplicate ledger applications; "
                    "ledger_svc lacks idempotency key deduplication on event_id."
                ),
            )
        )

    if "INV_MONOTONIC_VERSION" in v_ids:
        ooo_v = next(v for v in violations if v.invariant_id == "INV_MONOTONIC_VERSION")
        anchors = [f"INV_MONOTONIC_VERSION:{o}" for o in ooo_v.entities]
        if "INV_LATEST_VERSION_VISIBLE" in v_ids:
            anchors.append("INV_LATEST_VERSION_VISIBLE")
        hypotheses.append(
            FaultHypothesis(
                fault_class="out_of_order_state_regression",
                score=0.93,
                blamed_service="order_svc",
                blamed_files=["src/distshop/order_svc.py"],
                evidence_anchors=anchors,
                rationale=(
                    "Stale event version was applied after a higher version for the same order; "
                    "order_svc lacks monotonic version guard."
                ),
            )
        )

    if not hypotheses:
        return DiagnosisResult(
            event_id=bundle.event_id,
            binding=bundle.binding,
            evidence_sha256=bundle.evidence_sha256,
            decision="manual",
            reason="ambiguous_root_cause_no_causal_witness",
            root_cause_status="ambiguous",
            violations=violations,
        )

    hypotheses.sort(key=lambda h: h.score, reverse=True)
    if len(hypotheses) >= 2 and abs(hypotheses[0].score - hypotheses[1].score) < 0.15:
        return DiagnosisResult(
            event_id=bundle.event_id,
            binding=bundle.binding,
            evidence_sha256=bundle.evidence_sha256,
            decision="manual",
            reason="ambiguous_competing_hypotheses",
            root_cause_status="ambiguous",
            violations=violations,
            hypotheses=hypotheses,
        )

    top = hypotheses[0]
    if top.fault_class == "duplicate_delivery_double_debit":
        dup_v = next(v for v in violations if v.invariant_id == "INV_IDEMPOTENT_EVENT_EFFECT")
        cx = _extract_dup_counterexample(bundle.payload, dup_v.entities[0])
    else:
        ooo_v = next(v for v in violations if v.invariant_id == "INV_MONOTONIC_VERSION")
        cx = _extract_ooo_counterexample(bundle.payload, ooo_v.entities[0])

    return DiagnosisResult(
        event_id=bundle.event_id,
        binding=bundle.binding,
        evidence_sha256=bundle.evidence_sha256,
        decision="failed",
        reason=f"localized:{top.fault_class}",
        root_cause_status="localized",
        violations=violations,
        hypotheses=hypotheses,
        minimal_counterexample=cx,
    )
