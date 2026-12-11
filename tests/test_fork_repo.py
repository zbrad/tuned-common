"""Unit tests for tuned_common.fork_repo (ForkRepo), with gh replaced (no network)."""

import subprocess
from pathlib import Path
from subprocess import CompletedProcess
from typing import Callable, Optional

import pytest

from tuned_common.fork_repo import FORK_NOTICE, QUARANTINE_TOOL, ForkRepo
from tuned_common.gh_cli import GhCli


class AnsweringGh(GhCli):
    """GhCli answering `gh api repos/<slug>` from a table; anything else fails."""

    def __init__(self, answers: dict[str, str]) -> None:
        self.answers = answers

    def _run(self, argv: list[str], stdin: Optional[str]) -> CompletedProcess[str]:
        reply = self.answers.get(argv[1]) if argv[0] == "api" else None
        if reply is None:
            return CompletedProcess(argv, 1, "", "not found")
        return CompletedProcess(argv, 0, reply + "\n", "")


@pytest.fixture
def fork(tmp_path: Path, git_commit_at: Callable[[str], Path]) -> Path:
    """A repo with GitHub-style origin and upstream remotes."""
    repo = git_commit_at("2026-12-10T06:30:00-08:00")
    for name, url in [
        ("origin", "git@github.com:zbrad/cuvs.git"),
        ("upstream", "https://github.com/rapidsai/cuvs.git"),
    ]:
        subprocess.run(["git", "-C", str(repo), "remote", "add", name, url], check=True)
    return repo


def test_fork_repo_remote_parses_github(fork: Path) -> None:
    repo = ForkRepo(fork, AnsweringGh({}))
    origin = repo.remote("origin")
    assert origin is not None and origin.slug == "zbrad/cuvs"
    assert repo.remote("nope") is None


def test_fork_repo_parent_matches_by_id_across_rename(fork: Path) -> None:
    # GitHub lists the parent under its new name; the IDs still agree.
    gh = AnsweringGh(
        {"repos/zbrad/cuvs": "4242 NVIDIA/cuvs", "repos/rapidsai/cuvs": "4242"}
    )
    assert ForkRepo(fork, gh).parent_mismatch() is None


def test_fork_repo_parent_mismatch_other_id(fork: Path) -> None:
    gh = AnsweringGh(
        {"repos/zbrad/cuvs": "1 someone/cuvs", "repos/rapidsai/cuvs": "4242"}
    )
    message = ForkRepo(fork, gh).parent_mismatch()
    assert message is not None and "'someone/cuvs' (id 1)" in message


def test_fork_repo_parent_mismatch_when_gh_fails(fork: Path) -> None:
    message = ForkRepo(fork, AnsweringGh({})).parent_mismatch()
    assert message is not None and "id unknown" in message


def test_fork_repo_parent_mismatch_non_github_remote(fork: Path) -> None:
    subprocess.run(
        ["git", "-C", str(fork), "remote", "set-url", "upstream", "/srv/up.git"],
        check=True,
    )
    message = ForkRepo(fork, AnsweringGh({})).parent_mismatch()
    assert message is not None and "github.com" in message


def test_fork_repo_quarantine_tool_found_or_none(tmp_path: Path) -> None:
    assert ForkRepo.quarantine_tool(str(tmp_path)) is None
    assert ForkRepo.quarantine_tool("") is None
    tool = tmp_path / QUARANTINE_TOOL
    tool.parent.mkdir(parents=True)
    tool.write_text("")
    assert ForkRepo.quarantine_tool(str(tmp_path)) == tool


def test_fork_repo_quarantine_runs_tool_on_checkout(tmp_path: Path, fork: Path) -> None:
    tool = tmp_path / "q.py"
    out = tmp_path / "argv.txt"
    tool.write_text(
        f"import sys; open({str(out)!r}, 'w').write(' '.join(sys.argv[1:]))\n"
    )
    assert (
        ForkRepo(fork, AnsweringGh({})).quarantine(tool, "--apply", "--branch", "b")
        == 0
    )
    assert out.read_text() == f"--apply --branch b {fork}"


def test_fork_repo_fork_notice_once_and_needs_readme(
    fork: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    for key in ("AUTHOR", "COMMITTER"):
        monkeypatch.setenv(f"GIT_{key}_NAME", "t")
        monkeypatch.setenv(f"GIT_{key}_EMAIL", "t@e")
    repo = ForkRepo(fork, AnsweringGh({}))
    assert repo.ensure_fork_notice().startswith("no README.md")
    (fork / "README.md").write_text("# Proj\n")
    subprocess.run(["git", "-C", str(fork), "add", "README.md"], check=True)
    subprocess.run(["git", "-C", str(fork), "commit", "-qm", "readme"], check=True)
    assert repo.ensure_fork_notice().startswith("added the fork notice")
    assert (fork / "README.md").read_text() == FORK_NOTICE + "# Proj\n"
    assert repo.ensure_fork_notice() == "fork notice already at the top of README.md"
    log = subprocess.run(
        ["git", "-C", str(fork), "log", "-1", "--format=%s%n%b"],
        capture_output=True,
        text=True,
        check=True,
    ).stdout
    assert log.startswith("README: fork notice at the top")
    assert "Assisted-by: Claude" in log
