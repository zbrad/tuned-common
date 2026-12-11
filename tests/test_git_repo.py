"""Unit tests for tuned_common.git_repo (GitRepo)."""

import subprocess
from pathlib import Path
from typing import Callable

from conftest import GitFixture
from tuned_common.commit_info import CommitInfo
from tuned_common.git_repo import GitRepo


def test_git_repo_output_none_on_failure(tmp_path: Path) -> None:
    assert GitRepo(tmp_path).output("rev-parse", "HEAD") is None


def test_git_repo_head_date_is_utc(git_commit_at: Callable[[str], Path]) -> None:
    # 20:30 on the 9th in UTC-8 is already the 10th in UTC.
    repo = git_commit_at("2026-12-09T20:30:00-08:00")
    assert GitRepo(repo).head_date() == "20261210"


def test_git_repo_tag_names_remote_and_local(
    tmp_path: Path, git_commit_at: Callable[[str], Path]
) -> None:
    repo = git_commit_at("2026-12-10T06:30:00-08:00")
    remote = GitFixture.init(tmp_path / "remote.git", bare=True)
    git = ["git", "-C", str(repo)]
    subprocess.run([*git, "remote", "add", "origin", str(remote)], check=True)
    subprocess.run(
        [*git, "tag", "-a", "-m", "r", "v1.0.0-20261210.0-gb10-cu134"], check=True
    )
    subprocess.run([*git, "push", "-q", "origin", "--tags"], check=True)
    subprocess.run([*git, "tag", "-d", "v1.0.0-20261210.0-gb10-cu134"], check=True)
    subprocess.run([*git, "tag", "local-only"], check=True)
    assert GitRepo(repo).tag_names() == {"v1.0.0-20261210.0-gb10-cu134", "local-only"}


def test_git_repo_tag_names_none_without_remote(
    git_commit_at: Callable[[str], Path],
) -> None:
    repo = git_commit_at("2026-12-10T06:30:00-08:00")
    assert GitRepo(repo).tag_names("origin") is None


def test_git_repo_output_puts_options_after_command(
    git_commit_at: Callable[[str], Path],
) -> None:
    repo = git_commit_at("2026-12-10T06:30:00-08:00")
    assert GitRepo(repo).output("log", "HEAD", max_count=1, format="%s") == "x"


def test_git_repo_log_record_reads_named_fields(
    git_commit_at: Callable[[str], Path],
) -> None:
    repo = git_commit_at("2026-12-10T06:30:00-08:00")
    commit = GitRepo(repo).log_record("HEAD", CommitInfo, date="short")
    assert commit is not None
    assert (len(commit.sha), commit.committer_date, commit.subject) == (
        40,
        "2026-12-10",
        "x",
    )


def test_git_repo_log_record_none_for_unknown_rev(
    git_commit_at: Callable[[str], Path],
) -> None:
    repo = git_commit_at("2026-12-10T06:30:00-08:00")
    assert GitRepo(repo).log_record("no-such-rev", CommitInfo) is None


def _git(repo: Path, *args: str) -> None:
    subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True)


def test_git_repo_is_fork_needs_upstream(
    tmp_path: Path, git_commit_at: Callable[[str], Path]
) -> None:
    repo = git_commit_at("2026-12-10T06:30:00-08:00")
    assert not GitRepo(repo).is_fork()
    _git(repo, "remote", "add", "upstream", str(tmp_path / "up.git"))
    assert GitRepo(repo).is_fork()
    assert GitRepo(repo).has_remote("upstream")
    assert not GitRepo(repo).has_remote("origin")


def test_git_repo_current_branch_none_when_detached(
    git_commit_at: Callable[[str], Path],
) -> None:
    repo = git_commit_at("2026-12-10T06:30:00-08:00")
    _git(repo, "checkout", "-q", "-b", "work")
    assert GitRepo(repo).current_branch() == "work"
    _git(repo, "checkout", "-q", "--detach")
    assert GitRepo(repo).current_branch() is None


def test_git_repo_remote_default_branch_local_ref_then_remote(
    tmp_path: Path, git_commit_at: Callable[[str], Path]
) -> None:
    seed = git_commit_at("2026-12-10T06:30:00-08:00")
    _git(seed, "branch", "-M", "trunk")
    up = tmp_path / "up.git"
    subprocess.run(["git", "clone", "-q", "--bare", str(seed), str(up)], check=True)
    # A clone records upstream/HEAD locally.
    cloned = tmp_path / "cloned"
    subprocess.run(["git", "clone", "-q", "-o", "upstream", str(up), str(cloned)])
    assert GitRepo(cloned).remote_default_branch("upstream") == "trunk"
    # `git remote add` does not; then the remote's own HEAD is read.
    added = GitFixture.init(tmp_path / "added")
    _git(added, "remote", "add", "upstream", str(up))
    _git(added, "fetch", "-q", "upstream")
    assert GitRepo(added).remote_default_branch("upstream") == "trunk"
    assert GitRepo(added).remote_default_branch("nope") is None
