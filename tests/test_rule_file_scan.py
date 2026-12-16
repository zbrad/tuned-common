"""Tests for agent_rule_paths.AgentRulePaths and rule_file_scan.RuleFileScan.

They run the tool's classes directly, so they also run on Windows.
"""

import subprocess
from pathlib import Path

import pytest
from agent_rule_paths import AgentRulePaths
from rule_file_scan import RuleFileScan


@pytest.fixture
def paths() -> AgentRulePaths:
    """The real definition from tools/agent_rule_paths.py."""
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


def test_here_warns_for_a_marker_repo_without_upstream_remote(
    fork: Path, paths: AgentRulePaths, capsys: pytest.CaptureFixture[str]
) -> None:
    """The tracked .upstream marker makes a repo count as a fork."""
    _git(fork, "remote", "remove", "upstream")
    (fork / ".upstream").write_text(
        "https://github.com/other/x.git\n", encoding="utf-8"
    )
    assert RuleFileScan(paths).here(fork) == 0
    assert "FORK RULE FILES: proj is a fork" in capsys.readouterr().out


def test_fleet_counts_automation_without_marking_files(
    clean_fork: Path,
    tmp_path: Path,
    paths: AgentRulePaths,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """auto=N is reported; automation alone does not make the fork FILES."""
    (clean_fork / ".github").mkdir()
    (clean_fork / ".github" / "ci.yml").write_text("x", encoding="utf-8")
    _git(clean_fork, "add", ".github/ci.yml")
    assert RuleFileScan(paths).fleet([str(tmp_path)]) == 0
    assert "auto=1" in capsys.readouterr().out


def test_here_is_silent_for_a_non_fork(
    fork: Path, paths: AgentRulePaths, capsys: pytest.CaptureFixture[str]
) -> None:
    """Without an upstream remote the repo's rule files are its own."""
    _git(fork, "remote", "remove", "upstream")
    assert RuleFileScan(paths).here(fork) == 0
    assert capsys.readouterr().out == ""


@pytest.fixture
def clean_fork(tmp_path: Path) -> Path:
    """A fork with a tracked file that is not a rule file."""
    repo = tmp_path / "clean"
    subprocess.run(["git", "init", "-q", str(repo)], check=True)
    _git(repo, "remote", "add", "upstream", str(tmp_path / "none.git"))
    (repo / "f").write_text("x", encoding="utf-8")
    _git(repo, "add", "f")
    return repo


def test_here_is_silent_for_a_clean_fork(
    clean_fork: Path, paths: AgentRulePaths, capsys: pytest.CaptureFixture[str]
) -> None:
    """A fork with no loadable rule files prints nothing."""
    assert RuleFileScan(paths).here(clean_fork) == 0
    assert capsys.readouterr().out == ""


def test_here_is_silent_outside_a_repo(
    tmp_path: Path, paths: AgentRulePaths, capsys: pytest.CaptureFixture[str]
) -> None:
    """A directory that is not in any git repo prints nothing."""
    assert RuleFileScan(paths).here(tmp_path) == 0
    assert capsys.readouterr().out == ""


def test_here_never_prints_file_contents(
    fork: Path, paths: AgentRulePaths, capsys: pytest.CaptureFixture[str]
) -> None:
    """Only names are printed: no line is a rule file's text."""
    RuleFileScan(paths).here(fork)
    lines = [line.strip() for line in capsys.readouterr().out.splitlines()]
    assert not {"a", "b", "c"} & set(lines)


def test_fleet_lists_forks_with_files_and_returns_one(
    fork: Path,
    clean_fork: Path,
    tmp_path: Path,
    paths: AgentRulePaths,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """A root holding a fork with files exits 1 and lists both forks."""
    assert RuleFileScan(paths).fleet([str(tmp_path)]) == 1
    out = capsys.readouterr().out
    assert "FILES  proj " in out and "ok     clean " in out


def test_fleet_quiet_hides_clean_forks(
    fork: Path,
    clean_fork: Path,
    tmp_path: Path,
    paths: AgentRulePaths,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """--quiet prints only the forks that have files."""
    assert RuleFileScan(paths).fleet(["--quiet", str(tmp_path)]) == 1
    out = capsys.readouterr().out
    assert "proj" in out and "clean" not in out


def test_fleet_returns_zero_for_clean_roots(
    clean_fork: Path, tmp_path: Path, paths: AgentRulePaths
) -> None:
    """A root whose forks are all clean exits 0."""
    assert RuleFileScan(paths).fleet([str(tmp_path)]) == 0


def test_main_without_a_mode_prints_usage_and_returns_one(
    capsys: pytest.CaptureFixture[str],
) -> None:
    """No --here or --fleet: usage text and exit 1."""
    assert RuleFileScan.main([]) == 1
    assert "--fleet" in capsys.readouterr().out
