"""Lean 3-part PR Evidence Gate: Protected Policy x Bound Execution x Readable Summary.

Directly closes the exact trust holes in ad-hoc self-verification:
  1. Protected Project Policy (`evidence-policy.json`): maintainers pre-register
     obligations, path triggers, and EXACT executable command arrays. Callers/Agents
     cannot substitute `echo "10 passed"` or an unrelated trivial test file.
  2. Candidate-Bound Independent Execution: refuses to execute when the checked-out
     `HEAD` does not match `--expect-sha`, or when the worktree is dirty (unless
     explicitly allowed via `--allow-dirty`). Records Python interpreter, dependency
     file digest, policy digest, CI host identity (`GITHUB_RUN_ID`, `GITHUB_SHA`),
     and supports keyed HMAC-SHA256 origin signing (`SE_LOOP_RECEIPT_HMAC_KEY`).
  3. PR-Readable Evidence Table: renders crisp Markdown for `$GITHUB_STEP_SUMMARY`
     or PR comments showing VERIFIED / MISSING / INVALIDATED obligations and exact
     CI run provenance.

Pure stdlib, zero LLM calls, Python 3.10+ compatible.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import os
import pathlib
import platform
import re
import subprocess
import sys
import time
from dataclasses import dataclass, field
from typing import Any

from .evidence_planner import (
    ChangeSet,
    load_git_change_set,
    parse_name_status_z,
)

POLICY_SCHEMA_VERSION = 1
GATE_VERIFIER_VERSION = "se-loop-policy-gate/0.3.0"
ENV_HMAC_KEY = "SE_LOOP_RECEIPT_HMAC_KEY"


class PolicyError(ValueError):
    """Raised when a policy file is invalid or an execution violates policy."""


@dataclass
class PolicyObligation:
    obligation_id: str
    title: str
    description: str
    command: list[str]  # exact argv array; caller CANNOT override
    trigger_globs: list[str] = field(default_factory=list)
    always_required: bool = False
    require_nonzero_tests: bool = False
    parser: str = "exit_code"  # pytest | unittest | exit_code | mcp_wiring
    timeout_s: float = 180.0


@dataclass
class EvidencePolicy:
    policy_version: int
    repo_name: str
    dependency_files: list[str]
    obligations: dict[str, PolicyObligation]
    policy_sha256: str


def _sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _canonical_bytes(obj: Any) -> bytes:
    return json.dumps(obj, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode("utf-8")


def _compute_hmac(payload: dict[str, Any], key: str) -> str:
    body = {k: v for k, v in payload.items() if k != "signature_hmac_sha256"}
    return hmac.new(key.encode("utf-8"), _canonical_bytes(body), hashlib.sha256).hexdigest()


def _git_out(repo: pathlib.Path, *args: str) -> bytes:
    proc = subprocess.run(["git", "-C", str(repo), *args], capture_output=True, check=False)
    if proc.returncode != 0:
        raise PolicyError(f"git {' '.join(args)} failed: {proc.stderr.decode('utf-8', errors='replace').strip()}")
    return proc.stdout


def load_policy(path: pathlib.Path) -> EvidencePolicy:
    """Load and strictly validate a maintainer-owned `evidence-policy.json`."""
    raw = path.read_bytes()
    try:
        data = json.loads(raw.decode("utf-8-sig"))
    except (OSError, ValueError) as exc:
        raise PolicyError(f"Failed to parse policy {path}: {exc}") from exc

    if not isinstance(data, dict) or data.get("schema_version") != POLICY_SCHEMA_VERSION:
        raise PolicyError(f"Policy schema_version must be {POLICY_SCHEMA_VERSION}")
    raw_obs = data.get("obligations")
    if not isinstance(raw_obs, list) or not raw_obs:
        raise PolicyError("Policy `obligations` must be a non-empty list")

    obligations: dict[str, PolicyObligation] = {}
    for entry in raw_obs:
        if not isinstance(entry, dict):
            raise PolicyError("Each policy obligation must be an object")
        oid = entry.get("id")
        cmd = entry.get("command")
        if not isinstance(oid, str) or not oid.strip():
            raise PolicyError("Obligation missing non-empty string `id`")
        if oid in obligations:
            raise PolicyError(f"Duplicate obligation id: {oid}")
        if not isinstance(cmd, list) or not cmd or not all(isinstance(x, str) and x for x in cmd):
            raise PolicyError(f"Obligation '{oid}' must define non-empty argv string list `command`")
        parser = str(entry.get("parser", "exit_code"))
        if parser not in ("pytest", "unittest", "exit_code", "mcp_wiring"):
            raise PolicyError(f"Obligation '{oid}' has unsupported parser: {parser!r}")
        obligations[oid] = PolicyObligation(
            obligation_id=oid,
            title=str(entry.get("title") or oid),
            description=str(entry.get("description") or ""),
            command=list(cmd),
            trigger_globs=[str(g) for g in (entry.get("triggers") or [])],
            always_required=bool(entry.get("always", False)),
            require_nonzero_tests=bool(entry.get("require_nonzero_tests", parser in ("pytest", "unittest"))),
            parser=parser,
            timeout_s=float(entry.get("timeout_s", 180.0)),
        )

    dep_files = [str(x).replace("\\", "/") for x in (data.get("dependency_files") or [])]
    return EvidencePolicy(
        policy_version=POLICY_SCHEMA_VERSION,
        repo_name=str(data.get("repo") or ""),
        dependency_files=dep_files,
        obligations=obligations,
        policy_sha256=_sha256_bytes(raw),
    )


def _match_glob(path_str: str, pattern: str) -> bool:
    """Simple POSIX glob matcher supporting `**`, `*`, `?` without Python-version quirks."""
    norm = path_str.replace("\\", "/")
    pat = pattern.replace("\\", "/")
    regex = "^"
    i = 0
    while i < len(pat):
        if pat[i : i + 3] == "**/":
            regex += "(?:.*/)?"
            i += 3
        elif pat[i : i + 2] == "**":
            regex += ".*"
            i += 2
        elif pat[i] == "*":
            regex += "[^/]*"
            i += 1
        elif pat[i] == "?":
            regex += "[^/]"
            i += 1
        else:
            regex += re.escape(pat[i])
            i += 1
    regex += "$"
    return bool(re.match(regex, norm))


def select_required_obligations(
    policy: EvidencePolicy,
    changed_paths: list[str],
) -> list[PolicyObligation]:
    """Select which policy obligations apply to the changed paths."""
    selected: list[PolicyObligation] = []
    for ob in policy.obligations.values():
        if ob.always_required:
            selected.append(ob)
            continue
        if any(_match_glob(p, g) for p in changed_paths for g in ob.trigger_globs):
            selected.append(ob)
    return selected


def compute_env_fingerprint(repo: pathlib.Path, dependency_files: list[str]) -> dict[str, Any]:
    """Capture interpreter version and digests of declared dependency/lock files."""
    dep_digests: dict[str, str] = {}
    for rel in sorted(dependency_files):
        full = repo / rel
        dep_digests[rel] = _sha256_bytes(full.read_bytes()) if full.is_file() else "MISSING"
    payload = {
        "python": platform.python_version(),
        "platform": sys.platform,
        "dependency_digests": dep_digests,
    }
    return {
        **payload,
        "env_sha256": _sha256_bytes(_canonical_bytes(payload)),
    }


def _collect_ci_identity() -> dict[str, Any]:
    run_id = os.environ.get("GITHUB_RUN_ID")
    repo = os.environ.get("GITHUB_REPOSITORY")
    sha = os.environ.get("GITHUB_SHA")
    server = os.environ.get("GITHUB_SERVER_URL", "https://github.com")
    run_url = f"{server}/{repo}/actions/runs/{run_id}" if (repo and run_id) else None
    return {
        "provider": "github_actions" if run_id else "local",
        "run_id": run_id,
        "run_attempt": os.environ.get("GITHUB_RUN_ATTEMPT"),
        "github_sha": sha,
        "run_url": run_url,
    }


def _verify_checkout_binding(
    repo: pathlib.Path,
    *,
    expect_sha: str | None,
    allow_dirty: bool,
) -> tuple[str, bool]:
    head_sha = _git_out(repo, "rev-parse", "HEAD").decode("utf-8").strip()
    dirty_bytes = _git_out(repo, "status", "--porcelain", "-uall")
    is_dirty = bool(dirty_bytes.strip())
    if expect_sha is not None:
        resolved_expect = _git_out(repo, "rev-parse", expect_sha).decode("utf-8").strip()
        if head_sha != resolved_expect:
            raise PolicyError(
                f"Checkout SHA mismatch: repo HEAD is {head_sha[:12]}, expected {resolved_expect[:12]}. "
                "Refusing to run evidence against the wrong commit."
            )
    if is_dirty and not allow_dirty:
        raise PolicyError(
            "Working tree has uncommitted/untracked changes. Commit first or pass --allow-dirty explicitly."
        )
    return head_sha, is_dirty


def _parse_runner_output(parser: str, rc: int, output: str) -> tuple[int | None, str]:
    if parser == "pytest":
        for ln in reversed(output.splitlines()):
            s = ln.strip()
            if re.search(r"\b(\d+\s+(?:passed|failed|errors?))\b", s):
                total = sum(int(m.group(1)) for m in re.finditer(r"\b(\d+)\s+(passed|failed|errors?|xfailed|xpassed)\b", s))
                return total, s[:160]
        return 0, (output.strip().splitlines()[-1][:160] if output.strip() else "no pytest summary")
    if parser == "unittest":
        m = re.search(r"\bRan\s+(\d+)\s+tests?\s+in\s+[0-9.]+s", output)
        return (int(m.group(1)), m.group(0)) if m else (0, "no unittest summary")
    if parser == "mcp_wiring":
        for ln in output.splitlines():
            if "mcp-wiring:" in ln or "live_tools=" in ln or "live tools verified" in ln:
                return (1 if rc == 0 else 0), ln.strip()[:160]
        return (1 if rc == 0 else 0), f"mcp-wiring exit={rc}"
    last = output.strip().splitlines()[-1][:160] if output.strip() else f"exit={rc}"
    return None, last


def _changed_paths_for_target(
    repo: pathlib.Path,
    *,
    base_ref: str | None,
    allow_dirty: bool,
) -> tuple[list[str], ChangeSet | None]:
    if allow_dirty:
        cs = load_git_change_set(repo, worktree=True)
        paths = sorted({p for e in cs.entries for p in (e.path, e.old_path) if p})
        return paths, cs
    if base_ref:
        raw_ns = _git_out(repo, "diff", "--name-status", "-z", f"{base_ref}..HEAD")
        entries = parse_name_status_z(raw_ns)
        paths = sorted({p for e in entries for p in (e.path, e.old_path) if p})
        cs = load_git_change_set(repo, git_range=f"{base_ref}..HEAD")
        return paths, cs
    return [], None


def _resolve_command(cmd: list[str]) -> list[str]:
    return [sys.executable if tok == "$PYTHON" else tok for tok in cmd]


def execute_policy_obligation(
    repo: pathlib.Path,
    policy: EvidencePolicy,
    obligation_id: str,
    *,
    expect_sha: str | None = None,
    allow_dirty: bool = False,
    hmac_key: str | None = None,
    custom_command_override: list[str] | None = None,
) -> dict[str, Any]:
    """Execute ONLY a pre-registered policy obligation against a verified checkout."""
    if custom_command_override is not None:
        raise PolicyError(
            f"Unregistered command override refused for obligation '{obligation_id}'. "
            "Edit the protected evidence-policy.json instead."
        )
    if obligation_id not in policy.obligations:
        raise PolicyError(f"Unknown policy obligation '{obligation_id}'")

    ob = policy.obligations[obligation_id]
    head_sha, is_dirty = _verify_checkout_binding(repo, expect_sha=expect_sha, allow_dirty=allow_dirty)
    env_fp = compute_env_fingerprint(repo, policy.dependency_files)
    cmd = _resolve_command(ob.command)

    t0 = time.monotonic()
    proc = subprocess.run(
        cmd,
        cwd=str(repo),
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=ob.timeout_s,
        check=False,
    )
    duration_s = round(time.monotonic() - t0, 3)
    combined = (proc.stdout or "") + "\n" + (proc.stderr or "")
    tests_executed, summary = _parse_runner_output(ob.parser, proc.returncode, combined)

    # Re-verify checkout did not drift during execution.
    head_after = _git_out(repo, "rev-parse", "HEAD").decode("utf-8").strip()
    head_changed = head_after != head_sha

    passed = (proc.returncode == 0) and (not head_changed)
    if ob.require_nonzero_tests:
        passed = passed and isinstance(tests_executed, int) and tests_executed > 0
    if head_changed:
        summary = f"checkout_changed_during_run ({head_sha[:12]} -> {head_after[:12]})"

    receipt: dict[str, Any] = {
        "schema_version": POLICY_SCHEMA_VERSION,
        "obligation_id": ob.obligation_id,
        "title": ob.title,
        "verifier_version": GATE_VERIFIER_VERSION,
        "repo": policy.repo_name,
        "policy_sha256": policy.policy_sha256,
        "checked_out_sha": head_sha,
        "worktree_dirty": is_dirty,
        "command_sha256": _sha256_bytes(_canonical_bytes(ob.command)),
        "env_sha256": env_fp["env_sha256"],
        "python_version": env_fp["python"],
        "exit_code": proc.returncode,
        "tests_executed": tests_executed,
        "passed": passed,
        "duration_s": duration_s,
        "result_summary": summary,
        "ci": _collect_ci_identity(),
    }
    receipt["receipt_sha256"] = _sha256_bytes(_canonical_bytes(receipt))
    if hmac_key:
        receipt["signature_hmac_sha256"] = _compute_hmac(receipt, hmac_key)
    return receipt


def evaluate_policy_gate(
    repo: pathlib.Path,
    policy: EvidencePolicy,
    *,
    base_ref: str | None = None,
    receipts: list[dict[str, Any]] | None = None,
    expect_sha: str | None = None,
    allow_dirty: bool = False,
    hmac_key: str | None = None,
    require_signature: bool = False,
) -> dict[str, Any]:
    """Evaluate all required obligations for current checkout against verified receipts."""
    head_sha, is_dirty = _verify_checkout_binding(repo, expect_sha=expect_sha, allow_dirty=allow_dirty)
    env_fp = compute_env_fingerprint(repo, policy.dependency_files)
    changed_paths, _cs = _changed_paths_for_target(repo, base_ref=base_ref, allow_dirty=allow_dirty)
    required = select_required_obligations(policy, changed_paths)

    receipt_by_id: dict[str, dict[str, Any]] = {}
    invalid: list[dict[str, Any]] = []
    for rec in (receipts or []):
        if not isinstance(rec, dict):
            invalid.append({"obligation_id": None, "reason": "non_object_receipt"})
            continue
        oid = rec.get("obligation_id")
        if not isinstance(oid, str) or oid not in policy.obligations:
            invalid.append({"obligation_id": oid, "reason": "unknown_obligation"})
            continue
        declared_sha = rec.get("receipt_sha256")
        body = {k: v for k, v in rec.items() if k not in ("receipt_sha256", "signature_hmac_sha256")}
        if not isinstance(declared_sha, str) or _sha256_bytes(_canonical_bytes(body)) != declared_sha:
            invalid.append({"obligation_id": oid, "reason": "receipt_integrity_mismatch"})
            continue
        if require_signature:
            sig = rec.get("signature_hmac_sha256")
            if not hmac_key or not isinstance(sig, str) or not hmac.compare_digest(sig, _compute_hmac(rec, hmac_key)):
                invalid.append({"obligation_id": oid, "reason": "invalid_or_missing_hmac_signature"})
                continue
        if rec.get("policy_sha256") != policy.policy_sha256:
            invalid.append({"obligation_id": oid, "reason": "policy_sha_mismatch"})
            continue
        if rec.get("checked_out_sha") != head_sha:
            invalid.append({"obligation_id": oid, "reason": "checkout_sha_mismatch"})
            continue
        if rec.get("env_sha256") != env_fp["env_sha256"]:
            invalid.append({"obligation_id": oid, "reason": "env_fingerprint_mismatch"})
            continue
        if rec.get("worktree_dirty") is True and not allow_dirty:
            invalid.append({"obligation_id": oid, "reason": "dirty_worktree_receipt_not_allowed"})
            continue
        expected_cmd_sha = _sha256_bytes(_canonical_bytes(policy.obligations[oid].command))
        if rec.get("command_sha256") != expected_cmd_sha:
            invalid.append({"obligation_id": oid, "reason": "command_mismatch_not_policy_registered"})
            continue
        if rec.get("exit_code") != 0 or rec.get("passed") is not True:
            invalid.append({"obligation_id": oid, "reason": "failed_execution"})
            continue
        ob = policy.obligations[oid]
        if ob.require_nonzero_tests:
            executed = rec.get("tests_executed")
            if not isinstance(executed, int) or isinstance(executed, bool) or executed <= 0:
                invalid.append({"obligation_id": oid, "reason": "zero_tests_executed"})
                continue
        receipt_by_id[oid] = rec

    rows: list[dict[str, Any]] = []
    for ob in required:
        rec = receipt_by_id.get(ob.obligation_id)
        if rec is not None:
            rows.append(
                {
                    "obligation_id": ob.obligation_id,
                    "title": ob.title,
                    "status": "VERIFIED",
                    "checked_out_sha": rec["checked_out_sha"][:12],
                    "tests_executed": rec.get("tests_executed"),
                    "python_version": rec.get("python_version"),
                    "provider": (rec.get("ci") or {}).get("provider", "local"),
                    "run_url": (rec.get("ci") or {}).get("run_url"),
                    "summary": rec.get("result_summary", ""),
                }
            )
        else:
            inv_reasons = [i["reason"] for i in invalid if i.get("obligation_id") == ob.obligation_id]
            rows.append(
                {
                    "obligation_id": ob.obligation_id,
                    "title": ob.title,
                    "status": "INVALIDATED" if inv_reasons else "MISSING",
                    "checked_out_sha": head_sha[:12],
                    "tests_executed": None,
                    "python_version": env_fp["python"],
                    "provider": None,
                    "run_url": None,
                    "summary": ", ".join(inv_reasons) if inv_reasons else ob.description or "Not executed for this commit",
                }
            )

    all_ok = all(r["status"] == "VERIFIED" for r in rows)
    return {
        "ok": all_ok,
        "repo": policy.repo_name,
        "checked_out_sha": head_sha,
        "worktree_dirty": is_dirty,
        "policy_sha256": policy.policy_sha256,
        "env_sha256": env_fp["env_sha256"],
        "python_version": env_fp["python"],
        "require_signature": require_signature,
        "changed_paths": changed_paths,
        "obligations": rows,
        "invalid_receipts": invalid,
    }


def render_gate_markdown(result: dict[str, Any]) -> str:
    verdict = "PASS — All required evidence verified" if result["ok"] else "BLOCK — Missing or invalidated evidence"
    sha_short = str(result.get("checked_out_sha") or "")[:12]
    lines = [
        f"## Evidence Gate: `{verdict}`",
        "",
        f"- **Checked-out SHA**: `{sha_short}` (dirty=`{result.get('worktree_dirty')}`)",
        f"- **Policy SHA-256**: `{str(result.get('policy_sha256'))[:12]}` | **Env SHA-256**: `{str(result.get('env_sha256'))[:12]}` (Python `{result.get('python_version')}`)",
        f"- **Origin HMAC Required**: `{result.get('require_signature')}`",
        "",
        "| Obligation | Status | Tests | Provenance | Summary |",
        "| :--- | :---: | :---: | :--- | :--- |",
    ]
    for row in result.get("obligations") or []:
        icon = {"VERIFIED": "VERIFIED", "MISSING": "MISSING", "INVALIDATED": "INVALIDATED"}.get(row["status"], row["status"])
        tests = "-" if row.get("tests_executed") is None else str(row["tests_executed"])
        prov = f"[CI run]({row['run_url']})" if row.get("run_url") else (row.get("provider") or "-")
        summary = str(row.get("summary") or "").replace("|", "\\|")[:100]
        lines.append(f"| `{row['obligation_id']}` | **{icon}** | {tests} | {prov} | {summary} |")
    if result.get("invalid_receipts"):
        lines.extend(["", "### Invalidated / Rejected Receipts"])
        for inv in result["invalid_receipts"]:
            lines.append(f"- `{inv.get('obligation_id')}`: `{inv.get('reason')}`")
    return "\n".join(lines) + "\n"
