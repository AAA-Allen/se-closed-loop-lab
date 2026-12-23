"""Unit & real-bug replay tests for se_loop.probes (host wiring, persistence, cross-enum)."""

from __future__ import annotations

import pathlib
import sys

LAB_ROOT = pathlib.Path(__file__).resolve().parent.parent
if str(LAB_ROOT) not in sys.path:
    sys.path.insert(0, str(LAB_ROOT))

from se_loop.probes import (  # noqa: E402
    probe_cross_enum_dispatch,
    probe_host_wiring,
    probe_persistence_risk,
)


def test_host_wiring_catches_missing_codex_tool(tmp_path: pathlib.Path) -> None:
    cfg = tmp_path / "config.toml"
    cfg.write_text(
        '[mcp_servers.flow]\nenabled_tools = ["flow_diagnose", "flow_investigate"]\n',
        encoding="utf-8",
    )
    diff = (
        "+++ b/mcp_server.py\n"
        '+    tool("flow_continue", "Continue investigation.", ["event_id", "pipeline_id"]),\n'
    )
    hits = probe_host_wiring(diff, [cfg])
    assert len(hits) == 1
    assert hits[0].probe_id == "HOST_WIRING_MISSING_TOOL"
    assert hits[0].symbol == "flow_continue"

    # Once allowlist includes flow_continue -> ZERO findings!
    cfg.write_text(
        '[mcp_servers.flow]\nenabled_tools = ["flow_diagnose", "flow_investigate", "flow_continue"]\n',
        encoding="utf-8",
    )
    assert probe_host_wiring(diff, [cfg]) == []


def test_persistence_probe_flags_untested_migration_and_lease() -> None:
    diff_untested = (
        "+++ b/flow.py\n"
        '+    db.execute("ALTER TABLE pending_investigations ADD COLUMN state TEXT")\n'
        '+    db.execute("UPDATE pending_investigations SET state=\'RUNNING\'")\n'
        "+++ b/test_flow.py\n"
        "+def test_happy_path():\n"
        "+    assert True\n"
    )
    hits = probe_persistence_risk(diff_untested)
    ids = {h.probe_id for h in hits}
    assert "PERSISTENCE_UNVERIFIED_MIGRATION" in ids
    assert "CONCURRENCY_UNVERIFIED_LEASE" in ids

    diff_tested = (
        diff_untested
        + "+def test_legacy_migration_and_in_progress_lease():\n"
        + "+    assert True\n"
    )
    assert probe_persistence_risk(diff_tested) == []


def test_cross_enum_probe_catches_evidence_py_continue_gap(tmp_path: pathlib.Path) -> None:
    (tmp_path / "evidence.py").write_text(
        'def expand(data):\n    if data["operation"] not in ("diagnose", "investigate"):\n        return False\n    return True\n',
        encoding="utf-8",
    )
    diff = (
        "+++ b/flow.py\n"
        '+    saved = save(db, "continue", start, usage, advisor, result)\n'
    )
    hits = probe_cross_enum_dispatch(diff, tmp_path)
    assert len(hits) == 1
    assert hits[0].probe_id == "CROSS_ENUM_MISSING_OPERATION"
    assert hits[0].symbol == "continue"

    (tmp_path / "evidence.py").write_text(
        'def expand(data):\n    if data["operation"] not in ("diagnose", "investigate", "continue"):\n        return False\n    return True\n',
        encoding="utf-8",
    )
    assert probe_cross_enum_dispatch(diff, tmp_path) == []


def test_persistence_probe_ignores_readonly_pragma_table_info() -> None:
    diff = (
        "+++ b/scripts/study.py\n"
        "+    if [r[1] for r in con.execute('PRAGMA table_info(' + table + ')')] != columns:\n"
        "+        raise RuntimeError('schema mismatch')\n"
    )
    assert probe_persistence_risk(diff) == []
