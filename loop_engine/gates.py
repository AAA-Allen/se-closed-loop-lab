"""Backward-compatible re-export shim for se_loop.gates."""

from se_loop.gates import (  # noqa: F401
    AuditVerdict,
    GateResult,
    ReviewerFn,
    default_adversarial_reviewer,
    gate1_immutable_oracle,
    gate2_blast_radius,
    gate3_static_hygiene,
    gate3b_contract_and_structure,
    gate4_oracle_and_hidden_tests,
    gate5_independent_audit,
    sanitize_feedback,
    sha256_file,
    snapshot_tree_hashes,
    verify_tests_executed_nonzero,
)
