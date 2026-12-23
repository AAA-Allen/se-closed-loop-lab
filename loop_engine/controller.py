"""Backward-compatible wrapper delegating to se_loop.engine."""

from __future__ import annotations

import json
import pathlib
from dataclasses import asdict

from se_loop.compiler import TaskSpec  # noqa: F401
from se_loop.engine import (  # noqa: F401
    LoopResult,
    PatchProviderFn,
    RoundRecord,
    run_closed_loop,
)
from se_loop.gates import ReviewerFn


class ClosedLoopController:
    def __init__(
        self,
        repo_path: pathlib.Path,
        python_bin: str,
        worktree_root: pathlib.Path,
    ) -> None:
        self.repo_path = repo_path.resolve()
        self.python_bin = python_bin
        self.worktree_root = worktree_root.resolve()
        self.worktree_root.mkdir(parents=True, exist_ok=True)

    def run(
        self,
        spec: TaskSpec,
        patch_provider: PatchProviderFn,
        reviewer_fn: ReviewerFn | None = None,
    ) -> LoopResult:
        return run_closed_loop(
            self.repo_path,
            spec,
            patch_provider,
            python_bin=self.python_bin,
            worktree_root=self.worktree_root,
            reviewer_fn=reviewer_fn,
            include_g3b=True,
        )


def result_to_dict(res: LoopResult) -> dict:
    return asdict(res)


def write_report_json(results: list[LoopResult], out_path: pathlib.Path) -> None:
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(
        json.dumps([result_to_dict(r) for r in results], indent=2, ensure_ascii=False) + "\n",
        encoding="utf-8",
    )
