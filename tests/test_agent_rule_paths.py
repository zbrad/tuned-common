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

from agent_rule_paths import AUTOMATION_RE, RULE_RE, UPSTREAM_MARKER, AgentRulePaths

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
    assert module.AUTOMATION_RE == AUTOMATION_RE


@pytest.mark.skipif(
    not (TOOL.parent / "hook_dispatch.py").is_file(),
    reason="needs the dotfiles checkout",
)
def test_upstream_marker_name_equals_dotfiles_hook_dispatch(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    spec = importlib.util.spec_from_file_location(
        "dotfiles_hook_dispatch", TOOL.parent / "hook_dispatch.py"
    )
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    assert module.UPSTREAM_MARKER == UPSTREAM_MARKER


@pytest.mark.parametrize(
    "path, expected",
    [
        (".github/workflows/ci.yml", True),
        ("sub/.github/dependabot.yml", True),
        (".buildkite/pipeline.yml", True),
        (".circleci/config.yml", True),
        (".gitlab-ci.yml", True),
        (".pre-commit-config.yaml", True),
        ("a/.pre-commit-config.yml", True),
        (".github/copilot-instructions.md", False),
        ("advisory_github/.github/workflows/ci.yml", False),
        ("rules_local/.github/workflows/l.yml", False),
        ("github/workflows/ci.yml", False),
        (".pre-commit-hooks.yaml", False),
    ],
)
def test_is_automation(path: str, expected: bool) -> None:
    assert AgentRulePaths.load().is_automation(path) is expected


def test_has_upstream_marker_only_at_the_top_level(tmp_path: Path) -> None:
    assert not AgentRulePaths.has_upstream_marker(tmp_path)
    (tmp_path / "sub").mkdir()
    (tmp_path / "sub" / ".upstream").write_text("x\n")
    assert not AgentRulePaths.has_upstream_marker(tmp_path)
    (tmp_path / ".upstream").write_text("https://github.com/other/thing.git\n")
    assert AgentRulePaths.has_upstream_marker(tmp_path)


def test_agent_rule_paths_load_is_the_definition() -> None:
    paths = AgentRulePaths.load()
    assert paths.is_loadable("sub/CLAUDE.md")
    assert not paths.is_loadable("rules_advisory/CLAUDE.md")
    assert not paths.is_loadable("rules_local/.claude/settings.json")
