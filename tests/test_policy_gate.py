"""Trust & anti-forgery tests for the lean 3-part PR Evidence Gate (`se_loop.policy_gate`)."""

from __future__ import annotations

import json
import pathlib
import subprocess
import sys

import pytest

LAB_ROOT = pathlib.Path(__file__).resolve().parent.parent
if str(LAB_ROOT) not in sys.path:
    sys.path.insert(0, str(LAB_ROOT))

from se_loop.policy_gate import (  # noqa: E402
    PolicyError,
    evaluate_policy_gate,
    execute_policy_obligation,
    load_policy,
    render_gate_markdown,
)


def _git(repo: pathlib.Path, *args: str) -> str:
    p = subprocess.run(["git", "-C", str(repo), *args], capture_output=True, text=True, check=True)
    return p.stdout.strip()


def _setup_demo_repo(tmp_path: pathlib.Path) -> tuple[pathlib.Path, pathlib.Path, str, str]:
    repo = tmp_path / "svc"
    repo.mkdir()
    _git(repo, "init", "-b", "main")
    _git(repo, "config", "user.email", "ci@example.com")
    _git(repo, "config", "user.name", "CI")

    (repo / "pyproject.toml").write_text('[project]\nname="svc"\nversion="0.1.0"\n', encoding="utf-8")
    (repo / "app.py").write_text("VALUE = 1\n", encoding="utf-8")
    (repo / "tests").mkdir()
    (repo / "tests" / "test_app.py").write_text(
        "import app\ndef test_val():\n    assert app.VALUE >= 1\n",
        encoding="utf-8",
    )
    policy_path = repo / "evidence-policy.json"
    policy_path.write_text(
        json.dumps(
            {
                "schema_version": 1,
                "repo": "example/svc",
                "dependency_files": ["pyproject.toml"],
                "obligations": [
                    {
                        "id": "EV_CORE",
                        "title": "Core tests",
                        "always": True,
                        "parser": "pytest",
                        "command": ["$PYTHON", "-B", "-m", "pytest", "-q"],
                    },
                    {
                        "id": "EV_DB",
                        "title": "DB migration test",
                        "triggers": ["db/**"],
                        "always": False,
                        "parser": "exit_code",
                        "command": ["$PYTHON", "-B", "-c", "print('db ok')"],
                    },
                ],
            }
        ),
        encoding="utf-8",
    )
    _git(repo, "add", "-A")
    _git(repo, "commit", "-m", "base")
    base_sha = _git(repo, "rev-parse", "HEAD")

    (repo / "app.py").write_text("VALUE = 2\n", encoding="utf-8")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-m", "change")
    head_sha = _git(repo, "rev-parse", "HEAD")
    return repo, policy_path, base_sha, head_sha


def test_unregistered_command_override_is_refused(tmp_path: pathlib.Path) -> None:
    repo, policy_path, _base, head = _setup_demo_repo(tmp_path)
    policy = load_policy(policy_path)
    with pytest.raises(PolicyError, match="Unregistered command override refused"):
        execute_policy_obligation(
            repo,
            policy,
            "EV_CORE",
            expect_sha=head,
            custom_command_override=[sys.executable, "-c", "print('10 passed')"],
        )


def test_checkout_sha_mismatch_and_dirty_worktree_refused(tmp_path: pathlib.Path) -> None:
    repo, policy_path, base, _head = _setup_demo_repo(tmp_path)
    policy = load_policy(policy_path)

    # Wrong SHA (base != HEAD) -> REFUSED
    with pytest.raises(PolicyError, match="Checkout SHA mismatch"):
        execute_policy_obligation(repo, policy, "EV_CORE", expect_sha=base)

    # Dirty worktree -> REFUSED
    (repo / "app.py").write_text("VALUE = 99\n", encoding="utf-8")
    with pytest.raises(PolicyError, match="uncommitted/untracked"):
        execute_policy_obligation(repo, policy, "EV_CORE")


def test_hmac_signature_env_and_policy_drift_invalidate_receipts(tmp_path: pathlib.Path) -> None:
    repo, policy_path, base, head = _setup_demo_repo(tmp_path)
    policy = load_policy(policy_path)
    secret = "ci-secret-key"

    # Execute with HMAC signing
    rec = execute_policy_obligation(repo, policy, "EV_CORE", expect_sha=head, hmac_key=secret)
    assert rec["passed"] is True
    assert rec["tests_executed"] == 1

    # Valid with matching secret -> VERIFIED + readable Markdown
    res_ok = evaluate_policy_gate(
        repo, policy, base_ref=base, receipts=[rec], expect_sha=head, hmac_key=secret, require_signature=True
    )
    assert res_ok["ok"] is True
    md = render_gate_markdown(res_ok)
    assert "VERIFIED" in md
    assert head[:12] in md

    # Self-signed / missing HMAC -> REFUSED!
    forged = dict(rec)
    forged.pop("signature_hmac_sha256", None)
    res_forged = evaluate_policy_gate(
        repo, policy, base_ref=base, receipts=[forged], expect_sha=head, hmac_key=secret, require_signature=True
    )
    assert res_forged["ok"] is False
    assert res_forged["obligations"][0]["status"] == "INVALIDATED"
    assert res_forged["invalid_receipts"][0]["reason"] == "invalid_or_missing_hmac_signature"

    # Wrong HMAC key -> REFUSED!
    res_wrong_key = evaluate_policy_gate(
        repo, policy, base_ref=base, receipts=[rec], expect_sha=head, hmac_key="agent-guess", require_signature=True
    )
    assert res_wrong_key["ok"] is False

    # Change dependency file -> env_fingerprint_mismatch!
    (repo / "pyproject.toml").write_text('[project]\nname="svc"\nversion="0.2.0"\n', encoding="utf-8")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-m", "bump dep")
    new_head = _git(repo, "rev-parse", "HEAD")
    res_env = evaluate_policy_gate(
        repo, policy, base_ref=base, receipts=[rec], expect_sha=new_head, hmac_key=secret, require_signature=True
    )
    assert res_env["ok"] is False
    assert res_env["invalid_receipts"][0]["reason"] == "checkout_sha_mismatch"

    # Even if we check on same SHA after modifying pyproject.toml (allow_dirty=True) -> env_fingerprint_mismatch
    (repo / "pyproject.toml").write_text('[project]\nname="svc"\nversion="0.3.0"\n', encoding="utf-8")
    res_dirty_env = evaluate_policy_gate(
        repo, policy, base_ref=base, receipts=[rec], expect_sha=new_head, allow_dirty=True, hmac_key=secret, require_signature=True
    )
    assert res_dirty_env["ok"] is False


def test_trigger_path_adds_missing_obligation_without_running_it(tmp_path: pathlib.Path) -> None:
    repo, policy_path, base, head = _setup_demo_repo(tmp_path)
    (repo / "db").mkdir()
    (repo / "db" / "migrate.sql").write_text("ALTER TABLE t ADD COLUMN c INT;\n", encoding="utf-8")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-m", "add db migration")
    head2 = _git(repo, "rev-parse", "HEAD")

    policy = load_policy(policy_path)
    core_rec = execute_policy_obligation(repo, policy, "EV_CORE", expect_sha=head2)
    assert core_rec["passed"] is True

    # EV_CORE green, yet EV_DB is triggered by db/migrate.sql -> BLOCKED as MISSING!
    res = evaluate_policy_gate(repo, policy, base_ref=base, receipts=[core_rec], expect_sha=head2)
    assert res["ok"] is False
    statuses = {r["obligation_id"]: r["status"] for r in res["obligations"]}
    assert statuses == {"EV_CORE": "VERIFIED", "EV_DB": "MISSING"}
    md = render_gate_markdown(res)
    assert "MISSING" in md and "EV_DB" in md
