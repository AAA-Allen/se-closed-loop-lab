"""Canonical Git and worktree lifecycle helpers."""

from __future__ import annotations

import pathlib
import shutil
import subprocess


def git(cwd: pathlib.Path, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["git", *args],
        cwd=str(cwd),
        capture_output=True,
        text=True,
        check=False,
    )


def is_clean(repo_path: pathlib.Path) -> bool:
    """Check whether repo working tree is clean (ignoring se-loop's own metadata dir)."""
    return git(repo_path, "status", "--porcelain", "--", ".", ":!.se-loop").stdout.strip() == ""


def head_sha(repo_path: pathlib.Path) -> str:
    proc = git(repo_path, "rev-parse", "HEAD")
    if proc.returncode != 0:
        raise RuntimeError(f"git rev-parse HEAD failed in {repo_path}: {proc.stderr}")
    return proc.stdout.strip()


def cleanup_worktree(repo_path: pathlib.Path, wt_path: pathlib.Path, branch: str) -> None:
    if wt_path.exists():
        git(repo_path, "worktree", "remove", "--force", str(wt_path))
        if wt_path.exists():
            shutil.rmtree(wt_path, ignore_errors=True)
    git(repo_path, "worktree", "prune")
    git(repo_path, "branch", "-D", branch)


def create_worktree(
    repo_path: pathlib.Path,
    wt_path: pathlib.Path,
    branch: str,
) -> None:
    wt_path.parent.mkdir(parents=True, exist_ok=True)
    cleanup_worktree(repo_path, wt_path, branch)
    proc = git(repo_path, "worktree", "add", "-b", branch, str(wt_path), "HEAD")
    if proc.returncode != 0:
        raise RuntimeError(f"Failed to create git worktree: {proc.stderr}")


def commit_on_worktree(
    wt_path: pathlib.Path,
    add_paths: list[str],
    commit_message: str,
) -> str:
    git(wt_path, "add", *add_paths)
    cm = git(wt_path, "commit", "-m", commit_message)
    if cm.returncode != 0:
        raise RuntimeError(f"Commit failed in worktree: {cm.stderr}")
    return head_sha(wt_path)


def ff_merge_branch(repo_path: pathlib.Path, branch: str) -> str:
    mg = git(repo_path, "merge", "--ff-only", branch)
    if mg.returncode != 0:
        raise RuntimeError(f"Fast-forward merge failed: {mg.stderr}")
    return head_sha(repo_path)


def commit_and_ff_merge(
    repo_path: pathlib.Path,
    wt_path: pathlib.Path,
    branch: str,
    add_paths: list[str],
    commit_message: str,
) -> str:
    commit_on_worktree(wt_path, add_paths, commit_message)
    return ff_merge_branch(repo_path, branch)
