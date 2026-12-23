"""Minimal bridge connecting distributed consistency diagnosis to closed-loop self-repair."""

from .bridge import BridgeOutcome, compile_task_spec, emit_oks_draft, run_diagnosis_to_repair
from .diagnoser import DiagnosisResult, FaultHypothesis, diagnose_bundle
from .invariants import (
    EvidenceBundle,
    InvariantViolation,
    canonical_json,
    check_invariants,
    sha256_hex,
    sign_bundle,
    verify_bundle_integrity,
)

__all__ = [
    "BridgeOutcome",
    "DiagnosisResult",
    "EvidenceBundle",
    "FaultHypothesis",
    "InvariantViolation",
    "canonical_json",
    "check_invariants",
    "compile_task_spec",
    "diagnose_bundle",
    "emit_oks_draft",
    "run_diagnosis_to_repair",
    "sha256_hex",
    "sign_bundle",
    "verify_bundle_integrity",
]
