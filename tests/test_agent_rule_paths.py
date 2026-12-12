"""tools/agent_rule_paths.py agrees with dotfiles' copy of the pattern.

dotfiles' quarantine_instructions.py is standalone, so it keeps its own AGENT_RULE_RE;
the two must not drift (J5). Skips without the dotfiles checkout ($DOTFILES_DIR, else
~/gh/dotfiles). Until 2026-12-11 tests/test_upstream_sync.sh made this check against
agent_rule_paths.sh and dotfiles' quarantine-instructions.sh.
"""

import importlib.util
import os
from pathlib import Path

import pytest

from agent_rule_paths import RULE_RE, AgentRulePaths

DOTFILES = Path(os.environ.get("DOTFILES_DIR") or Path.home() / "gh" / "dotfiles")
TOOL = DOTFILES / "common" / "quarantine_instructions.py"


@pytest.mark.skipif(not TOOL.is_file(), reason=f"needs the dotfiles checkout ({TOOL})")
def test_agent_rule_paths_pattern_equals_dotfiles(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.syspath_prepend(str(TOOL.parent))  # it imports its sibling modules
    spec = importlib.util.spec_from_file_location("dotfiles_quarantine", TOOL)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    assert module.AGENT_RULE_RE == RULE_RE


def test_agent_rule_paths_load_is_the_definition() -> None:
    paths = AgentRulePaths.load()
    assert paths.is_loadable("sub/CLAUDE.md")
    assert not paths.is_loadable("rules_advisory/CLAUDE.md")
    assert not paths.is_loadable("rules_local/.claude/settings.json")
