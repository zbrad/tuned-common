"""Tests for agent_rule_paths.AgentRulePaths and rule_file_scan.RuleFileScan.

tests/test_rule_file_scan.sh covers the command line through the bash wrapper;
these cover the Python pieces directly, so they also run on Windows.
"""

import subprocess
from pathlib import Path

import pytest
from agent_rule_paths import AgentRulePaths
from rule_file_scan import RuleFileScan


@pytest.fixture
def paths() -> AgentRulePaths:
    """The real definition from tools/agent_rule_paths.sh."""
    return AgentRulePaths.load()


@pytest.mark.parametrize(
    "path",
    [
        "CLAUDE.md",
        "sub/AGENTS.md",
        "GEMINI.md",
        ".claude/settings.json",
        ".cursor/rules/r.mdc",
        ".cursorrules",
        ".github/copilot-instructions.md",
        ".mcp.json",
    ],
)
def test_is_loadable_matches_rule_files(paths: AgentRulePaths, path: str) -> None:
    """Every documented default-loaded path counts."""
    assert paths.is_loadable(path)


@pytest.mark.parametrize(
    "path",
    [
        "README.md",
        "docs/CLAUDE.md.txt",
        "rules_advisory/AGENTS.md",
        "rules_local/.mcp.json",
    ],
)
def test_is_loadable_skips_other_files_and_homes(
    paths: AgentRulePaths, path: str
) -> None:
    """Ordinary files and files already under the quarantine homes do not count."""
    assert not paths.is_loadable(path)


def test_load_rejects_a_file_without_the_settings(tmp_path: Path) -> None:
    """A source without both assignments is a programming error."""
    source = tmp_path / "agent_rule_paths.sh"
    source.write_text("GPU_TUNED_AGENT_RULE_RE='x'\n", encoding="utf-8")
    with pytest.raises(ValueError, match="GPU_TUNED_AGENT_RULE_HOMES"):
        AgentRulePaths.load(source)


def _git(repo: Path, *args: str) -> None:
    """Run git in `repo`, failing the test on error."""
    subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True)


@pytest.fixture
def fork(tmp_path: Path) -> Path:
    """A fork with one tracked and one untracked rule file, and one under rules_advisory/."""
    repo = tmp_path / "proj"
    subprocess.run(["git", "init", "-q", str(repo)], check=True)
    _git(repo, "remote", "add", "upstream", str(tmp_path / "none.git"))
    (repo / "AGENTS.md").write_text("a", encoding="utf-8")
    (repo / "rules_advisory").mkdir()
    (repo / "rules_advisory" / "CLAUDE.md").write_text("b", encoding="utf-8")
    _git(repo, "add", "-A")
    (repo / "GEMINI.md").write_text("c", encoding="utf-8")
    return repo


def test_here_names_loadable_files_and_returns_zero(
    fork: Path, paths: AgentRulePaths, capsys: pytest.CaptureFixture[str]
) -> None:
    """--here warns with the count and the names, never the contents, and exits 0."""
    assert RuleFileScan(paths).here(fork) == 0
    out = capsys.readouterr().out
    assert "FORK RULE FILES: proj is a fork and has 2 upstream" in out
    assert "  AGENTS.md\n" in out and "  GEMINI.md\n" in out
    assert "rules_advisory" not in out.split("\n")[1]


def test_here_is_silent_for_a_non_fork(
    fork: Path, paths: AgentRulePaths, capsys: pytest.CaptureFixture[str]
) -> None:
    """Without an upstream remote the repo's rule files are its own."""
    _git(fork, "remote", "remove", "upstream")
    assert RuleFileScan(paths).here(fork) == 0
    assert capsys.readouterr().out == ""
