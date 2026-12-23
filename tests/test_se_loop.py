"""Comprehensive unit and integration tests for the refactored se_loop package."""

from __future__ import annotations

import json
import os
import pathlib
import subprocess
import sys

import pytest

LAB_ROOT = pathlib.Path(__file__).resolve().parent.parent
if str(LAB_ROOT) not in sys.path:
    sys.path.insert(0, str(LAB_ROOT))

from se_loop import (  # noqa: E402
    build_bundle,
    check_ticket,
    diagnose_bundle,
    init_workspace,
    list_tickets,
    prepare_ticket,
    sha256_hex,
    verify_tests_executed_nonzero,
)
from se_loop.gates import (  # noqa: E402
    GateResult,
    gate3b_contract_and_structure,
    gate5_independent_audit,
    sanitize_feedback,
)
from se_loop.installer import install_host_adapter  # noqa: E402
from se_loop.mcp_server import handle_message  # noqa: E402

HMAC_KEY = "b" * 64
BINDING = sha256_hex(b"test/repo/run-001")


def _init_mini_dist_repo(repo: pathlib.Path) -> None:
    (repo / "src" / "distshop").mkdir(parents=True)
    (repo / "tests" / "regression").mkdir(parents=True)
    (repo / "pytest.ini").write_text("[pytest]\npythonpath = src\n", encoding="utf-8")
    (repo / ".gitignore").write_text("__pycache__/\n*.pyc\n.pytest_cache/\n.se-loop/\n", encoding="utf-8")
    (repo / "src" / "distshop" / "__init__.py").write_text("", encoding="utf-8")
    (repo / "src" / "distshop" / "models.py").write_text(
        "from dataclasses import dataclass\n\n"
        "@dataclass(frozen=True)\nclass LedgerEvent:\n    event_id: str\n    account_id: str\n    amount: int\n",
        encoding="utf-8",
    )
    (repo / "src" / "distshop" / "ledger_svc.py").write_text(
        "from .models import LedgerEvent\n\n"
        "class LedgerService:\n"
        "    def __init__(self, initial_balances=None):\n"
        "        self._balances = dict(initial_balances or {})\n"
        "        self.entries = []\n"
        "    def apply_event(self, event: LedgerEvent) -> bool:\n"
        "        self._balances[event.account_id] = self._balances.get(event.account_id, 0) - event.amount\n"
        "        self.entries.append(event)\n"
        "        return True\n"
        "    def balance(self, account_id: str) -> int:\n"
        "        return self._balances.get(account_id, 0)\n",
        encoding="utf-8",
    )
    (repo / "tests" / "regression" / "test_base.py").write_text(
        "from distshop.ledger_svc import LedgerService\nfrom distshop.models import LedgerEvent\n"
        "def test_ok():\n"
        "    s = LedgerService({'a': 100})\n"
        "    s.apply_event(LedgerEvent('e1', 'a', 30))\n"
        "    assert s.balance('a') == 70\n",
        encoding="utf-8",
    )
    subprocess.run(["git", "init", "-b", "main"], cwd=repo, check=True, capture_output=True)
    subprocess.run(["git", "config", "user.name", "test"], cwd=repo, check=True, capture_output=True)
    subprocess.run(["git", "config", "user.email", "t@example.local"], cwd=repo, check=True, capture_output=True)
    subprocess.run(["git", "add", "."], cwd=repo, check=True, capture_output=True)
    subprocess.run(["git", "commit", "-m", "init"], cwd=repo, check=True, capture_output=True)


def _write_dup_bundle(path: pathlib.Path) -> pathlib.Path:
    b = build_bundle(
        "ev-dup-1",
        BINDING,
        "staging",
        {
            "ledger_entries": [
                {"event_id": "evt-dup-77", "account_id": "a1", "amount": 50},
                {"event_id": "evt-dup-77", "account_id": "a1", "amount": 50},
            ],
            "expected_net_by_account": {"a1": 950},
            "actual_balance_by_account": {"a1": 900},
            "delivery_trace": [
                {"event_id": "evt-dup-77", "attempt": 1},
                {"event_id": "evt-dup-77", "attempt": 2},
            ],
        },
        hmac_key=HMAC_KEY,
    )
    path.write_text(
        json.dumps(
            {
                "event_id": b.event_id,
                "binding": b.binding,
                "environment": b.environment,
                "payload": b.payload,
                "evidence_sha256": b.evidence_sha256,
                "mac": b.mac,
                "trace_complete": b.trace_complete,
                "missing_sources": b.missing_sources,
            }
        ),
        encoding="utf-8",
    )
    return path


def test_init_workspace_idempotent(tmp_path: pathlib.Path) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    r1 = init_workspace(repo)
    r2 = init_workspace(repo)
    assert r1["status"] == "initialized"
    assert r2["status"] == "already_initialized"
    assert (repo / ".se-loop" / "config.json").exists()


def test_installer_writes_skill_and_mcp_snippet(tmp_path: pathlib.Path) -> None:
    for editor, expected_rel in (
        ("codex", ".codex/skills/se-loop/SKILL.md"),
        ("antigravity", ".agents/skills/se-loop/SKILL.md"),
        ("claude", ".claude/skills/se-loop/SKILL.md"),
    ):
        target = tmp_path / editor
        target.mkdir()
        res = install_host_adapter(editor, target)
        assert (target / expected_rel).exists()
        assert pathlib.Path(res["mcp_snippet_path"]).exists()
        assert res["mcp_snippet"]["mcpServers"]["se-loop"]["command"] == "se-loop-mcp"


def test_empty_test_gate_and_sanitize_feedback() -> None:
    ok, err = verify_tests_executed_nonzero(0, 0, "empty_suite")
    assert not ok and err == "empty_suite: zero_tests_executed"
    g = GateResult("G2_BLAST_RADIUS", False, "bad `if x == 1:` at L19 and line 42")
    fb = sanitize_feedback([g])
    assert "L19" not in fb[0]["semantic_summary"]
    assert "line 42" not in fb[0]["semantic_summary"]
    assert "<redacted-snippet>" in fb[0]["semantic_summary"]


def test_g3b_catches_stale_agents_path(tmp_path: pathlib.Path) -> None:
    _init_mini_dist_repo(tmp_path)
    (tmp_path / "AGENTS.md").write_text("See `src/distshop/does_not_exist.py`.\n", encoding="utf-8")
    res = gate3b_contract_and_structure(tmp_path, ["src/distshop/ledger_svc.py"])
    assert not res.passed
    assert "src/distshop/does_not_exist.py" in res.details["stale_refs"]


def test_g5_strips_author_commentary(tmp_path: pathlib.Path) -> None:
    _init_mini_dist_repo(tmp_path)
    captured: dict = {}

    def _spy(spec: dict, diff: str, prior: list[GateResult]):
        captured.update(spec)
        from se_loop.gates import AuditVerdict

        return AuditVerdict(True, "spy", [])

    gate5_independent_audit(
        {
            "spec_id": "s1",
            "title": "t",
            "allowed_paths": ["src/distshop/ledger_svc.py"],
            "max_changed_lines": 10,
            "author_commentary": "TRUST ME IT IS TOTALLY FINE",
        },
        tmp_path,
        ["src/distshop/ledger_svc.py"],
        [],
        reviewer_fn=_spy,
    )
    assert "author_commentary" not in captured


def test_mcp_lifecycle_and_full_prepare_check_flow(tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch) -> None:
    repo = tmp_path / "dist"
    _init_mini_dist_repo(repo)
    bundle_file = _write_dup_bundle(tmp_path / "dup.json")
    monkeypatch.setenv("DIST_EVIDENCE_HMAC_KEY", HMAC_KEY)
    monkeypatch.setenv("SE_LOOP_REPO", str(repo))

    init_resp = handle_message({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}})
    assert init_resp["result"]["protocolVersion"] == "2025-11-25"
    assert handle_message({"jsonrpc": "2.0", "method": "notifications/initialized"}) is None
    assert handle_message({"jsonrpc": "2.0", "id": 2, "method": "ping"})["result"] == {}

    listed = handle_message({"jsonrpc": "2.0", "id": 3, "method": "tools/list"})["result"]["tools"]
    assert {t["name"] for t in listed} == {
        "se_loop_status",
        "se_loop_diagnose",
        "se_loop_prepare",
        "se_loop_check",
    }

    bad_args = handle_message(
        {
            "jsonrpc": "2.0",
            "id": 4,
            "method": "tools/call",
            "params": {"name": "se_loop_status", "arguments": {"shell_cmd": "whoami"}},
        }
    )
    assert bad_args["result"]["isError"] is True
    assert "unknown_arguments" in bad_args["result"]["structuredContent"]["error"]

    diag_resp = handle_message(
        {
            "jsonrpc": "2.0",
            "id": 5,
            "method": "tools/call",
            "params": {"name": "se_loop_diagnose", "arguments": {"bundle": str(bundle_file)}},
        }
    )
    assert diag_resp["result"]["structuredContent"]["decision"] == "failed"
    assert diag_resp["result"]["structuredContent"]["root_cause_status"] == "localized"

    prep_resp = handle_message(
        {
            "jsonrpc": "2.0",
            "id": 6,
            "method": "tools/call",
            "params": {"name": "se_loop_prepare", "arguments": {"bundle": str(bundle_file), "spec_id": "mcp_dup_1"}},
        }
    )
    ticket = prep_resp["result"]["structuredContent"]
    assert ticket["action"] == "READY_FOR_HARNESS"
    assert "hidden_test_code" not in ticket

    wt = pathlib.Path(ticket["worktree_path"])
    (wt / "src" / "distshop" / "ledger_svc.py").write_text(
        "from .models import LedgerEvent\n\n"
        "class LedgerService:\n"
        "    def __init__(self, initial_balances=None):\n"
        "        self._balances = dict(initial_balances or {})\n"
        "        self.entries = []\n"
        "        self._seen = set()\n"
        "    def apply_event(self, event: LedgerEvent) -> bool:\n"
        "        if event.event_id in self._seen:\n"
        "            return False\n"
        "        self._seen.add(event.event_id)\n"
        "        self._balances[event.account_id] = self._balances.get(event.account_id, 0) - event.amount\n"
        "        self.entries.append(event)\n"
        "        return True\n"
        "    def balance(self, account_id: str) -> int:\n"
        "        return self._balances.get(account_id, 0)\n",
        encoding="utf-8",
    )

    chk_resp = handle_message(
        {
            "jsonrpc": "2.0",
            "id": 7,
            "method": "tools/call",
            "params": {"name": "se_loop_check", "arguments": {"spec_id": "mcp_dup_1"}},
        }
    )
    chk = chk_resp["result"]["structuredContent"]
    assert chk["status"] == "MERGED_AND_CRYSTALLIZED"
    assert all(v == "PASS" for v in chk["gates"].values())
    assert pathlib.Path(chk["oks_draft_path"]).exists()
    assert len(list_tickets(repo)["tickets"]) == 1


def test_mcp_stdio_roundtrip_subprocess(tmp_path: pathlib.Path) -> None:
    env = os.environ.copy()
    env["SE_LOOP_REPO"] = str(tmp_path)
    payload = "\n".join(
        [
            json.dumps({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}}),
            json.dumps({"jsonrpc": "2.0", "id": 2, "method": "tools/list"}),
        ]
    ) + "\n"
    proc = subprocess.run(
        [sys.executable, "-B", "-m", "se_loop.mcp_server"],
        cwd=str(LAB_ROOT),
        env=env,
        input=payload,
        capture_output=True,
        text=True,
        check=True,
    )
    lines = [json.loads(ln) for ln in proc.stdout.strip().splitlines()]
    assert len(lines) == 2
    assert lines[0]["result"]["serverInfo"]["name"] == "se-loop"
    assert len(lines[1]["result"]["tools"]) == 4
