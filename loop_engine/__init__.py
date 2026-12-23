"""Closed-loop software engineering automation engine (worktree isolation + 5 independent gates)."""

from .controller import ClosedLoopController, LoopResult, RoundRecord, TaskSpec
from .gates import AuditVerdict, GateResult

__all__ = [
    "AuditVerdict",
    "ClosedLoopController",
    "GateResult",
    "LoopResult",
    "RoundRecord",
    "TaskSpec",
]
