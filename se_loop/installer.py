"""Host adapter installer (Codex / Antigravity / Claude Code) modeled after `oks skills-install`."""

from __future__ import annotations

import json
import pathlib
import shutil
from typing import Any

SKILL_SOURCE = pathlib.Path(__file__).resolve().parent.parent / "skills" / "se-loop" / "SKILL.md"
_SUPPORTED_EDITORS = ("codex", "antigravity", "claude")

_DEFAULT_SKILL_SUBDIR = {
    "codex": pathlib.Path(".codex/skills/se-loop/SKILL.md"),
    "antigravity": pathlib.Path(".agents/skills/se-loop/SKILL.md"),
    "claude": pathlib.Path(".claude/skills/se-loop/SKILL.md"),
}


def build_mcp_config_snippet(repo_path: pathlib.Path) -> dict[str, Any]:
    """Return a non-destructive MCP stdio config snippet ready to merge into the host."""
    return {
        "mcpServers": {
            "se-loop": {
                "command": "se-loop-mcp",
                "args": [],
                "env": {"SE_LOOP_REPO": str(repo_path.resolve())},
            }
        }
    }


def install_host_adapter(
    editor: str,
    target_dir: pathlib.Path,
) -> dict[str, Any]:
    """Install the minimal se-loop entry Skill and emit the MCP config snippet (never clobbers user config)."""
    ed = editor.strip().lower()
    if ed not in _SUPPORTED_EDITORS:
        raise ValueError(f"Unsupported editor {editor!r}; choose one of {_SUPPORTED_EDITORS}.")
    if not SKILL_SOURCE.exists():
        raise FileNotFoundError(f"Missing minimal Skill source: {SKILL_SOURCE}")

    target_dir = target_dir.resolve()
    skill_dst = target_dir / _DEFAULT_SKILL_SUBDIR[ed]
    skill_dst.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(SKILL_SOURCE, skill_dst)

    snippet = build_mcp_config_snippet(target_dir)
    snippet_path = target_dir / ".se-loop" / f"mcp-{ed}.json"
    snippet_path.parent.mkdir(parents=True, exist_ok=True)
    snippet_path.write_text(json.dumps(snippet, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")

    return {
        "editor": ed,
        "skill_installed": str(skill_dst),
        "mcp_snippet_path": str(snippet_path),
        "mcp_snippet": snippet,
    }
