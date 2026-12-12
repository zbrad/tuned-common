"""Tests for tools/migrate_fork_to_current.py on throwaway repos, with gh stubbed.

The same cases tests/test_migrate_fork.sh ran against the bash tool. The quarantine
step runs dotfiles' real quarantine_instructions.py, so these skip without the dotfiles
checkout ($DOTFILES_DIR, else ~/gh/dotfiles).
"""

import json
import os
import subprocess
import tempfile
from pathlib import Path
from subprocess import CompletedProcess
from typing import Callable, Optional

import pytest

from migrate_fork_to_current import MigrateForkToCurrent
from tuned_common.fork_repo import QUARANTINE_TOOL, ForkRepo
from tuned_common.gh_cli import GhCli
from tuned_common.github_remote import GitHubRemote

DOTFILES = Path(os.environ.get("DOTFILES_DIR") or Path.home() / "gh" / "dotfiles")
pytestmark = pytest.mark.skipif(
    not (DOTFILES / QUARANTINE_TOOL).is_file(),
    reason=f"needs the dotfiles checkout ({DOTFILES / QUARANTINE_TOOL})",
)


class StubGh(GhCli):
    """Answers what the tool asks of GitHub; a PATCH also moves origin's HEAD."""

    def __init__(self, origin: Path, open_prs: int = 0) -> None:
        self.origin = origin
        self.open_prs = open_prs
        self.default = "main"
        self.protection: dict[str, dict[str, object]] = {}
        self.fail = ""  # a call whose argv holds this string exits 1

    def _run(self, argv: list[str], stdin: Optional[str]) -> CompletedProcess[str]:
        if self.fail and self.fail in argv:
            return CompletedProcess(argv, 1, "", "HTTP 403")
        return CompletedProcess(argv, 0, self.answer(argv, stdin) + "\n", "")

    def answer(self, argv: list[str], stdin: Optional[str]) -> str:
        if argv[:2] == ["auth", "status"]:
            return ""
        if argv[:2] == ["pr", "list"]:
            return str(self.open_prs)
        path = argv[1]
        if "PATCH" in argv:
            self.default = json.loads(stdin or "{}")["default_branch"]
            subprocess.run(
                ["git", "--git-dir", str(self.origin), "symbolic-ref", "HEAD"]
                + [f"refs/heads/{self.default}"],
                check=True,
            )
            return self.default
        if "PUT" in argv:
            branch = path.split("/branches/")[1].removesuffix("/protection")
            self.protection[branch] = json.loads(stdin or "{}")
            return "https://api.github.com/protection"
        if path.endswith("/actions/permissions"):
            return "false"
        if "--jq=.default_branch" in argv:
            return self.default
        if "--jq=.visibility" in argv:
            return "public"
        return "4242"  # the parent's id and upstream's id (and name) agree


class Fork:
    """A throwaway fork: upstream (main, with a CLAUDE.md), its bare origin, a clone."""

    def __init__(
        self, root: Path, upstream: Path, name: str, open_prs: int = 0
    ) -> None:
        self.path = root / name
        self.origin = root / f"{name}-origin.git"
        self.git(
            "clone", "-q", "-o", "upstream", str(upstream), str(self.path), at=root
        )
        self.git("init", "-q", "--bare", str(self.origin), at=root)
        self.git("remote", "add", "origin", str(self.origin))
        self.git("push", "-q", "origin", "main")
        self.git("checkout", "-q", "-b", "work")
        self.gh = StubGh(self.origin, open_prs)

    def git(self, *args: str, at: Optional[Path] = None) -> str:
        """git in the clone (or <at>); its stdout."""
        return subprocess.run(
            ["git", "-C", str(at or self.path), *args],
            check=True,
            capture_output=True,
            text=True,
        ).stdout.strip()

    def origin_git(self, *args: str) -> CompletedProcess[str]:
        """git on the bare origin, not checked."""
        return subprocess.run(
            ["git", "--git-dir", str(self.origin), *args],
            capture_output=True,
            text=True,
        )

    def heads(self) -> list[str]:
        """origin's branch names."""
        listing = self.origin_git("for-each-ref", "--format=%(refname:short)")
        return sorted(listing.stdout.split())

    def migrate(self, *args: str) -> int:
        """The tool on this fork, upstream's default named (no ls-remote)."""
        argv = ["--repo", str(self.path), "--default-branch", "main", *args]
        return MigrateForkToCurrent.main(argv, self.gh)


@pytest.fixture
def make_fork(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Callable[..., Fork]:
    """Returns make(name, open_prs=0) -> Fork, all sharing one upstream."""
    monkeypatch.setenv("DOTFILES_DIR", str(DOTFILES))
    monkeypatch.setattr(tempfile, "tempdir", str(tmp_path))  # the scratch worktree
    # The remotes are local paths; GitHub names for them (test_fork_repo covers the
    # parsing and the parent check this feeds).
    owners = {"origin": "zbrad", "upstream": "rapidsai"}
    monkeypatch.setattr(
        ForkRepo,
        "remote",
        lambda self, name: (
            GitHubRemote(owners[name], self.git.path.name) if name in owners else None
        ),
    )
    for key in ("AUTHOR", "COMMITTER"):
        monkeypatch.setenv(f"GIT_{key}_NAME", "t")
        monkeypatch.setenv(f"GIT_{key}_EMAIL", "t@t")
    upstream = tmp_path / "up.git"
    seed = tmp_path / "seed"
    subprocess.run(
        ["git", "init", "-q", "--bare", "-b", "main", str(upstream)], check=True
    )
    subprocess.run(["git", "init", "-q", "-b", "main", str(seed)], check=True)
    (seed / "README.md").write_text("# Proj\nbody\n")
    (seed / "CLAUDE.md").write_text("upstream-rules\n")
    for args in (["add", "-A"], ["commit", "-qm", "c1"]):
        subprocess.run(["git", "-C", str(seed), *args], check=True)
    subprocess.run(
        ["git", "-C", str(seed), "push", "-q", str(upstream), "main"], check=True
    )

    def make(name: str, open_prs: int = 0) -> Fork:
        return Fork(tmp_path, upstream, name, open_prs)

    return make


def test_migrate_dry_run_changes_nothing(
    make_fork: Callable[..., Fork], capsys: pytest.CaptureFixture[str]
) -> None:
    fork = make_fork("a")
    assert fork.migrate() == 0
    assert "dry run" in capsys.readouterr().out
    assert fork.gh.default == "main" and fork.heads() == ["main"]
    assert fork.origin_git("rev-parse", "-q", "--verify", "current").returncode != 0


def test_migrate_apply_builds_pushes_and_protects(
    make_fork: Callable[..., Fork], capsys: pytest.CaptureFixture[str]
) -> None:
    fork = make_fork("a")
    assert fork.migrate("--apply") == 0
    assert "default branch -> current" in capsys.readouterr().out
    assert fork.gh.default == "current"
    assert fork.heads() == ["current", "main", "upstream_mirror"]
    reviews = fork.gh.protection["current"]["required_pull_request_reviews"]
    assert reviews == {"required_approving_review_count": 0}
    mirror = fork.gh.protection["upstream_mirror"]
    assert mirror["required_pull_request_reviews"] is None
    assert mirror["allow_deletions"] is False
    assert "tuned-builds" not in fork.gh.protection


def test_migrate_apply_current_quarantined_with_notice_on_mirror(
    make_fork: Callable[..., Fork],
) -> None:
    fork = make_fork("a")
    assert fork.migrate("--apply") == 0
    show = fork.origin_git("show", "current:rules_advisory/upstream_guidance.md")
    assert show.returncode == 0 and show.stdout == "upstream-rules\n"
    assert fork.origin_git("cat-file", "-e", "current:CLAUDE.md").returncode != 0
    readme = fork.origin_git("show", "current:README.md").stdout
    assert readme.splitlines()[0] == "<!-- fork-notice -->"
    assert readme.endswith("# Proj\nbody\n")
    ancestor = fork.origin_git(
        "merge-base", "--is-ancestor", "upstream_mirror", "current"
    )
    assert ancestor.returncode == 0
    mirror = fork.origin_git("rev-parse", "upstream_mirror").stdout.strip()
    assert mirror == fork.git("rev-parse", "upstream/main")
    assert fork.git("symbolic-ref", "--short", "refs/remotes/origin/HEAD") == (
        "origin/current"
    )


def test_migrate_apply_again_is_harmless(
    make_fork: Callable[..., Fork], capsys: pytest.CaptureFixture[str]
) -> None:
    fork = make_fork("a")
    assert fork.migrate("--apply") == 0
    first = fork.origin_git("rev-parse", "current").stdout
    assert fork.migrate("--apply") == 0
    assert "origin already has current" in capsys.readouterr().out
    assert fork.origin_git("rev-parse", "current").stdout == first


def test_migrate_retire_old_deletes_main_on_origin_and_locally(
    make_fork: Callable[..., Fork],
) -> None:
    fork = make_fork("a")
    assert fork.migrate("--apply", "--retire-old") == 0
    assert fork.heads() == ["current", "upstream_mirror"]
    local = subprocess.run(
        ["git", "-C", str(fork.path), "rev-parse", "-q", "--verify", "refs/heads/main"],
        capture_output=True,
    )
    assert local.returncode != 0


def test_migrate_retire_old_refused_while_pr_open(
    make_fork: Callable[..., Fork], capsys: pytest.CaptureFixture[str]
) -> None:
    fork = make_fork("b", open_prs=2)
    assert fork.migrate("--apply", "--retire-old") == 2
    assert "refusing: 2 open PR" in capsys.readouterr().err
    assert "main" in fork.heads()


def test_migrate_retire_old_refused_when_old_branch_ahead(
    make_fork: Callable[..., Fork], capsys: pytest.CaptureFixture[str]
) -> None:
    fork = make_fork("c")
    fork.git("checkout", "-q", "main")
    (fork.path / "extra.txt").write_text("extra\n")
    fork.git("add", "extra.txt")
    fork.git("commit", "-qm", "extra")
    fork.git("push", "-q", "origin", "main")
    fork.git("checkout", "-q", "work")
    assert fork.migrate("--apply", "--retire-old") == 2
    assert "refusing: origin/main has commits" in capsys.readouterr().err


def test_migrate_refused_without_dotfiles_before_any_change(
    make_fork: Callable[..., Fork],
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    fork = make_fork("d")
    monkeypatch.delenv("DOTFILES_DIR")
    assert fork.migrate("--apply") == 2
    assert "DOTFILES_DIR" in capsys.readouterr().err
    assert fork.heads() == ["main"]


def test_migrate_dirty_tree_untouched(make_fork: Callable[..., Fork]) -> None:
    fork = make_fork("e")
    (fork.path / "dirty.txt").write_text("x\n")
    assert fork.migrate("--apply") == 0
    assert (fork.path / "dirty.txt").is_file()
    assert fork.git("symbolic-ref", "--short", "HEAD") == "work"


def test_migrate_unknown_option_is_usage_error(
    capsys: pytest.CaptureFixture[str],
) -> None:
    assert MigrateForkToCurrent.main(["--bogus"]) == 1
    assert "unknown option '--bogus'" in capsys.readouterr().err


@pytest.mark.parametrize("failing", ["PATCH", "PUT"])
def test_migrate_apply_refused_when_github_write_fails(
    make_fork: Callable[..., Fork], failing: str, capsys: pytest.CaptureFixture[str]
) -> None:
    fork = make_fork("f")
    fork.gh.fail = failing
    assert fork.migrate("--apply") == 2
    out, err = capsys.readouterr()
    assert f"gh api {failing} " in err and "== done" not in out


def test_migrate_refused_when_github_unreadable(
    make_fork: Callable[..., Fork], capsys: pytest.CaptureFixture[str]
) -> None:
    fork = make_fork("g")
    fork.gh.fail = "--jq=.default_branch"
    assert fork.migrate("--apply") == 2
    assert "cannot read zbrad/g from GitHub" in capsys.readouterr().err
    assert fork.heads() == ["main"]


def test_migrate_retire_old_refused_when_fetch_fails(
    make_fork: Callable[..., Fork], capsys: pytest.CaptureFixture[str]
) -> None:
    fork = make_fork("h")
    assert fork.migrate("--apply") == 0
    # origin now answers ls-remote from a stale list but cannot be fetched from
    fork.git("remote", "set-url", "origin", str(fork.path.parent / "gone.git"))
    tool = MigrateForkToCurrent(fork.path, "main", True, fork.gh)
    tool.slug = "zbrad/h"
    tool.remote_heads = {"main", "current", "upstream_mirror"}
    with pytest.raises(Exception, match="cannot fetch origin/main"):
        tool.retire_old()
    assert "main" in fork.heads()


def test_migrate_apply_protects_working_branches_not_old_default(
    make_fork: Callable[..., Fork],
) -> None:
    fork = make_fork("w")
    fork.git("branch", "tuned-builds-cu133")
    fork.git("push", "-q", "origin", "tuned-builds-cu133", "work")
    assert fork.migrate("--apply") == 0
    assert sorted(fork.gh.protection) == [
        "current",
        "tuned-builds-cu133",
        "upstream_mirror",
        "work",
    ]
    assert fork.gh.protection["work"]["required_pull_request_reviews"] is None
