"""Flow-controller-compatible evidence bundle integrity and distributed consistency invariants."""

from __future__ import annotations

import hashlib
import hmac
import json
import pathlib
import re
from dataclasses import dataclass, field
from typing import Any

HEX64_RE = re.compile(r"^[0-9a-f]{64}$")


def canonical_json(obj: Any) -> bytes:
    """Match flow-controller/verification.py canonical() serialization."""
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), allow_nan=False).encode("ascii")


def sha256_hex(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


@dataclass
class EvidenceBundle:
    """Structured runtime snapshot compatible with flow-controller's decision/binding contract."""

    event_id: str
    binding: str
    environment: str
    payload: dict[str, Any]
    evidence_sha256: str
    mac: str | None = None
    trace_complete: bool = True
    missing_sources: list[str] = field(default_factory=list)


@dataclass
class InvariantViolation:
    invariant_id: str
    severity: str
    summary: str
    entities: list[str] = field(default_factory=list)
    metrics: dict[str, Any] = field(default_factory=dict)


def sign_bundle(event_id: str, binding: str, canonical_payload: bytes, hmac_key: str) -> str:
    if not HEX64_RE.fullmatch(hmac_key):
        raise ValueError("HMAC key must be 64 lowercase hex chars.")
    msg = f"dist-consistency-v1:{event_id}:{binding}:".encode("ascii") + canonical_payload
    return hmac.new(bytes.fromhex(hmac_key), msg, hashlib.sha256).hexdigest()


def build_bundle(
    event_id: str,
    binding: str,
    environment: str,
    payload: dict[str, Any],
    *,
    hmac_key: str | None = None,
    trace_complete: bool = True,
    missing_sources: list[str] | None = None,
) -> EvidenceBundle:
    canon = canonical_json(payload)
    digest = sha256_hex(canon)
    mac = sign_bundle(event_id, binding, canon, hmac_key) if hmac_key is not None else None
    return EvidenceBundle(
        event_id=event_id,
        binding=binding,
        environment=environment,
        payload=payload,
        evidence_sha256=digest,
        mac=mac,
        trace_complete=trace_complete,
        missing_sources=list(missing_sources or []),
    )


def load_bundle_file(path: pathlib.Path) -> EvidenceBundle:
    raw = json.loads(path.read_text(encoding="utf-8"))
    return EvidenceBundle(
        event_id=str(raw["event_id"]),
        binding=str(raw["binding"]),
        environment=str(raw.get("environment", "unknown")),
        payload=dict(raw["payload"]),
        evidence_sha256=str(raw["evidence_sha256"]),
        mac=raw.get("mac"),
        trace_complete=bool(raw.get("trace_complete", True)),
        missing_sources=list(raw.get("missing_sources") or []),
    )


def verify_bundle_integrity(
    bundle: EvidenceBundle,
    *,
    hmac_key: str | None = None,
) -> tuple[bool, str | None]:
    """Fail-closed integrity check mirroring flow-controller rules."""
    if not HEX64_RE.fullmatch(bundle.binding):
        return False, "invalid_binding"
    if not HEX64_RE.fullmatch(bundle.evidence_sha256):
        return False, "invalid_evidence_sha256"
    try:
        canon = canonical_json(bundle.payload)
    except (TypeError, ValueError):
        return False, "non_canonical_payload"
    if sha256_hex(canon) != bundle.evidence_sha256:
        return False, "evidence_hash_mismatch"
    if hmac_key is not None:
        if not bundle.mac or not HEX64_RE.fullmatch(bundle.mac):
            return False, "missing_evidence_mac"
        expected = sign_bundle(bundle.event_id, bundle.binding, canon, hmac_key)
        if not hmac.compare_digest(expected, bundle.mac):
            return False, "untrusted_evidence_mac"
    return True, None


def check_invariants(payload: dict[str, Any]) -> list[InvariantViolation]:
    """Evaluate formal distributed consistency invariants over an observed snapshot."""
    violations: list[InvariantViolation] = []
    orders: dict[str, dict[str, Any]] = payload.get("orders", {})
    ledger_entries: list[dict[str, Any]] = payload.get("ledger_entries", [])
    order_applied_history: dict[str, list[dict[str, Any]]] = payload.get("order_applied_history", {})
    expected_net: dict[str, int] = payload.get("expected_net_by_account", {})
    actual_bal: dict[str, int] = payload.get("actual_balance_by_account", {})

    # INV-1: Idempotent event effect
    seen_counts: dict[str, int] = {}
    for entry in ledger_entries:
        eid = str(entry.get("event_id", ""))
        seen_counts[eid] = seen_counts.get(eid, 0) + 1
    dup_events = sorted(eid for eid, cnt in seen_counts.items() if cnt > 1)
    if dup_events:
        violations.append(
            InvariantViolation(
                invariant_id="INV_IDEMPOTENT_EVENT_EFFECT",
                severity="high",
                summary=f"Ledger applied duplicate event_id(s): {dup_events}",
                entities=dup_events,
                metrics={"duplicate_counts": {k: seen_counts[k] for k in dup_events}},
            )
        )

    # INV-2: Balance conservation
    drifted: dict[str, dict[str, int]] = {}
    for acct, exp_val in sorted(expected_net.items()):
        act_val = actual_bal.get(acct)
        if act_val is None or act_val != exp_val:
            drifted[acct] = {"expected": exp_val, "actual": act_val if act_val is not None else -1}
    if drifted:
        violations.append(
            InvariantViolation(
                invariant_id="INV_BALANCE_CONSERVATION",
                severity="high",
                summary=f"Account balance drift detected on {sorted(drifted)}",
                entities=sorted(drifted),
                metrics={"drift": drifted},
            )
        )

    # INV-3: Monotonic version transitions per order
    regressed: list[str] = []
    regression_details: dict[str, list[dict[str, Any]]] = {}
    for oid, hist in sorted(order_applied_history.items()):
        max_ver = -1
        for step in hist:
            ver = int(step.get("version", -1))
            if step.get("applied") and ver < max_ver:
                if oid not in regressed:
                    regressed.append(oid)
                regression_details.setdefault(oid, []).append(
                    {"applied_stale_version": ver, "after_version": max_ver, "event_id": step.get("event_id")}
                )
            elif step.get("applied") and ver > max_ver:
                max_ver = ver
    if regressed:
        violations.append(
            InvariantViolation(
                invariant_id="INV_MONOTONIC_VERSION",
                severity="high",
                summary=f"Order state regressed by stale event version on {regressed}",
                entities=regressed,
                metrics={"regressions": regression_details},
            )
        )

    # INV-4: Final order projection matches highest observed event version
    stale_final: list[str] = []
    for oid, hist in sorted(order_applied_history.items()):
        if not hist or oid not in orders:
            continue
        max_seen = max(int(s.get("version", -1)) for s in hist)
        cur_ver = int(orders[oid].get("version", -1))
        if cur_ver < max_seen:
            stale_final.append(oid)
    if stale_final:
        violations.append(
            InvariantViolation(
                invariant_id="INV_LATEST_VERSION_VISIBLE",
                severity="high",
                summary=f"Final order snapshot lags behind highest observed version: {stale_final}",
                entities=stale_final,
            )
        )

    return violations
