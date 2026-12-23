"""Backward-compatible re-export shim for se_loop.diagnoser."""

from se_loop.diagnoser import (  # noqa: F401
    DiagnosisResult,
    FaultHypothesis,
    diagnose_bundle,
)
