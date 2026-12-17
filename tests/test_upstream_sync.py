"""Tests for tools/upstream_sync.py on throwaway repos (no network, no bash).

The cases tests/test_upstream_sync.sh ran against upstream-sync.sh. Upstream history:
  main:    M1 - M2[v1.0.0] - M3 - M4(fix X) - M5
  rel-1.1: cut at M3, R0 metadata, R1 = cherry-pick of M4 (same patch)  [v1.1.0]
  rel-1.2: cut at M5, R2 = version bump (holds the ORIGINAL M4)         [v1.2.0]
  rel-9:   M5 + drops the fork's marker line (clean merge, silent loss) [v9.0.0]
  rel-8:   M5 + edits the line the fork edits (a conflict)              [v8.0.0]
  rel-7:   M5 + CLAUDE.md and .claude/skills/s/SKILL.md                 [v7.0.0]
  rel-6:   M5 + .gitignore *.log + tracked bench/a.log                  [v6.0.0]
           then a.log edited + new bench/b.log                          [v6.1.0]
  rel-6d:  v6.0.0 + bench/a.log deleted                                 [v6.2.0]
so the v1.1.0+ tags are on release branches, not ancestors of main. Merges run dotfiles'
real quarantine_instructions.py; those tests skip without the dotfiles checkout.
"""

import os
import subprocess
from dataclasses import dataclass, field
from pathlib import Path
from subprocess import CompletedProcess
from typing import Callable, Iterator, Optional

import pytest

from tuned_common.fork_repo import QUARANTINE_TOOL, ForkRepo
from tuned_common.gh_cli import GhCli
from tuned_common.github_remote import GitHubRemote
from ignored_tracked import _Refused as IgnoredTrackedRefused
from ignored_tracked import ignored_tracked
from upstream_sync import UpstreamSync

TOOL = Path(__file__).resolve().parent.parent / "tools" / "upstream_sync.py"
DOTFILES = Path(os.environ.get("DOTFILES_DIR") or Path.home() / "gh" / "dotfiles")
needs_dotfiles = pytest.mark.skipif(
    not (DOTFILES / QUARANTINE_TOOL).is_file(),
    reason=f"needs the dotfiles checkout ({DOTFILES / QUARANTINE_TOOL})",
)


class Git:
    """git helpers for the fixtures."""

    @staticmethod
    def run(where: Path, *args: str, check: bool = True) -> str:
        """git -C <where> <args>; stdout stripped."""
        return subprocess.run(
            ["git", "-C", str(where), *args],
            check=check,
            capture_output=True,
            text=True,
        ).stdout.strip()

    @staticmethod
    def bare(where: Path, *args: str) -> str:
        """git --git-dir <where> <args>; stdout stripped."""
        return subprocess.run(
            ["git", "--git-dir", str(where), *args],
            check=True,
            capture_output=True,
            text=True,
        ).stdout.strip()

    @staticmethod
    def commit_file(where: Path, name: str, text: str, message: str) -> None:
        """Write <name>, add it, commit."""
        path = where / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
        Git.run(where, "add", "-f", name)
        Git.run(where, "commit", "-qm", message)


@dataclass
class Upstream:
    """The bare upstream and its main-line shas."""

    path: Path
    m3: str
    m4: str
    m5: str


@pytest.fixture(scope="module")
def upstream(tmp_path_factory: pytest.TempPathFactory) -> Upstream:
    """Build the upstream history in the module docstring once."""
    root = tmp_path_factory.mktemp("upstream")
    env = {"GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@t"}
    env |= {"GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@t"}
    saved = {k: os.environ.get(k) for k in env}
    os.environ.update(env)
    try:
        up, seed = root / "up.git", root / "seed"
        subprocess.run(
            ["git", "init", "-q", "--bare", "-b", "main", str(up)], check=True
        )
        subprocess.run(["git", "init", "-q", "-b", "main", str(seed)], check=True)
        (seed / "f").write_text("a\nb\nc\n")
        (seed / "notes.txt").write_text("keep\ngpu_tuned_legacy marker line\nend\n")
        Git.run(seed, "add", ".")
        Git.run(seed, "commit", "-qm", "M1")
        (seed / "f").write_text("a\nb\nc\nfeature-a\n")
        Git.run(seed, "commit", "-qam", "M2")
        Git.run(seed, "tag", "v1.0.0")
        Git.commit_file(seed, "b.txt", "feature-b\n", "M3")
        m3 = Git.run(seed, "rev-parse", "HEAD")
        Git.commit_file(seed, "x.txt", "fix-x\n", "M4 fix X")
        m4 = Git.run(seed, "rev-parse", "HEAD")
        Git.commit_file(seed, "c.txt", "feature-c\n", "M5")
        m5 = Git.run(seed, "rev-parse", "HEAD")
        # a release-only commit first: cherry-picking M4 onto its own parent would
        # reproduce M4's sha and put v1.1.0 on main
        Git.run(seed, "checkout", "-q", "-b", "rel-1.1", m3)
        Git.commit_file(seed, "VERSION", "1.1\n", "R0 release metadata")
        Git.run(seed, "cherry-pick", m4)
        Git.run(seed, "tag", "v1.1.0")
        Git.run(seed, "checkout", "-q", "-b", "rel-1.2", m5)
        Git.commit_file(seed, "VERSION", "1.2\n", "R2 bump")
        Git.run(seed, "tag", "v1.2.0")
        Git.run(seed, "checkout", "-q", "-b", "rel-9", m5)
        Git.commit_file(seed, "notes.txt", "keep\nend\n", "R9 drop line")
        Git.run(seed, "tag", "v9.0.0")
        Git.run(seed, "checkout", "-q", "-b", "rel-8", m5)
        Git.commit_file(seed, "f", "a\nUPSTREAM\nc\nfeature-a\n", "R8 edit b")
        Git.run(seed, "tag", "v8.0.0")
        Git.run(seed, "checkout", "-q", "-b", "rel-7", m5)
        (seed / "CLAUDE.md").write_text("up\n")
        Git.run(seed, "add", "-f", "CLAUDE.md")
        Git.commit_file(seed, ".claude/skills/s/SKILL.md", "up\n", "R7 agent files")
        Git.run(seed, "tag", "v7.0.0")
        Git.run(seed, "checkout", "-q", "-b", "rel-6", m5)
        Git.commit_file(seed, ".gitignore", "*.log\n", "R6 ignore logs")
        Git.commit_file(seed, "bench/a.log", "a1\na2\na3\na4\na5\n", "R6 a.log")
        Git.run(seed, "tag", "v6.0.0")
        Git.run(seed, "checkout", "-q", "-b", "rel-6d")
        Git.run(seed, "rm", "-q", "bench/a.log")
        Git.run(seed, "commit", "-qm", "R6d drop a.log")
        Git.run(seed, "tag", "v6.2.0")
        Git.run(seed, "checkout", "-q", "rel-6")
        Git.commit_file(seed, "bench/a.log", "a1\na2\na3\na4\na5\na6\n", "R6.1")
        Git.commit_file(seed, "bench/b.log", "b\n", "R6.1 b.log")
        Git.run(seed, "tag", "v6.1.0")
        Git.run(seed, "push", "-q", str(up), "--all")
        Git.run(seed, "push", "-q", str(up), "--tags")
    finally:
        for key, value in saved.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value
    return Upstream(up, m3, m4, m5)


@dataclass
class SyncGh(GhCli):
    """GitHub for sync-default: repo sync fast-forwards origin's main from upstream."""

    origin: Path
    upstream: Path
    local: Path
    parent_id: str = "721217347"
    parent_name: str = "NVIDIA/thing"
    up_id: str = "721217347"
    auth: bool = True
    sync_ref: str = "main"
    log: list[str] = field(default_factory=list)

    def _run(self, argv: list[str], stdin: Optional[str]) -> CompletedProcess[str]:
        self.log.append(" ".join(argv))
        if argv[:2] == ["auth", "status"]:
            return CompletedProcess(argv, 0 if self.auth else 1, "", "")
        if argv[0] == "api":
            if argv[1] == f"repos/zbrad/{self.local.name}":
                reply = f"{self.parent_id} {self.parent_name}"
            else:
                reply = self.up_id
            return CompletedProcess(argv, 0, reply + "\n", "")
        if argv[:2] == ["repo", "sync"]:
            if "--force" in argv:
                return CompletedProcess(argv, 99, "", "FORCE USED")
            at = Git.run(self.local, "rev-parse", "--short=10", "refs/heads/main")
            self.log.append(f"local-at-sync {at}")
            Git.bare(
                self.origin, "fetch", "-q", str(self.upstream), f"{self.sync_ref}:main"
            )
            return CompletedProcess(argv, 0, "Synced\n", "")
        return CompletedProcess(argv, 0, "", "")

    def syncs(self) -> list[str]:
        """The gh repo sync calls made."""
        return [line for line in self.log if line.startswith("repo sync")]


@dataclass
class Fork:
    """A fork clone: upstream = the fixture, origin = its own bare repo."""

    path: Path
    origin: Path
    gh: SyncGh

    def git(self, *args: str) -> str:
        """git in the clone."""
        return Git.run(self.path, *args)

    def backups(self) -> str:
        """The tuned-builds-backup-* branch names."""
        return self.git("branch", "--list", "tuned-builds-backup-*")

    def merging(self) -> bool:
        """Whether a merge is in progress."""
        return (self.path / ".git" / "MERGE_HEAD").is_file()


@pytest.fixture
def env(monkeypatch: pytest.MonkeyPatch) -> None:
    """The fixtures predate upstream_mirror; dotfiles found; a fixed git identity."""
    for key in [k for k in os.environ if k.startswith("GPU_TUNED_")]:
        monkeypatch.delenv(key)
    monkeypatch.setenv("GPU_TUNED_MIRROR_BRANCH", "main")
    monkeypatch.setenv("DOTFILES_DIR", str(DOTFILES))
    for key in ("AUTHOR", "COMMITTER"):
        monkeypatch.setenv(f"GIT_{key}_NAME", "t")
        monkeypatch.setenv(f"GIT_{key}_EMAIL", "t@t")
    owners = {"origin": ("zbrad", None), "upstream": ("NVIDIA", "thing")}
    monkeypatch.setattr(
        ForkRepo,
        "remote",
        lambda self, name: (
            GitHubRemote(owners[name][0], owners[name][1] or self.git.path.name)
            if name in owners
            else None
        ),
    )


@pytest.fixture
def new_fork(tmp_path: Path, upstream: Upstream, env: None) -> Callable[..., Fork]:
    """make(name, base) -> Fork: main mirrors upstream, tuned-builds = base + T1."""

    def make(name: str, base: str = "v1.0.0") -> Fork:
        path, origin = tmp_path / name, tmp_path / f"{name}-origin.git"
        subprocess.run(
            ["git", "clone", "-q", "-o", "upstream", str(upstream.path), str(path)],
            check=True,
            capture_output=True,
        )
        subprocess.run(["git", "init", "-q", "--bare", str(origin)], check=True)
        Git.run(path, "remote", "add", "origin", str(origin))
        Git.run(path, "push", "-q", "origin", "main")
        Git.run(path, "checkout", "-q", "-b", "tuned-builds", base)
        Git.commit_file(path, "tuned.sh", "gpu_tuned_embed marker\n", "T1 tuned")
        return Fork(path, origin, SyncGh(origin, upstream.path, path))

    return make


Result = tuple[int, str, str]


@pytest.fixture
def sync(
    capfd: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> Callable[..., Result]:
    """run(fork_or_dir, *argv, gh=None) -> (rc, stdout, stderr), run from that dir."""

    def run(where: "Fork | Path", *argv: str, gh: Optional[GhCli] = None) -> Result:
        path = where.path if isinstance(where, Fork) else where
        if gh is None and isinstance(where, Fork):
            gh = where.gh
        monkeypatch.chdir(path)
        capfd.readouterr()
        rc = UpstreamSync.main(list(argv), gh)
        out, err = capfd.readouterr()
        return rc, out, err

    return run


def quiet(err: str) -> bool:
    """stderr holds nothing but the hook dispatcher's notices."""
    return all(line.startswith("dispatch: ") for line in err.splitlines() if line)


DB = ("--default-branch", "main")

# ---- plan: read-only -------------------------------------------------------------


def test_plan_reports_newest_tag_and_what_it_would_do(
    new_fork: Callable[..., Fork], sync: Callable[..., Result]
) -> None:
    fork = new_fork("p1")
    before = fork.git("for-each-ref", "--format=%(refname) %(objectname)")
    rc, out, err = sync(fork, "plan", *DB, "--upstream-ref", "upstream/main")
    assert rc == 0 and quiet(err)
    assert "would: back up tuned-builds as tuned-builds-backup-" in out
    rc, out, err = sync(fork, "plan", *DB)
    assert rc == 0 and quiet(err) and "tag v9.0.0 ->" in out
    assert fork.git("for-each-ref", "--format=%(refname) %(objectname)") == before
    assert not fork.merging()
    assert fork.git("symbolic-ref", "--short", "HEAD") == "tuned-builds"


# ---- preflight -----------------------------------------------------------------


def test_preflight_dirty_tracked_tree_refused(
    new_fork: Callable[..., Fork], sync: Callable[..., Result]
) -> None:
    fork = new_fork("p2")
    with open(fork.path / "f", "a") as f:
        f.write("x\n")
    rc, _, err = sync(fork, "plan", *DB)
    assert rc == 2 and "tracked changes" in err


def test_preflight_not_on_tuned_branch_refused(
    new_fork: Callable[..., Fork], sync: Callable[..., Result]
) -> None:
    fork = new_fork("p3")
    fork.git("checkout", "-q", "main")
    rc, _, err = sync(fork, "plan", *DB)
    assert rc == 2 and "not 'tuned-builds'" in err


def test_preflight_non_fork_refused(
    tmp_path: Path, env: None, sync: Callable[..., Result]
) -> None:
    subprocess.run(["git", "init", "-q", str(tmp_path / "nf")], check=True)
    rc, _, err = sync(tmp_path, "plan", "--repo", str(tmp_path / "nf"))
    assert rc == 1 and "no 'upstream' remote" in err


def test_usage_errors_exit_1(
    env: None, sync: Callable[..., Result], tmp_path: Path
) -> None:
    assert sync(tmp_path, "plan", "--bogus")[0] == 1
    rc, _, err = sync(tmp_path, "merge", "--tag", "v1", "--pin", "abc")
    assert rc == 1 and "exclusive" in err


# ---- merge gates -----------------------------------------------------------------


def test_merge_dry_run_and_contained_tag(
    new_fork: Callable[..., Fork], sync: Callable[..., Result]
) -> None:
    fork = new_fork("g1")
    rc, out, _ = sync(fork, "merge", "--tag", "v1.1.0", *DB)
    assert rc == 0 and "dry run: pass --apply" in out
    assert not fork.merging() and not fork.backups()
    rc, out, _ = sync(fork, "merge", "--tag", "v1.0.0", *DB, "--apply")
    assert rc == 0 and "already contained" in out


def test_gate_target_lacking_carried_commits_refused(
    new_fork: Callable[..., Fork], sync: Callable[..., Result], upstream: Upstream
) -> None:
    fork = new_fork("g2", upstream.m5)
    rc, _, err = sync(fork, "merge", "--tag", "v1.1.0", *DB, "--apply")
    assert rc == 4 and "lacks 1 upstream commit" in err
    assert not fork.backups() and not fork.merging()
    rc, out, _ = sync(fork, "merge", "--tag", "v1.0.0", *DB, "--apply")
    assert rc == 0 and "already contained" in out


def test_gate_pins_and_unstable_tags(
    new_fork: Callable[..., Fork], sync: Callable[..., Result], upstream: Upstream
) -> None:
    fork = new_fork("g3")
    rc, out, _ = sync(fork, "merge", "--pin", upstream.m4, *DB)
    assert rc == 0 and f"pin {upstream.m4} -> " in out
    rc, _, err = sync(fork, "merge", "--pin", fork.git("rev-parse", "HEAD"), *DB)
    assert rc == 4 and "not an ancestor of" in err
    fork.git("tag", "v1.1.0-rc1", "v1.1.0")
    rc, _, err = sync(fork, "merge", "--tag", "v1.1.0-rc1", *DB)
    assert rc == 4 and "does not match the stable-tag pattern" in err


# ---- apply ---------------------------------------------------------------------


@needs_dotfiles
def test_apply_merges_backs_up_and_reports_stamp(
    new_fork: Callable[..., Fork], sync: Callable[..., Result]
) -> None:
    fork = new_fork("a1")
    rc, out, _ = sync(fork, "merge", "--tag", "v1.1.0", *DB, "--apply")
    assert rc == 0
    assert "merged tag v1.1.0 as " in out and "Not pushed." in out
    assert "stamp base would read: upstream " in out and "nearest v1.1.0+0" in out
    assert len(fork.git("rev-list", "--parents", "-1", "HEAD").split()) == 3
    assert fork.git("rev-parse", "HEAD^2") == fork.git("rev-parse", "v1.1.0^{commit}")
    backup = fork.backups().strip(" *")
    assert fork.git("rev-parse", backup) == fork.git("rev-parse", "HEAD^1")
    assert Git.bare(fork.origin, "for-each-ref", "--format=%(refname)") == (
        "refs/heads/main"
    )
    assert "gpu_tuned_embed" in (fork.path / "tuned.sh").read_text()
    # R1 (v1.1.0) and M4 (v1.2.0) are the same patch
    rc, out, _ = sync(fork, "merge", "--tag", "v1.2.0", *DB)
    assert rc == 0 and "carry check ok" in out


def test_gate_cherry_pick_equivalence(
    new_fork: Callable[..., Fork], sync: Callable[..., Result], upstream: Upstream
) -> None:
    fork = new_fork("e1", upstream.m4)
    rc, out, _ = sync(fork, "merge", "--tag", "v1.1.0", *DB)
    assert rc == 0 and "carry check ok" in out
    fork.git("merge", "-q", "--no-edit", upstream.m5)
    rc, _, err = sync(fork, "merge", "--tag", "v1.1.0", *DB)
    assert rc == 4 and "lacks 1 upstream commit" in err


# ---- stale local tags ----------------------------------------------------------


def test_stale_tags_warned_refused_and_fetched(
    new_fork: Callable[..., Fork], sync: Callable[..., Result], upstream: Upstream
) -> None:
    fork = new_fork("t1")
    Git.bare(upstream.path, "tag", "v9.9.0", upstream.m5)
    try:
        rc, _, err = sync(fork, "plan", *DB)
        assert rc == 0
        assert (
            "upstream's newest stable tag is v9.9.0 but the newest one fetched here "
            "is v9.0.0"
        ) in err
        rc, _, err = sync(fork, "merge", *DB, "--apply")
        assert rc == 4 and "stale local tag" in err and not fork.backups()
        rc, out, _ = sync(fork, "plan", *DB, "--fetch")
        assert rc == 0 and "tag v9.9.0 ->" in out
    finally:
        Git.bare(upstream.path, "tag", "-d", "v9.9.0")


# ---- conflict, refusal and marker loss --------------------------------------------


@needs_dotfiles
def test_conflict_left_in_progress_exit_3(
    new_fork: Callable[..., Fork], sync: Callable[..., Result]
) -> None:
    fork = new_fork("x1")
    (fork.path / "f").write_text("a\nTUNED\nc\nfeature-a\n")
    fork.git("commit", "-qam", "tuned edits b")
    rc, _, err = sync(fork, "merge", "--tag", "v8.0.0", *DB, "--apply")
    assert rc == 3 and "MERGE CONFLICT" in err and "git merge --abort" in err
    assert fork.merging() and fork.backups()
    assert fork.git("log", "-1", "--format=%s") == "tuned edits b"


@needs_dotfiles
def test_merge_not_started_removes_backup(
    new_fork: Callable[..., Fork], sync: Callable[..., Result]
) -> None:
    fork = new_fork("x2")
    (fork.path / "b.txt").write_text("local-only\n")
    rc, _, err = sync(fork, "merge", "--tag", "v1.2.0", *DB, "--apply")
    assert rc == 2 and "MERGE NOT STARTED" in err
    assert "would be overwritten by merge" in err and "    \tb.txt" in err
    assert not fork.merging() and not fork.backups()
    assert fork.git("log", "-1", "--format=%s") == "T1 tuned"
    assert (fork.path / "b.txt").read_text() == "local-only\n"


@needs_dotfiles
def test_marker_lost_staged_not_committed_exit_5(
    new_fork: Callable[..., Fork], sync: Callable[..., Result]
) -> None:
    fork = new_fork("m1")
    rc, out, err = sync(fork, "merge", "--tag", "v9.0.0", *DB, "--apply")
    assert rc == 5 and "FORK MARKER LOST: gpu_tuned_" in err
    assert "marker 'gpu_tuned_': 2 -> 1 line(s)" in out
    assert fork.merging() and fork.git("log", "-1", "--format=%s") == "T1 tuned"


@needs_dotfiles
def test_markers_kept_or_absent_do_not_abort(
    new_fork: Callable[..., Fork], sync: Callable[..., Result]
) -> None:
    fork = new_fork("m2")
    argv = ("merge", "--tag", "v9.0.0", *DB, "--apply")
    rc, out, _ = sync(fork, *argv, "--markers", "gpu_tuned_embed")
    assert rc == 0 and "merged tag v9.0.0" in out
    fork = new_fork("m3")
    rc, out, _ = sync(fork, *argv, "--markers", "no_such_marker_zz")
    assert rc == 0 and "marker 'no_such_marker_zz': 0 -> 0" in out


@needs_dotfiles
def test_merge_apply_in_linked_worktree(
    new_fork: Callable[..., Fork], sync: Callable[..., Result], tmp_path: Path
) -> None:
    fork = new_fork("m4")
    worktree = tmp_path / "m4-wt"
    fork.git("worktree", "add", "-q", "-b", "wt-branch", str(worktree), "tuned-builds")
    argv = ("merge", "--tag", "v9.0.0", *DB, "--branch", "wt-branch")
    rc, out, _ = sync(worktree, *argv, "--markers", "no_such_marker_zz", "--apply")
    assert rc == 0 and "merged tag v9.0.0" in out


# ---- sync-default ----------------------------------------------------------------


def test_sync_default_fork_first_then_local(
    new_fork: Callable[..., Fork], sync: Callable[..., Result], upstream: Upstream
) -> None:
    fork = new_fork("s1")
    fork.git("update-ref", "refs/heads/main", upstream.m3)
    Git.bare(fork.origin, "update-ref", "refs/heads/main", upstream.m3)
    short5 = fork.git("rev-parse", "--short=10", upstream.m5)
    rc, out, err = sync(fork, "sync-default", *DB)
    assert rc == 0 and quiet(err)
    assert f"origin/main {short5}   local main {short5}" in out
    short3 = fork.git("rev-parse", "--short=10", upstream.m3)
    assert f"local-at-sync {short3}" in fork.gh.log  # the remote hop came first
    assert Git.bare(fork.origin, "rev-parse", "main") == upstream.m5
    assert fork.git("rev-parse", "main") == upstream.m5
    assert fork.gh.syncs() == ["repo sync zbrad/s1 --branch=main"]
    rc, out, _ = sync(fork, "sync-default", *DB)
    assert rc == 0 and "upstream/main" in out and "local main" in out


def test_static_never_git_push_or_forced_sync() -> None:
    code = TOOL.read_text()
    assert '"push"' not in code and "'push'" not in code
    assert '"--force"' not in code and "force=True" not in code


def test_sync_default_diverged_local_refused_before_remote(
    new_fork: Callable[..., Fork], sync: Callable[..., Result]
) -> None:
    fork = new_fork("s2")
    fork.git("checkout", "-q", "main")
    Git.commit_file(fork.path, "mine", "local-only\n", "local commit on main")
    fork.git("checkout", "-q", "tuned-builds")
    head = fork.git("rev-parse", "main")
    rc, _, err = sync(fork, "sync-default", *DB)
    assert rc == 4 and "not a fast-forward" in err
    assert fork.git("rev-parse", "main") == head and not fork.gh.log


def test_sync_default_checked_out_refused(
    new_fork: Callable[..., Fork], sync: Callable[..., Result], upstream: Upstream
) -> None:
    fork = new_fork("s3")
    fork.git("checkout", "-q", "main")
    fork.git("update-ref", "refs/heads/main", upstream.m3)
    rc, _, err = sync(fork, "sync-default", *DB)
    assert rc == 2 and "checked out here" in err and not fork.gh.log


def test_sync_default_impure_fork_mirror_refused(
    new_fork: Callable[..., Fork], sync: Callable[..., Result], tmp_path: Path
) -> None:
    fork = new_fork("s5")
    clone = tmp_path / "s5-clone"
    subprocess.run(["git", "clone", "-q", str(fork.origin), str(clone)], check=True)
    Git.commit_file(clone, "fx", "fork-only\n", "fork-only commit on origin main")
    Git.run(clone, "push", "-q", "origin", "main")
    before = Git.bare(fork.origin, "rev-parse", "main")
    rc, _, err = sync(fork, "sync-default", *DB)
    assert rc == 4 and "mirror is not pure" in err
    assert Git.bare(fork.origin, "rev-parse", "main") == before and not fork.gh.syncs()


def test_sync_default_other_parent_refused(
    new_fork: Callable[..., Fork], sync: Callable[..., Result]
) -> None:
    fork = new_fork("s6")
    fork.gh.parent_id, fork.gh.parent_name = "999", "someone/else"
    rc, _, err = sync(fork, "sync-default", *DB)
    assert rc == 4 and "'someone/else' (id 999)" in err and not fork.gh.syncs()


def test_sync_default_gh_not_authenticated_refused(
    new_fork: Callable[..., Fork], sync: Callable[..., Result], upstream: Upstream
) -> None:
    fork = new_fork("s7")
    fork.git("update-ref", "refs/heads/main", upstream.m3)
    fork.gh.auth = False
    rc, _, err = sync(fork, "sync-default", *DB)
    assert rc == 2 and "gh is missing or not authenticated" in err
    assert fork.git("rev-parse", "main") == upstream.m3


def test_sync_default_no_remote_follows_upstream(
    new_fork: Callable[..., Fork], sync: Callable[..., Result], upstream: Upstream
) -> None:
    fork = new_fork("s8")
    fork.git("update-ref", "refs/heads/main", upstream.m3)
    origin_main = Git.bare(fork.origin, "rev-parse", "main")
    rc, out, _ = sync(fork, "sync-default", *DB, "--no-remote")
    assert rc == 0 and "skipping the GitHub hop" in out and not fork.gh.log
    assert fork.git("rev-parse", "main") == upstream.m5
    assert Git.bare(fork.origin, "rev-parse", "main") == origin_main


def test_sync_default_local_follows_fork_mirror_not_upstream(
    new_fork: Callable[..., Fork], sync: Callable[..., Result], upstream: Upstream
) -> None:
    fork = new_fork("s9")
    Git.bare(upstream.path, "branch", "m4pin", upstream.m4)
    try:
        fork.git("update-ref", "refs/heads/main", upstream.m3)
        Git.bare(fork.origin, "update-ref", "refs/heads/main", upstream.m3)
        fork.gh.sync_ref = "m4pin"
        rc, out, _ = sync(fork, "sync-default", *DB)
        assert rc == 0 and "NOTE: upstream/main moved" in out
        assert fork.git("rev-parse", "main") == upstream.m4
        assert fork.git("rev-parse", "upstream/main") == upstream.m5
    finally:
        Git.bare(upstream.path, "branch", "-D", "m4pin")


def test_sync_default_renamed_upstream_same_id_accepted(
    new_fork: Callable[..., Fork], sync: Callable[..., Result], upstream: Upstream
) -> None:
    fork = new_fork("s10")
    fork.git("update-ref", "refs/heads/main", upstream.m3)
    Git.bare(fork.origin, "update-ref", "refs/heads/main", upstream.m3)
    fork.gh.parent_name = "NewOrg/renamed-thing"
    rc, out, _ = sync(fork, "sync-default", *DB)
    assert rc == 0 and "gh: Synced" in out


def test_default_branch_read_from_upstream_head(
    new_fork: Callable[..., Fork], sync: Callable[..., Result]
) -> None:
    fork = new_fork("s4")
    fork.git("branch", "-q", "trunkish", "main")
    fork.git("push", "-q", "upstream", "trunkish")
    try:
        fork.git("fetch", "-q", "upstream")
        fork.git("remote", "set-head", "upstream", "trunkish")
        _, out, _ = sync(fork, "plan")
        assert "upstream ref: upstream/trunkish" in out
    finally:
        fork.git("push", "-q", "upstream", "--delete", "trunkish")


# ---- agent rule files (J5) and the fork notice --------------------------------


@needs_dotfiles
def test_j5_merge_moves_rule_files_in_own_commit(
    new_fork: Callable[..., Fork], sync: Callable[..., Result]
) -> None:
    fork = new_fork("j1", "v1.2.0")
    rc, out, _ = sync(fork, "merge", "--tag", "v7.0.0", *DB, "--apply")
    assert rc == 0 and "moved 2 file(s) in one commit" in out
    assert not (fork.path / "CLAUDE.md").exists()
    assert not (fork.path / ".claude").exists()
    assert (fork.path / "rules_advisory" / "upstream_guidance.md").is_file()
    skill = (
        fork.path / "rules_advisory" / "guidance_tools" / "skills" / "s" / "SKILL.md"
    )
    assert skill.is_file()
    assert fork.git("status", "--porcelain") == ""
    assert len(fork.git("rev-list", "--parents", "-n1", "HEAD").split()) == 2


@needs_dotfiles
def test_j5_merge_bringing_none_adds_no_commit(
    new_fork: Callable[..., Fork], sync: Callable[..., Result]
) -> None:
    fork = new_fork("j2", "v1.2.0")
    argv = ("merge", "--tag", "v9.0.0", *DB, "--apply", "--markers", "gpu_tuned_embed")
    rc, out, _ = sync(fork, *argv)
    assert rc == 0 and "nothing to move" in out


@needs_dotfiles
def test_j5_merge_adds_fork_notice_once(
    new_fork: Callable[..., Fork], sync: Callable[..., Result]
) -> None:
    fork = new_fork("j4", "v1.2.0")
    Git.commit_file(fork.path, "README.md", "# Proj\nbody\n", "fork readme")
    rc, out, _ = sync(fork, "merge", "--tag", "v7.0.0", *DB, "--apply")
    assert rc == 0 and "added the fork notice" in out
    lines = (fork.path / "README.md").read_text().splitlines()
    assert lines[0] == "<!-- fork-notice -->" and "Fork notice" in lines[1]
    assert "# Proj" in lines and fork.git("status", "--porcelain") == ""
    argv = ("merge", "--tag", "v9.0.0", *DB, "--apply", "--markers", "gpu_tuned_embed")
    rc, out, _ = sync(fork, *argv)
    assert rc == 0 and "fork notice already at the top" in out
    assert (fork.path / "README.md").read_text().count("fork-notice") == 1


def test_sync_default_quarantined_default_branch_refused(
    new_fork: Callable[..., Fork], sync: Callable[..., Result]
) -> None:
    fork = new_fork("j5", "v1.2.0")
    fork.git("branch", "-q", "qd", "main")
    fork.git("checkout", "-q", "qd")
    Git.commit_file(fork.path, "rules_local/a", "x\n", "q")
    fork.git("branch", "-q", "-f", "main", "qd")
    fork.git("checkout", "-q", "tuned-builds")
    rc, _, err = sync(fork, "sync-default", *DB, "--no-remote")
    assert rc == 4 and "carries a quarantine commit" in err


@needs_dotfiles
def test_quarantine_dry_run_apply_and_again(
    new_fork: Callable[..., Fork], sync: Callable[..., Result]
) -> None:
    fork = new_fork("q1", "v1.2.0")
    (fork.path / "README.md").write_text("# Proj\n")
    fork.git("add", "README.md")
    Git.commit_file(fork.path, "CLAUDE.md", "mine\n", "add rule file and readme")
    before = fork.git("rev-parse", "HEAD")
    rc, out, _ = sync(fork, "quarantine", *DB)
    assert rc == 0 and "rules_local/CLAUDE.md" in out
    assert fork.git("rev-parse", "HEAD") == before
    assert (fork.path / "CLAUDE.md").is_file()
    rc, out, _ = sync(fork, "quarantine", *DB, "--apply")
    assert rc == 0 and "added the fork notice" in out
    assert not (fork.path / "CLAUDE.md").exists()
    assert (fork.path / "rules_local" / "CLAUDE.md").is_file()
    assert (fork.path / "README.md").read_text().startswith("<!-- fork-notice -->\n")
    assert fork.git("status", "--porcelain") == ""
    assert fork.git("rev-list", "--merges", "--count", "HEAD~2..HEAD") == "0"
    head = fork.git("rev-parse", "HEAD")
    rc, out, _ = sync(fork, "quarantine", *DB, "--apply")
    assert rc == 0 and "fork notice already" in out
    assert fork.git("rev-parse", "HEAD") == head


def test_sync_default_mirror_defaults_to_upstream_mirror(
    new_fork: Callable[..., Fork],
    sync: Callable[..., Result],
    upstream: Upstream,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("GPU_TUNED_MIRROR_BRANCH")
    fork = new_fork("q2", "v1.2.0")
    fork.git("branch", "-q", "upstream_mirror", upstream.m3)
    rc, out, _ = sync(fork, "sync-default", *DB, "--no-remote")
    short5 = fork.git("rev-parse", "--short=10", upstream.m5)
    assert rc == 0 and f"local upstream_mirror is now {short5}" in out
    assert fork.git("rev-parse", "upstream_mirror") == upstream.m5
    fork = new_fork("q3", "v1.2.0")
    fork.git("branch", "-q", "upstream_mirror", upstream.m3)
    fork.git("checkout", "-q", "upstream_mirror")
    Git.commit_file(fork.path, "rules_local/a", "x\n", "q")
    fork.git("checkout", "-q", "tuned-builds")
    rc, _, err = sync(fork, "sync-default", *DB, "--no-remote")
    assert rc == 4 and "carries a quarantine commit" in err


def test_j5_merge_apply_without_dotfiles_refused_before_merging(
    new_fork: Callable[..., Fork],
    sync: Callable[..., Result],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fork = new_fork("j3", "v1.2.0")
    monkeypatch.delenv("DOTFILES_DIR")
    rc, _, err = sync(fork, "merge", "--tag", "v7.0.0", *DB, "--apply")
    assert rc == 2 and "DOTFILES_DIR is not set" in err
    assert fork.git("rev-parse", "HEAD") == fork.git("rev-parse", "tuned-builds")
    assert not fork.backups()


# ---- tracked files a .gitignore matches (J6) ----------------------------------


@needs_dotfiles
def test_j6_merge_moves_ignored_files_in_own_commit(
    new_fork: Callable[..., Fork], sync: Callable[..., Result]
) -> None:
    fork = new_fork("i1", "v1.2.0")
    rc, out, err = sync(fork, "merge", "--tag", "v6.0.0", *DB, "--apply")
    assert rc == 0 and "fixed 1 file(s) in one commit" in out, err
    assert "REVIEW before release" in err
    assert (fork.path / "ignored_tracked/bench/a.log").is_file()
    assert not (fork.path / "bench").exists()
    assert fork.git("ls-files", "-ci", "--exclude-per-directory=.gitignore") == ""
    assert "Not reviewed" in fork.git("log", "-1", "--format=%B")
    assert fork.git("status", "--porcelain") == ""


@needs_dotfiles
def test_j6_next_merge_carries_edits_and_keeps_new_file_in_home(
    new_fork: Callable[..., Fork], sync: Callable[..., Result]
) -> None:
    fork = new_fork("i2", "v1.2.0")
    assert sync(fork, "merge", "--tag", "v6.0.0", *DB, "--apply")[0] == 0
    rc, out, err = sync(fork, "merge", "--tag", "v6.1.0", *DB, "--apply")
    assert rc == 0, err
    assert (
        "auto-resolved (added upstream, kept in home): ignored_tracked/bench/b.log"
        in out
    )
    moved = (fork.path / "ignored_tracked/bench/a.log").read_text()
    assert moved.endswith("a6\n") and not (fork.path / "bench").exists()
    assert (fork.path / "ignored_tracked/bench/b.log").is_file()
    assert "J6: no tracked file matches" in out
    assert fork.git("ls-files", "-ci", "--exclude-per-directory=.gitignore") == ""
    assert fork.git("status", "--porcelain") == ""


@needs_dotfiles
def test_j6_upstream_delete_of_moved_file_is_auto_resolved(
    new_fork: Callable[..., Fork], sync: Callable[..., Result]
) -> None:
    fork = new_fork("i3", "v1.2.0")
    assert sync(fork, "merge", "--tag", "v6.0.0", *DB, "--apply")[0] == 0
    rc, out, err = sync(fork, "merge", "--tag", "v6.2.0", *DB, "--apply")
    assert rc == 0, err
    assert "auto-resolved (deleted upstream, removed from home)" in out
    assert not (fork.path / "ignored_tracked/bench/a.log").exists()
    assert not fork.merging() and fork.git("status", "--porcelain") == ""


@needs_dotfiles
def test_j6_content_conflict_inside_home_still_stops(
    new_fork: Callable[..., Fork], sync: Callable[..., Result]
) -> None:
    fork = new_fork("i5", "v1.2.0")
    assert sync(fork, "merge", "--tag", "v6.0.0", *DB, "--apply")[0] == 0
    Git.commit_file(
        fork.path, "ignored_tracked/bench/a.log", "a1\na2\na3\na4\na5\nmine\n", "f"
    )
    rc, _, err = sync(fork, "merge", "--tag", "v6.1.0", *DB, "--apply")
    assert rc == 3 and "ignored_tracked/bench/a.log" in err and fork.merging()


@needs_dotfiles
def test_j6_fixer_refusal_after_merge_stops_loudly(
    new_fork: Callable[..., Fork],
    sync: Callable[..., Result],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def refuse(self: ignored_tracked) -> list[str]:
        raise IgnoredTrackedRefused("test refusal")

    monkeypatch.setattr(ignored_tracked, "listed", refuse)
    fork = new_fork("i6", "v1.2.0")
    rc, _, err = sync(fork, "merge", "--tag", "v6.0.0", *DB, "--apply")
    assert rc == 2 and "refused: test refusal" in err
    assert "the merge is committed, the J6 files are not moved" in err


@needs_dotfiles
def test_j6_merge_bringing_none_adds_no_commit(
    new_fork: Callable[..., Fork], sync: Callable[..., Result]
) -> None:
    fork = new_fork("i4", "v1.2.0")
    rc, out, _ = sync(fork, "merge", "--tag", "v7.0.0", *DB, "--apply")
    assert rc == 0 and "J6: no tracked file matches" in out
