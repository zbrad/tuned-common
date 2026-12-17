"""tools/migrate_fork_to_current.py [--repo DIR] [--default-branch NAME] [--apply]
                                   [--retire-old]

Moves one fork to the branch model in docs/UPSTREAM_SYNC.md ("Branches of a quarantined
fork"):
  upstream_mirror  a pure copy of upstream's default branch
  current          upstream_mirror + the quarantine commit + the README fork notice;
                   the fork's GitHub default, protected (pull request required,
                   admins too)
Dry run unless --apply: prints every check and the plan, changes nothing.

--apply: creates upstream_mirror and current locally (current in a scratch worktree, so
         the checkout is not disturbed), pushes both as NEW branches (plain push, never
         --force), sets current as the GitHub default, protects it, sets origin/HEAD.
--retire-old: also deletes the old mirror branch (the one named like upstream's default,
         e.g. main/master) on origin and locally. Refused unless its tip is contained in
         upstream_mirror and no pull request is still based on it. The GitHub default is
         never deleted.

The checkout itself is never touched (current is built in a scratch worktree), so a
dirty tree does not matter. Needs DOTFILES_DIR (dotfiles' quarantine_instructions.py),
gh authenticated, an `upstream` remote and a GitHub origin. Every step checks its own
state, so a half-finished run can be re-run.
Exit: 0 ok, 1 usage, 2 a check failed (nothing changed past that point).

Python port of migrate-fork-to-current.sh (2026-12-11), so it also runs on Windows.
"""

import sys
from tempfile import mkdtemp
from pathlib import Path
from typing import Optional

import tuned_common_path  # noqa: F401  (puts python/ on sys.path)
from tuned_common.fork_repo import ForkRepo
from tuned_common.gh_cli import GhCli
from tuned_common.git_repo import GitRepo

MIRROR = "upstream_mirror"
CURRENT = "current"
# current: pull request required (0 approvals), admins included.
PROTECT_CURRENT: dict[str, object] = {
    "required_status_checks": None,
    "enforce_admins": True,
    "required_pull_request_reviews": {"required_approving_review_count": 0},
    "restrictions": None,
    "allow_force_pushes": False,
    "allow_deletions": False,
}
# upstream_mirror and the working branches: no force push or deletion, admins
# included, no pull request requirement, so the mirror's fast-forward sync and our
# pushes still work.
PROTECT_NO_FORCE: dict[str, object] = {
    **PROTECT_CURRENT,
    "required_pull_request_reviews": None,
}


class _Refused(Exception):
    """A check failed; the message is printed and the exit code is <rc>."""

    def __init__(self, message: str, rc: int = 2) -> None:
        super().__init__(message)
        self.rc = rc


class MigrateForkToCurrent:
    """One fork's move to upstream_mirror + current, checked step by step."""

    def __init__(
        self,
        repo: Path,
        default_branch: Optional[str],
        retire_old: bool,
        gh: Optional[GhCli] = None,
    ) -> None:
        """Set the fork's checkout, upstream's default branch (None: look it up)."""
        self.fork = ForkRepo(repo, gh)
        self.git = self.fork.git
        self.gh = self.fork.gh
        self.db = default_branch or ""
        self.retire = retire_old
        self.slug = ""
        self.gh_default = ""
        self.tool: Optional[Path] = None
        self.remote_heads: set[str] = set()

    @classmethod
    def main(cls, argv: list[str], gh: Optional[GhCli] = None) -> int:
        """Parse <argv>, run the checks, the plan and (with --apply) the change."""
        repo, db, apply, retire = ".", None, False, False
        args = list(argv)
        while args:
            arg = args.pop(0)
            if arg in ("--repo", "--default-branch") and args:
                value = args.pop(0)
                repo, db = (value, db) if arg == "--repo" else (repo, value)
            elif arg == "--apply":
                apply = True
            elif arg == "--retire-old":
                retire = True
            elif arg in ("-h", "--help"):
                print(__doc__.split("\n\nPython port")[0])
                return 0
            else:
                print(f"ERROR: unknown option '{arg}' (see --help)", file=sys.stderr)
                return 1
        top = GitRepo(Path(repo)).output("rev-parse", show_toplevel=True)
        if top is None:
            print(f"ERROR: not a git repository: {repo}", file=sys.stderr)
            return 1
        run = cls(Path(top), db, retire, gh)
        try:
            run.check()
            run.plan()
            if not apply:
                print("  (dry run: pass --apply)")
                return 0
            run.apply()
            if retire:
                run.retire_old()
        except _Refused as refused:
            print(f"ERROR: {refused}", file=sys.stderr)
            return refused.rc
        print(
            f"== done (nothing else pushed). Next: sync {MIRROR} with "
            f"'upstream_sync.py sync-default', update {CURRENT} by pull request."
        )
        return 0

    @staticmethod
    def note(text: str) -> None:
        """One indented progress line."""
        print(f"  {text}")

    def short(self, ref: str) -> str:
        """<ref>'s 10-character sha, or (missing)."""
        return self.git.output("rev-parse", ref, short=10) or "(missing)"

    def heads_on_origin(self, *names: str) -> set[str]:
        """Which of the branch <names> origin has; with none, all its branches."""
        listing = self.git.output("ls-remote", "origin", *names, heads=True) or ""
        return {
            line.split()[1].removeprefix("refs/heads/")
            for line in listing.splitlines()
            if len(line.split()) == 2
        }

    def check(self) -> None:
        """Every precondition, before anything changes; fills in the fork's facts."""
        print(f"== repo: {self.git.path.name}")
        print("== checks")
        if not self.git.is_fork():
            raise _Refused("no 'upstream' remote: not a fork")
        if not self.git.has_remote("origin"):
            raise _Refused("no 'origin' remote")
        if self.git.output("rev-parse", is_shallow_repository=True) != "false":
            raise _Refused("shallow clone: git fetch --unshallow upstream first")
        self.tool = ForkRepo.quarantine_tool()
        if self.tool is None:
            raise _Refused(
                "DOTFILES_DIR is unset or lacks common/quarantine_instructions.py"
            )
        if not self.gh.authenticated():
            raise _Refused("gh is missing or not authenticated")
        mismatch = self.fork.parent_mismatch()
        if mismatch is not None:
            raise _Refused(mismatch)
        origin, upstream = self.fork.remote("origin"), self.fork.remote("upstream")
        assert origin is not None and upstream is not None  # parent_mismatch checked
        self.slug = origin.slug
        if not self.db:
            self.db = self.fork.upstream_default_branch() or ""
            if not self.db:
                raise _Refused(
                    "cannot determine upstream's default branch; pass --default-branch"
                )
        fetched = self.git.output(
            "fetch",
            "upstream",
            f"+refs/heads/{self.db}:refs/remotes/upstream/{self.db}",
            quiet=True,
            no_recurse_submodules=True,
        )
        if fetched is None:
            raise _Refused(f"cannot fetch upstream/{self.db}")
        repo_path = f"repos/{self.slug}"
        gh_default = self.gh.api(repo_path, jq=".default_branch")
        visibility = self.gh.api(repo_path, jq=".visibility")
        if not gh_default or not visibility:
            raise _Refused(f"cannot read {self.slug} from GitHub (default branch)")
        self.gh_default = gh_default
        actions = (
            self.gh.api(f"{repo_path}/actions/permissions", jq=".enabled") or "unknown"
        )
        open_prs = self.open_prs()
        self.remote_heads = self.heads_on_origin(MIRROR, CURRENT, self.db)
        self.note(
            f"fork {self.slug} ({visibility}); upstream {upstream.slug} default "
            f"'{self.db}' at {self.short(f'refs/remotes/upstream/{self.db}')}"
        )
        self.note(
            f"GitHub default branch now: {self.gh_default}; open PRs: {open_prs}; "
            f"Actions enabled: {actions}"
        )
        if visibility == "public" and actions == "true":
            self.note(
                "WARNING: Actions is enabled on a public fork; CLAUDE.md says it "
                "should be off (not changed here)"
            )
        for branch in (MIRROR, CURRENT):
            if branch in self.remote_heads:
                self.note(f"origin already has {branch}")
        if self.gh_default == self.db:
            self.note(f"the GitHub default is the old mirror branch '{self.db}'")

    def open_prs(self, base: Optional[str] = None) -> str:
        """Open PRs on the fork, based on <base> if given; 'unknown' on error."""
        options: dict[str, str] = {"state": "open", "json": "number", "jq": "length"}
        if base is not None:
            options["base"] = base
        return self.gh.output("pr", "list", repo=self.slug, **options) or "unknown"

    def plan(self) -> None:
        """What --apply would do."""
        print("== plan")
        self.note(
            f"1. {MIRROR} = upstream/{self.db} (local, then pushed as a new branch)"
        )
        self.note(
            f"2. {CURRENT} = {MIRROR} + quarantine commit + README fork notice "
            "(scratch worktree), pushed as a new branch"
        )
        self.note(
            f"3. GitHub default -> {CURRENT}; protect {CURRENT} (pull request "
            "required, enforce_admins, no force push or deletion)"
        )
        if self.retire:
            self.note(
                f"4. delete '{self.db}' on origin and locally if contained in "
                f"{MIRROR} and no PR is open"
            )
        else:
            self.note(
                f"4. (the old '{self.db}' is kept; pass --retire-old to delete it)"
            )

    def push(self, *args: str) -> None:
        """git push origin <args>, output shown; the caller checks the result."""
        done = self.git.raw("push", "origin", *args)
        for line in (done.stdout + done.stderr).decode(errors="replace").splitlines():
            if line and not line.startswith("dispatch:"):
                self.note(f"push: {line}")

    def apply(self) -> None:
        """Build both branches, push them, set and protect the GitHub default."""
        print("== apply")
        upstream_ref = f"refs/remotes/upstream/{self.db}"
        if self.git.output(
            "rev-parse", f"refs/heads/{MIRROR}", quiet=True, verify=True
        ):
            moved = self.git.output(
                "fetch", ".", f"{upstream_ref}:refs/heads/{MIRROR}", quiet=True
            )
            same = self.git.output("rev-parse", f"refs/heads/{MIRROR}") == (
                self.git.output("rev-parse", upstream_ref)
            )
            if moved is None and not same:
                raise _Refused(
                    f"local {MIRROR} is not a fast-forward of upstream/{self.db}; "
                    "the mirror must stay pure"
                )
        elif self.git.output("branch", MIRROR, upstream_ref) is None:
            raise _Refused(f"cannot create local {MIRROR}")
        self.note(f"local {MIRROR} at {self.short(f'refs/heads/{MIRROR}')}")
        if not self.git.output(
            "rev-parse", f"refs/heads/{CURRENT}", quiet=True, verify=True
        ):
            if CURRENT in self.remote_heads:
                raise _Refused(
                    f"origin has {CURRENT} but local does not: fetch it first "
                    f"(git fetch origin {CURRENT}:{CURRENT})"
                )
            self.build_current()
        self.note(f"local {CURRENT} at {self.short(f'refs/heads/{CURRENT}')}")
        self.push(f"{MIRROR}:refs/heads/{MIRROR}", f"{CURRENT}:refs/heads/{CURRENT}")
        if self.heads_on_origin(MIRROR, CURRENT) != {MIRROR, CURRENT}:
            raise _Refused(f"origin lacks {MIRROR} or {CURRENT} after the push")
        for branch in (MIRROR, CURRENT):
            self.git.output(
                "branch", branch, quiet=True, set_upstream_to=f"origin/{branch}"
            )
        repo_path = f"repos/{self.slug}"
        if self.gh_default != CURRENT:
            now = self.github_write(
                repo_path, "PATCH", {"default_branch": CURRENT}, ".default_branch"
            )
            self.note(f"default branch -> {now}")
        url = self.github_write(
            f"{repo_path}/branches/{CURRENT}/protection", "PUT", PROTECT_CURRENT, ".url"
        )
        self.note(f"protected: {url}")
        for branch in [MIRROR, *self.working_branches()]:
            url = self.github_write(
                f"{repo_path}/branches/{branch}/protection",
                "PUT",
                PROTECT_NO_FORCE,
                ".url",
            )
            self.note(f"protected ({branch}, no force/delete): {url}")
        if (
            self.git.output("fetch", "origin", quiet=True, no_recurse_submodules=True)
            is None
            or self.git.output("remote", "set-head", "origin", "--auto") is None
        ):
            self.note("WARNING: could not refresh origin/HEAD; git remote set-head -a")

    def working_branches(self) -> list[str]:
        """Origin's branches that get no-force/no-delete protection beside the mirror.

        Every tuned-builds* branch (nccl keeps one per toolkit), and the checkout's own
        branch when origin has it (pyzmq works on ipc-builds). Never the old default,
        which --retire-old may delete, nor current, which has its own protection.
        """
        heads = self.heads_on_origin()
        wanted = {b for b in heads if b.startswith("tuned-builds")}
        checked_out = self.git.current_branch()
        if checked_out in heads:
            wanted.add(checked_out)
        wanted -= {self.db, CURRENT, MIRROR}
        if not wanted:
            self.note("origin has no working branch (tuned-builds*); none protected")
        return sorted(wanted)

    def github_write(
        self, path: str, method: str, payload: dict[str, object], jq: str
    ) -> str:
        """gh api <method> <path> with <payload>; its answer, or refused on failure."""
        answer = self.gh.api(path, method=method, payload=payload, jq=jq)
        if not answer:
            raise _Refused(
                f"gh api {method} {path} failed; what is above this line is done, "
                "the rest is not (re-run after fixing it)"
            )
        return answer

    def build_current(self) -> None:
        """current = upstream_mirror + quarantine + fork notice, in a scratch tree."""
        assert self.tool is not None  # check() found it
        scratch = Path(mkdtemp(prefix="migrate-fork-"))
        worktree = scratch / "w"
        try:
            added = self.git.output(
                "worktree", "add", "-q", "-b", CURRENT, str(worktree), MIRROR
            )
            if added is None:
                raise _Refused(f"cannot add a worktree for {CURRENT}")
            fork = ForkRepo(worktree, self.gh)
            sys.stdout.flush()  # our lines before the quarantine tool's
            rc = fork.quarantine(
                self.tool,
                "--apply",
                "--branch",
                CURRENT,
                "--upstream-ref",
                f"upstream/{self.db}",
            )
            if rc != 0:
                raise _Refused(f"quarantine failed; {CURRENT} not created")
            notice = fork.ensure_fork_notice()
            if notice is None:
                raise _Refused(f"cannot commit the fork notice; {CURRENT} not created")
            self.note(notice)
        except _Refused:
            self.git.output("worktree", "remove", "--force", str(worktree))
            self.git.output("branch", "-D", CURRENT)
            raise
        finally:
            self.git.output("worktree", "remove", "--force", str(worktree))
            try:
                scratch.rmdir()
            except OSError as error:
                self.note(f"WARNING: scratch worktree left at {scratch}: {error}")

    def retire_old(self) -> None:
        """Delete the old mirror branch on origin and locally, if that loses nothing."""
        db = self.db
        print(f"== retire '{db}'")
        if db in (CURRENT, MIRROR):
            raise _Refused(f"refusing: '{db}' is one of the new branches")
        if self.gh.api(f"repos/{self.slug}", jq=".default_branch") != CURRENT:
            raise _Refused(f"refusing: the GitHub default is not {CURRENT}")
        # GitHub retargets open PRs to the new default, so count those still on db.
        based = self.open_prs(base=db)
        if based != "0":
            raise _Refused(
                f"refusing: {based} open PR(s) based on '{db}' "
                "(unknown counts as unsafe)"
            )
        if db in self.remote_heads:
            fetched = self.git.output(
                "fetch",
                "origin",
                f"+refs/heads/{db}:refs/remotes/origin/{db}",
                quiet=True,
                no_recurse_submodules=True,
            )
            if fetched is None:
                raise _Refused(f"refusing: cannot fetch origin/{db} to compare it")
            if not self.contained(f"refs/remotes/origin/{db}"):
                raise _Refused(f"refusing: origin/{db} has commits {MIRROR} lacks")
            self.push("--delete", db)
            if self.heads_on_origin(db):
                raise _Refused(
                    f"origin still has '{db}' after the delete; local '{db}' left alone"
                )
        else:
            self.note(f"origin has no '{db}'")
        if self.git.output("rev-parse", f"refs/heads/{db}", quiet=True, verify=True):
            if self.git.current_branch() == db:
                self.note(f"local {db} is checked out; left")
            elif self.contained(f"refs/heads/{db}"):
                self.git.output("branch", "-D", db, quiet=True)
                self.note(f"deleted local {db}")
            else:
                self.note(f"local {db} has commits {MIRROR} lacks; left")
        self.git.output(
            "fetch", "origin", quiet=True, prune=True, no_recurse_submodules=True
        )

    def contained(self, ref: str) -> bool:
        """Whether <ref> is an ancestor of (or equal to) local upstream_mirror."""
        done = self.git.raw("merge-base", "--is-ancestor", ref, f"refs/heads/{MIRROR}")
        return done.returncode == 0


if __name__ == "__main__":
    sys.exit(MigrateForkToCurrent.main(sys.argv[1:]))
