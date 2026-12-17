"""tools/upstream_sync.py <plan|sync-default|merge|quarantine> [options]

Brings a tuned fork up to a named upstream point. Read the policy and the reasons
in docs/UPSTREAM_SYNC.md. The only remote change is sync-default's server-side
fast-forward of the fork's default branch (gh repo sync, never --force). Nothing
else here pushes, forces, or deletes.

  plan          (default) read-only report: the default-branch mirror state, the
                chosen target, every gate, and what --apply would do.
  sync-default  the fork's GitHub mirror first, then local: (1) check everything
                locally, changing nothing; (2) gh repo sync <fork> --branch <default>
                (server-side, fast-forward only, never --force); (3) fetch origin and
                fast-forward the local default branch from it. Local follows the mirror.
  quarantine    on the checked-out --branch: move the agent rule files (dotfiles'
                quarantine_instructions.py) and add the README fork notice, no merge.
                Dry run unless --apply. For the first quarantine of a branch that
                already contains upstream.
  merge         merge a named upstream tag (--tag) or an upstream-main commit (--pin)
                into the tuned branch. Dry run unless --apply. After the merge commit:
                the agent rule files (J5), then tracked files a .gitignore matches (J6,
                tools/ignored_tracked.py, unreviewed), each in a commit of its own.

Options:
  --repo DIR              repo to act on (default: current directory)
  --branch NAME           the tuned branch (default tuned-builds); never switched to
  --mirror-branch NAME    the fork's pure mirror of upstream's default branch (default
                          upstream_mirror; env GPU_TUNED_MIRROR_BRANCH). sync-default
                          syncs this one; the fork's public default is 'current'
                          (merge-forward + quarantine).
  --default-branch NAME   upstream's default branch (default: upstream/HEAD, else asked
                          of the upstream remote and said so)
  --upstream-ref REF      what "upstream" means for gates and the stamp
                          (default upstream/<default-branch>;
                          env GPU_TUNED_UPSTREAM_REF)
  --tag-re REGEX          stable-tag pattern (env GPU_TUNED_UPSTREAM_TAG_RE,
                          default '^v[0-9]+\\.[0-9]+\\.[0-9]+$')
  --tag-glob GLOB         the tags to FETCH, one '*' only as in a refspec (default 'v*';
                          never --tags, pytorch has ~12k CI tags)
  --markers A,B,..        fork-local strings that must survive a merge (env
                          GPU_TUNED_FORK_MARKERS, default 'gpu_tuned_')
  --tag TAG | --pin SHA   the merge target (default for plan: newest stable local tag)
  --fetch                 fetch the default branch and the stable tags first
  --apply                 (merge) really merge; creates <branch>-backup-<date> first
  --no-remote             (sync-default) skip the GitHub hop; fast-forward local
                          straight from upstream (offline, or when you will sync the
                          fork yourself)

Exit status: 0 ok, 1 usage, 2 preflight (or git refused to start the merge), 3 merge
conflict (merge left in progress), 4 a gate refused the target, 5 a fork marker was
lost (merge staged, NOT committed).

Python port of upstream-sync.sh (2026-12-11), so it also runs on Windows.
"""

from os import environ
from re import compile as re_compile, findall
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional

import tuned_common_path  # noqa: F401  (puts python/ on sys.path)
from ignored_tracked import _Refused as IgnoredTrackedRefused
from ignored_tracked import ignored_tracked
from tuned_common.fork_repo import ForkRepo
from tuned_common.gh_cli import GhCli
from tuned_common.git_repo import GitRepo
from tuned_common.github_remote import GitHubRemote

COMMANDS = ("plan", "sync-default", "merge", "quarantine")
# Quarantine homes: a merge conflict of a mechanical kind inside one is settled.
HOME_DIRS = ("rules_advisory", "rules_local", "advisory_github", "ignored_tracked")
VALUE_OPTIONS = {
    "--repo": "repo",
    "--branch": "branch",
    "--default-branch": "db",
    "--mirror-branch": "mirror",
    "--upstream-ref": "up_ref",
    "--tag-re": "tag_re",
    "--tag-glob": "tag_glob",
    "--markers": "markers",
    "--tag": "target_tag",
    "--pin": "target_pin",
}
FLAG_OPTIONS = {
    "--fetch": "do_fetch",
    "--apply": "apply",
    "--no-remote": "no_remote",
}
SHOWN_LINES = 40


class _Stop(Exception):
    """End the run with exit code <rc>; a message, if any, goes to stderr first."""

    def __init__(self, rc: int, message: str = "") -> None:
        super().__init__(message)
        self.rc = rc
        self.message = message


class UpstreamSync:
    """One run of plan, sync-default, merge or quarantine on a fork checkout."""

    def __init__(
        self, top: Path, settings: dict[str, str], gh: Optional[GhCli]
    ) -> None:
        """Set the fork's top directory and the parsed options (see main)."""
        self.fork = ForkRepo(top, gh)
        self.git = self.fork.git
        self.gh = self.fork.gh
        self.top = top
        self.cmd = settings["cmd"]
        self.branch = settings["branch"]
        self.mirror = settings["mirror"]
        self.db = settings["db"]
        self.up_ref = settings["up_ref"]
        self.tag_re = re_compile(settings["tag_re"])
        self.tag_re_text = settings["tag_re"]
        self.tag_glob = settings["tag_glob"]
        self.markers = settings["markers"]
        self.target_tag = settings["target_tag"]
        self.target_pin = settings["target_pin"]
        self.do_fetch = settings["do_fetch"] == "1"
        self.apply = settings["apply"] == "1"
        self.no_remote = settings["no_remote"] == "1"
        self.failed = False
        self.fail_rc = 4
        self.already = False
        self.stale_tags = False
        self.target_ref = ""
        self.target_label = ""
        self.tool: Optional[Path] = None

    # ---- command line -------------------------------------------------------------

    @classmethod
    def main(cls, argv: list[str], gh: Optional[GhCli] = None) -> int:
        """Parse <argv> and run the command; the exit status."""
        env = environ
        settings = {
            "cmd": "plan",
            "repo": ".",
            "branch": "tuned-builds",
            "mirror": env.get("GPU_TUNED_MIRROR_BRANCH") or "upstream_mirror",
            "db": env.get("GPU_TUNED_UPSTREAM_DEFAULT_BRANCH", ""),
            "up_ref": env.get("GPU_TUNED_UPSTREAM_REF", ""),
            "tag_re": env.get("GPU_TUNED_UPSTREAM_TAG_RE")
            or r"^v[0-9]+\.[0-9]+\.[0-9]+$",
            "tag_glob": env.get("GPU_TUNED_UPSTREAM_TAG_GLOB") or "v*",
            "markers": env.get("GPU_TUNED_FORK_MARKERS") or "gpu_tuned_",
            "target_tag": "",
            "target_pin": "",
            **{key: "0" for key in FLAG_OPTIONS.values()},
        }
        args = list(argv)
        if args and args[0] in COMMANDS:
            settings["cmd"] = args.pop(0)
        while args:
            arg = args.pop(0)
            if arg in ("-h", "--help"):
                print(__doc__.split("\n\nPython port")[0])
                return 0
            if arg in VALUE_OPTIONS and args:
                settings[VALUE_OPTIONS[arg]] = args.pop(0)
            elif arg in FLAG_OPTIONS:
                settings[FLAG_OPTIONS[arg]] = "1"
            else:
                print(f"ERROR: unknown option '{arg}' (see --help)", file=sys.stderr)
                return 1
        if settings["target_tag"] and settings["target_pin"]:
            print("ERROR: --tag and --pin are exclusive", file=sys.stderr)
            return 1
        try:
            top = GitRepo(Path(settings["repo"])).output(
                "rev-parse", show_toplevel=True
            )
            if top is None:
                raise _Stop(1, f"not a git repository: {settings['repo']}")
            run = cls(Path(top), settings, gh)
            if not run.git.is_fork():
                raise _Stop(1, "no 'upstream' remote: this is not a fork")
            return run.dispatch()
        except _Stop as stop:
            if stop.message:
                cls.err(f"ERROR: {stop.message}")
            return stop.rc

    def dispatch(self) -> int:
        """Run the chosen command; its exit status."""
        if self.cmd == "plan":
            return self.do_plan()
        if self.cmd == "sync-default":
            self.do_sync_default()
        elif self.cmd == "merge":
            self.do_merge()
        else:
            self.require_quarantine_tool()
            return self.do_quarantine()
        return 0

    # ---- small helpers ------------------------------------------------------------

    @staticmethod
    def note(text: str) -> None:
        """One indented progress line on stdout."""
        print(f"  {text}")

    @staticmethod
    def err(text: str) -> None:
        """One line on stderr; stdout is flushed first, to keep the order."""
        sys.stdout.flush()
        print(text, file=sys.stderr)

    def gate(self, text: str) -> None:
        """A gate refused the target; the run goes on reporting, then exits 4."""
        self.err(f"  GATE FAIL: {text}")
        self.failed = True

    def short(self, ref: str) -> str:
        """<ref>'s commit as 10 hex digits, or (missing)."""
        return (
            self.git.output("rev-parse", f"{ref}^{{commit}}", short=10, verify=True)
            or "(missing)"
        )

    def rel(self, a: str, b: str) -> str:
        """`git rev-list --left-right --count a...b`: "<only in a>\\t<only in b>"."""
        counts = self.git.output("rev-list", f"{a}...{b}", left_right=True, count=True)
        return counts or "? ?"

    def has_ref(self, ref: str) -> bool:
        """Whether <ref> names an object."""
        return self.git.raw("rev-parse", "-q", "--verify", ref).returncode == 0

    def is_ancestor(self, a: str, b: str) -> bool:
        """Whether <a> is an ancestor of, or equal to, <b>."""
        return self.git.raw("merge-base", "--is-ancestor", a, b).returncode == 0

    def commit_of(self, ref: str) -> str:
        """<ref>'s full commit sha, or "" if it is none."""
        return self.git.output("rev-parse", "-q", "--verify", f"{ref}^{{commit}}") or ""

    def git_text(self, *args: str) -> tuple[int, str]:
        """git <args>: exit code and stdout + stderr as text, for showing."""
        done = self.git.raw(*args)
        text = (done.stdout + done.stderr).decode(errors="replace")
        return done.returncode, text

    def show(self, prefix: str, text: str) -> None:
        """Each non-empty line of <text>, with <prefix>, on stdout."""
        for line in text.splitlines():
            if line:
                print(f"  {prefix}{line}")

    @staticmethod
    def version_key(tag: str) -> list[tuple[int, int | str]]:
        """A `sort -V`-like key: digit runs compare as numbers."""
        return [
            (0, int(part)) if part.isdigit() else (1, part)
            for part in findall(r"\d+|\D+", tag)
        ]

    def newest_stable(self, tags: list[str]) -> str:
        """The newest tag matching the stable pattern, or ""."""
        stable = [t for t in tags if self.tag_re.search(t)]
        return max(stable, key=self.version_key) if stable else ""

    # ---- shared steps -------------------------------------------------------------

    def detect_default_branch(self) -> None:
        """upstream's default branch: given, else upstream/HEAD, else asked of it."""
        if not self.db:
            local = self.git.output(
                "symbolic-ref", "refs/remotes/upstream/HEAD", quiet=True, short=True
            )
            self.db = (local or "").removeprefix("upstream/")
            if not self.db:
                self.db = self.git.remote_default_branch("upstream") or ""
                if self.db:
                    self.note(
                        f"default branch '{self.db}' was read from the upstream "
                        "remote (pass --default-branch to skip the lookup)"
                    )
        if not self.db:
            raise _Stop(
                2, "cannot determine upstream's default branch; pass --default-branch"
            )
        self.up_ref = self.up_ref or f"upstream/{self.db}"

    def fetch_upstream(self) -> None:
        """Fetch upstream's default branch and the stable-tag glob; errors are shown."""
        _, text = self.git_text(
            "fetch",
            "-q",
            "--no-recurse-submodules",
            "upstream",
            f"+refs/heads/{self.db}:refs/remotes/upstream/{self.db}",
            f"+refs/tags/{self.tag_glob}:refs/tags/{self.tag_glob}",
        )
        self.show("fetch: ", text)

    def report_mirror(self) -> None:
        """Where upstream, the local mirror and origin's mirror stand."""
        m, up = self.mirror, f"refs/remotes/upstream/{self.db}"
        local, origin = f"refs/heads/{m}", f"refs/remotes/origin/{m}"
        print(f"== default-branch mirror ({m})")
        self.note(f"upstream/{self.db}  {self.short(up)}")
        self.note(
            f"local {m}      {self.short(local)}   (vs upstream: "
            f"{self.rel(local, up)} [local-only upstream-only])"
        )
        self.note(
            f"origin/{m}    {self.short(origin)}   (vs local:    "
            f"{self.rel(origin, local)} [origin-only local-only])"
        )
        if self.has_ref(origin) and not self.is_ancestor(origin, up):
            self.note(
                f"WARNING: origin/{m} has commits upstream/{self.db} lacks; the "
                "fork's mirror is meant to be pure"
            )

    def preflight(self) -> None:
        """On the tuned branch, no tracked changes, no merge or rebase under way."""
        current = self.git.current_branch()
        if current != self.branch:
            self.err(
                f"  PREFLIGHT FAIL: on '{current or 'detached HEAD'}', not "
                f"'{self.branch}' (the tool never switches branches)"
            )
            self.failed, self.fail_rc = True, 2
        if self.git.output("status", porcelain=True, untracked_files="no"):
            self.err(
                "  PREFLIGHT FAIL: tracked changes in the working tree; commit or "
                "stash first"
            )
            self.failed, self.fail_rc = True, 2
        git_dir = Path(self.git.output("rev-parse", absolute_git_dir=True) or ".git")
        if any(
            (git_dir / name).exists()
            for name in ("rebase-merge", "rebase-apply", "MERGE_HEAD")
        ):
            self.err("  PREFLIGHT FAIL: a merge or rebase is already in progress")
            self.failed, self.fail_rc = True, 2

    def local_tags(self) -> list[str]:
        """Every local tag name."""
        return (self.git.output("tag", list=True) or "").split()

    def stable_tag_refs(self) -> list[str]:
        """refs/tags/<t> for every stable upstream tag (by regex, never by glob).

        Our own release tags (v0.7.0+gb10..., v26.12-gb10-...) also start with "v" and
        carry OUR commits.
        """
        return [f"refs/tags/{t}" for t in self.local_tags() if self.tag_re.search(t)]

    def carry_loss(self, target: str) -> list[str]:
        """Upstream default-branch commits HEAD carries and <target> lacks.

        Commits whose patch the target has under another sha do not count (a release
        branch cherry-picks fixes from main). Deliberately not "any upstream commit": a
        merged release tag leaves release-only commits in our history (version bumps,
        release metadata) that the next release never contains, and those are
        superseded, not lost. What a move to an older target would really drop is
        default-branch work.
        """
        ups = set(
            (self.git.output("rev-list", self.up_ref, no_merges=True) or "").split()
        )
        left = self.git.output(
            "rev-list",
            f"HEAD...{target}",
            no_merges=True,
            cherry_pick=True,
            left_only=True,
        )
        return sorted(ups & set((left or "").split()))

    def remote_latest_stable_tag(self) -> str:
        """The newest stable tag upstream really has (a read-only network call)."""
        listing = self.git.output("ls-remote", "upstream", tags=True) or ""
        names = [
            fields[1].removeprefix("refs/tags/")
            for fields in (line.split() for line in listing.splitlines())
            if len(fields) == 2 and not fields[1].endswith("^{}")
        ]
        return self.newest_stable(names)

    def warn_stale_tags(self) -> None:
        """Say when upstream has a newer stable tag than the ones fetched here."""
        if (self.target_tag or self.target_pin) and self.do_fetch:
            return
        remote = self.remote_latest_stable_tag()
        local = self.newest_stable(self.local_tags())
        if not remote:
            self.note(
                "WARNING: could not read upstream's tags (offline?); the target below "
                "uses LOCAL tags only"
            )
        elif remote != local:
            self.err(
                f"  WARNING: upstream's newest stable tag is {remote} but the newest "
                f"one fetched here is {local or 'none'}."
            )
            self.err(
                "           The result below is based on the stale local tag. "
                "Re-run with --fetch."
            )
            self.stale_tags = True
        else:
            self.note(f"local tags are current (newest stable: {remote})")

    def resolve_target(self) -> None:
        """The merge target as a commit: the --pin, the --tag, or the newest tag."""
        self.target_ref, self.target_label = "", ""
        if self.target_pin:
            self.target_ref = self.commit_of(self.target_pin)
            self.target_label = f"pin {self.target_pin}"
            if not self.target_ref:
                self.gate(
                    f"pin '{self.target_pin}' is not a commit in this repository "
                    "(fetch first?)"
                )
                return
            if not self.is_ancestor(self.target_ref, self.up_ref):
                self.gate(
                    f"pin {self.target_pin} is not an ancestor of {self.up_ref}; only "
                    "upstream commits may be pinned"
                )
            return
        tag = self.target_tag or self.newest_stable(self.local_tags())
        if not tag:
            self.gate(f"no local tag matches {self.tag_re_text} (try --fetch)")
            return
        self.target_label = f"tag {tag}"
        self.target_ref = self.commit_of(f"refs/tags/{tag}")
        if not self.target_ref:
            self.gate(f"tag '{tag}' not found locally (try --fetch)")
            return
        if not self.tag_re.search(tag):
            self.gate(
                f"tag '{tag}' does not match the stable-tag pattern {self.tag_re_text}"
            )
        self.target_tag = tag

    def check_target_gates(self) -> None:
        """The carry check, the release-branch counter rule, and the switch cost."""
        if not self.target_ref:
            return
        label, branch = self.target_label, self.branch
        if self.is_ancestor(self.target_ref, "HEAD"):
            self.note(
                f"target {label} is already contained in {branch}; nothing to merge"
            )
            self.already = True
            return
        lost = self.carry_loss(self.target_ref)
        if lost:
            self.gate(
                f"{label} lacks {len(lost)} upstream commit(s) {branch} carries. A "
                "merge only adds commits, so it cannot move back to it; use --pin "
                "<upstream commit> or the manual rebuild on the tag "
                "(docs/UPSTREAM_SYNC.md). First few:"
            )
            for sha in lost[:5]:
                line = self.git.output("log", "-1", sha, format="%h %s")
                self.err(f"      {line}")
        else:
            self.note(
                f"carry check ok: {label} contains every upstream commit {branch} "
                "carries"
            )
        if self.target_tag and not self.is_ancestor(self.target_ref, self.up_ref):
            n = self.git.output(
                "rev-list",
                self.target_ref,
                f"^{self.up_ref}",
                count=True,
                no_merges=True,
            )
            self.note(
                f"{label} is on a release branch: {n} commit(s) are not in "
                f"{self.up_ref}"
            )
        gain = self.git.output(
            "rev-list", f"HEAD..{self.target_ref}", count=True, no_merges=True
        )
        self.note(f"switch cost: gain {gain} upstream commit(s)")

    @staticmethod
    def today() -> str:
        """Today's UTC date, YYYY-MM-DD (the backup branch's suffix)."""
        return datetime.now(timezone.utc).strftime("%Y-%m-%d")

    def target_name(self) -> str:
        """The label without its kind: the tag name or the pinned revision."""
        return self.target_label.split(" ", 1)[-1]

    # ---- plan ---------------------------------------------------------------------

    def do_plan(self) -> int:
        """The read-only report; FAIL_RC (2 or 4) when something would refuse."""
        self.detect_default_branch()
        if self.do_fetch:
            self.fetch_upstream()
        print(
            f"== repo: {self.top.name}   tuned branch: {self.branch}   "
            f"upstream ref: {self.up_ref}"
        )
        self.report_mirror()
        print("== preflight")
        self.preflight()
        print("== target")
        self.warn_stale_tags()
        self.resolve_target()
        if self.target_ref:
            strategy = "pin" if self.target_pin else "tag"
            self.note(
                f"{self.target_label} -> {self.short(self.target_ref)}  "
                f"(strategy: {strategy})"
            )
        self.check_target_gates()
        print("== plan")
        if self.failed:
            print("  would NOT proceed (see the failures above)")
            return self.fail_rc
        if self.already:
            print("  nothing to do")
        else:
            print(
                f"  would: back up {self.branch} as {self.branch}-backup-"
                f"{self.today()}, then 'git merge --no-ff --no-commit "
                f"{self.target_name()}', verify fork markers ({self.markers}), then "
                "commit. No push."
            )
            if not self.apply:
                print("  (dry run: pass --apply to do it)")
        return 0

    # ---- merge --------------------------------------------------------------------

    def require_quarantine_tool(self) -> None:
        """dotfiles' quarantine tool, a hard dependency; checked before any change."""
        root = environ.get("DOTFILES_DIR")
        if not root:
            raise _Stop(
                2,
                "DOTFILES_DIR is not set; merge --apply needs the dotfiles checkout "
                "(common/quarantine_instructions.py)",
            )
        self.tool = ForkRepo.quarantine_tool(root)
        if self.tool is None:
            raise _Stop(
                2,
                f"{root}/common/quarantine_instructions.py is missing; update the "
                "dotfiles checkout (git pull --ff-only)",
            )

    def count_marker(self, marker: str, *where: str) -> int:
        """Lines holding <marker> in a revision or the index (--cached)."""
        listing = self.git.output(
            "grep", "-I", "-F", "-c", "-e", marker, *where, "--", "."
        )
        return sum(
            int(line.rsplit(":", 1)[-1]) for line in (listing or "").splitlines()
        )

    def fork_files(self, pre: str) -> set[str]:
        """Files our own commits (not upstream's, not a stable tag's) changed."""
        commits = self.git.output(
            "rev-list",
            "--no-merges",
            pre,
            "--not",
            "--remotes=upstream",
            *self.stable_tag_refs(),
        )
        files: set[str] = set()
        for sha in (commits or "").split():
            names = self.git.output(
                "diff-tree", "--no-commit-id", "--name-only", "-r", sha
            )
            files.update((names or "").splitlines())
        return files

    def do_merge(self) -> None:
        """Plan; with --apply, back up, merge, check markers, commit, quarantine."""
        rc = self.do_plan()
        if rc != 0:
            raise _Stop(rc)
        if not self.apply or self.already:
            return
        if self.stale_tags:
            raise _Stop(
                4, "refusing to --apply on a stale local tag; re-run with --fetch"
            )
        self.require_quarantine_tool()
        pre = self.commit_of("HEAD")
        backup, n = f"{self.branch}-backup-{self.today()}", 1
        while self.has_ref(f"refs/heads/{backup}"):
            n += 1
            backup = f"{self.branch}-backup-{self.today()}-{n}"
        if not pre or self.git.output("branch", backup, pre) is None:
            raise _Stop(2, f"cannot create the backup branch {backup}; nothing merged")
        print(f"== merge   (backup branch: {backup} at {self.short(pre)})")
        code, merge_out = self.git_text(
            "merge", "--no-ff", "--no-commit", self.target_ref
        )
        if code != 0 and not self.auto_resolve_home_conflicts():
            self.merge_failed(backup, merge_out)
        lost_markers = []
        for marker in self.markers.split(","):
            before = self.count_marker(marker, pre)
            after = self.count_marker(marker, "--cached")
            print(f"  marker '{marker}': {before} -> {after} line(s)")
            if after < before:
                lost_markers.append(marker)
        print(
            "  files our own commits changed that the merge removed lines from "
            "(review; informational):"
        )
        ours = self.fork_files(pre)
        shown = 0
        for line in (
            self.git.output("diff", "--cached", "--numstat", pre) or ""
        ).splitlines():
            fields = line.split("\t")
            if len(fields) == 3 and fields[2] in ours and fields[1].isdigit():
                if int(fields[1]) > 0 and shown < 15:
                    print(f"    {fields[2]}  (-{fields[1]} lines)")
                    shown += 1
        if lost_markers:
            self.err(
                f"  FORK MARKER LOST: {' '.join(lost_markers)}. The merge is staged "
                "but NOT committed."
            )
            self.err(
                f"  Inspect (git diff --cached {pre} | grep -n marker), restore the "
                f"lost code (git checkout {pre} -- <file> or --ours), then commit; or: "
                "git merge --abort"
            )
            raise _Stop(5)
        message = f"Merge upstream {self.target_name()} into {self.branch}"
        code, text = self.git_text("commit", "-q", "-m", message)
        if code != 0:
            for line in text.splitlines():
                self.err(f"    {line}")
            raise _Stop(2, "git commit of the merge failed; the merge is left staged")
        print(f"== merged {self.target_label} as {self.short('HEAD')}. Not pushed.")
        self.relocate_agent_rules(self.target_ref)
        self.remove_ignored_tracked()
        self.fork_notice()
        print(f"  stamp base would read: {self.stamp_base(self.target_ref)}")

    def auto_resolve_home_conflicts(self) -> bool:
        """Settle the two mechanical conflict kinds inside the quarantine homes.

        A file upstream added inside a directory the fork moved whole (UA: git's
        directory-rename detection already put it in the home, so keep it there), or
        one upstream deleted that the fork had moved (UD: delete the moved copy).
        Design: ~/.claude/design/advisory-github-quarantine.md, from a replay of the
        2026-11-12 sglang merge (9 UA, 7 UD, nothing else). True when no unmerged path
        is left; any other conflict, or one outside the homes, is left for review.
        """
        git_dir = Path(self.git.output("rev-parse", absolute_git_dir=True) or ".git")
        if not (git_dir / "MERGE_HEAD").is_file():
            return False
        status = self.git.raw("status", "--porcelain=v1", "-z", "--untracked-files=no")
        for entry in status.stdout.decode(errors="surrogateescape").split("\0"):
            kind, path = entry[:2], entry[3:]
            if path.split("/", 1)[0] not in HOME_DIRS:
                continue
            if kind == "UA" and self.git.output("add", "--", path) is not None:
                print(f"  auto-resolved (added upstream, kept in home): {path}")
            elif kind == "UD" and self.git.output("rm", "-q", "--", path) is not None:
                print(f"  auto-resolved (deleted upstream, removed from home): {path}")
        return not self.git.output("diff", "--name-only", "--diff-filter=U")

    def merge_failed(self, backup: str, merge_out: str) -> None:
        """git merge exited non-zero: it refused to start, or it conflicted."""
        git_dir = Path(self.git.output("rev-parse", absolute_git_dir=True) or ".git")
        if not (git_dir / "MERGE_HEAD").is_file():
            # git refused before merging anything (untracked files it would overwrite)
            self.git.output("branch", "-q", "-d", backup)
            self.err(
                "  MERGE NOT STARTED: git refused, nothing changed (backup branch "
                "removed). git said:"
            )
            lines = merge_out.splitlines()
            for line in lines[:SHOWN_LINES]:
                self.err(f"    {line}")
            if len(lines) > SHOWN_LINES:
                self.err(f"    ... ({len(lines) - SHOWN_LINES} more line(s))")
            raise _Stop(2)
        self.err("  MERGE CONFLICT; the merge is left in progress. Conflicted files:")
        conflicted = self.git.output("diff", name_only=True, diff_filter="U") or ""
        for name in conflicted.splitlines():
            self.err(f"    {name}")
        self.err("  resolve and 'git commit', or undo with: git merge --abort")
        self.err(
            "  then re-run the fork-marker check on the resolved tree before "
            "committing (docs/UPSTREAM_SYNC.md)"
        )
        raise _Stop(3)

    def relocate_agent_rules(self, upstream_ref: str) -> None:
        """Move agent rule files a merge brought back (J5), in a commit of their own.

        The merged target is the upstream ref: a tag on a release branch is not in
        upstream's default branch, and its files are still upstream's.
        """
        assert self.tool is not None  # require_quarantine_tool ran
        sys.stdout.flush()
        rc = self.fork.quarantine(
            self.tool,
            "--apply",
            "--branch",
            self.branch,
            "--upstream-ref",
            upstream_ref,
        )
        if rc != 0:
            raise _Stop(
                2,
                "quarantine_instructions.py failed; the merge is committed, the agent "
                "rule files are not moved",
            )

    def remove_ignored_tracked(self) -> None:
        """Move tracked files a merge left matching a repo .gitignore (J6), in a commit
        of their own (tools/ignored_tracked.py --apply --unreviewed).

        Upstream keeps adding files under its own ignore rules. Nobody has checked what
        reads the new ones by path, so the commit says so and the run asks for a review
        before release; one a build reads stays with --keep, by hand.
        """
        sys.stdout.flush()
        fixer = ignored_tracked(self.git.path, self.branch, [])
        try:
            if not fixer.listed():
                print("  J6: no tracked file matches a repo .gitignore rule")
                return
            rc = fixer.run(apply=True, breaks=None, unreviewed=True)
        except IgnoredTrackedRefused as why:
            self.err(f"  ignored_tracked.py refused: {why}")
            rc = 2
        if rc != 0:
            raise _Stop(
                2,
                "ignored_tracked.py failed; the merge is committed, the J6 files are "
                "not moved",
            )
        self.err(
            "  REVIEW before release: the J6 commit moved files nobody has checked; "
            "a file a build or import reads by path must go back with "
            "'tools/ignored_tracked.py --keep PATH' (git revert the commit first)"
        )

    def fork_notice(self) -> None:
        """The README fork notice (ForkRepo.ensure_fork_notice); refuse if it fails."""
        notice = self.fork.ensure_fork_notice()
        if notice is None:
            raise _Stop(2, "cannot commit the fork notice in README.md")
        self.note(notice)

    def stamp_base(self, upstream_ref: str) -> str:
        """The upstream half of gpu_tuned_git_provenance, with <upstream_ref> as ref."""
        url = self.git.output("remote", "get-url", "upstream") or ""
        head = f"upstream {GitHubRemote.public_url(url)} ref {upstream_ref}"
        base = self.git.output("merge-base", "HEAD", upstream_ref)
        if base is None:
            return f"{head} base unknown"
        nearest = self.git.output(
            "describe", base, tags=True, abbrev="0", exclude="tuning-*"
        )
        if nearest:
            dist = self.git.output(
                "rev-list", f"refs/tags/{nearest}..{base}", count=True
            )
            nearest = f"{nearest}+{dist or '?'}"
        return f"{head} base {base} nearest {nearest or 'none'}"

    # ---- sync-default -------------------------------------------------------------

    def do_sync_default(self) -> None:
        """GitHub's mirror first (gh repo sync, fast-forward only), then local."""
        self.detect_default_branch()
        self.fetch_upstream()
        mirror, up = self.mirror, f"refs/remotes/upstream/{self.db}"
        local, origin = f"refs/heads/{mirror}", f"refs/remotes/origin/{mirror}"
        if not self.has_ref(up):
            raise _Stop(2, f"upstream/{self.db} is not fetched")
        print("== 1. checks (nothing is changed until all pass)")
        for ref in (local, origin):
            names = (self.git.output("ls-tree", ref, name_only=True) or "").split("\n")
            if "rules_advisory" in names or "rules_local" in names:
                short_ref = ref.split("/", 2)[2]
                raise _Stop(
                    4,
                    f"{short_ref} carries a quarantine commit (rules_advisory/ or "
                    "rules_local/), so it is not a mirror and sync-default does not "
                    "apply. Use: merge --branch "
                    f"{mirror} --pin upstream/{self.db} --apply (then push with "
                    "approval). Nothing changed.",
                )
        local_ok = self.has_ref(local)
        if local_ok:
            if not self.is_ancestor(local, up):
                raise _Stop(
                    4,
                    f"local {mirror} has commits upstream/{self.db} lacks (not a "
                    "fast-forward); the mirror must stay pure. Nothing changed.",
                )
            if self.git.current_branch() == self.db:
                raise _Stop(
                    2,
                    f"{mirror} is checked out here; the tool will not move the "
                    "checked-out branch. Nothing changed.",
                )
        if self.no_remote:
            self.note(
                "--no-remote: skipping the GitHub hop; local follows upstream directly"
            )
            if self.git.output("fetch", "-q", ".", f"{up}:{local}") is None:
                raise _Stop(2, f"could not fast-forward {mirror} from upstream")
            self.report_mirror()
            self.note(f"local {mirror} is now {self.short(local)}")
            return
        slug = self.check_fork_parent()
        if (
            self.git.output("fetch", "-q", "origin", f"+refs/heads/{mirror}:{origin}")
            is None
        ):
            raise _Stop(2, f"cannot fetch origin/{mirror}")
        if not self.is_ancestor(origin, up):
            raise _Stop(
                4,
                f"origin/{mirror} has commits upstream/{self.db} lacks, so the fork's "
                "mirror is not pure and a fast-forward sync is impossible. Nothing "
                "changed (no --force is ever used).",
            )
        self.report_mirror()
        print(f"== 2. fork mirror: gh repo sync {slug} --branch {mirror}")
        code, text = self.gh.reply("repo", "sync", slug, branch=mirror)
        self.show("gh: ", text)
        if code != 0:
            raise _Stop(4, "gh repo sync failed; local is unchanged")
        print(f"== 3. local: fetch origin, fast-forward {mirror} from it")
        if (
            self.git.output("fetch", "-q", "origin", f"+refs/heads/{mirror}:{origin}")
            is None
        ):
            raise _Stop(2, f"cannot fetch origin/{mirror} after the sync")
        if local_ok:
            if self.git.output("fetch", "-q", ".", f"{origin}:{local}") is None:
                raise _Stop(
                    2,
                    f"could not fast-forward {mirror} from origin (checked out in "
                    "another worktree?)",
                )
        elif self.git.output("branch", mirror, origin) is None:
            raise _Stop(2, f"cannot create local {mirror}")
        self.note(
            f"origin/{mirror} {self.short(origin)}   local {mirror} "
            f"{self.short(local)}   upstream/{self.db} {self.short(up)}"
        )
        if self.commit_of(local) != self.commit_of(up):
            self.note(
                f"NOTE: upstream/{self.db} moved while this ran; the mirror is one "
                "sync behind. Re-run."
            )

    def check_fork_parent(self) -> str:
        """gh logged in, GitHub's parent of origin is upstream; the fork's slug."""
        if not self.gh.authenticated():
            raise _Stop(
                2,
                "gh is missing or not authenticated, so the fork's mirror cannot be "
                "synced. Nothing changed. (--no-remote skips that hop.)",
            )
        origin = self.fork.remote("origin")
        if origin is None:
            raise _Stop(2, "cannot read the fork's GitHub name from the origin remote")
        mismatch = self.fork.parent_mismatch()
        if mismatch is not None:
            raise _Stop(
                4,
                f"{mismatch}; gh repo sync would pull from the wrong place. Nothing "
                "changed.",
            )
        return origin.slug

    # ---- quarantine ---------------------------------------------------------------

    def do_quarantine(self) -> int:
        """On the checked-out --branch: move the rule files and add the notice.

        The dry run's exit status is the quarantine tool's own.
        """
        self.detect_default_branch()
        target = self.up_ref
        if not self.has_ref(f"refs/remotes/upstream/{self.db}"):
            raise _Stop(2, f"upstream/{self.db} is not fetched; run git fetch upstream")
        if self.git.current_branch() != self.branch:
            raise _Stop(2, f"{self.branch} is not checked out (pass --branch)")
        if self.git.output("status", porcelain=True):
            raise _Stop(2, "the working tree is not clean; commit or stash first")
        assert self.tool is not None  # require_quarantine_tool ran
        if not self.apply:
            print(f"== quarantine plan for {self.branch} (dry run; pass --apply)")
            sys.stdout.flush()
            return self.fork.quarantine(
                self.tool, "--branch", self.branch, "--upstream-ref", target
            )
        self.relocate_agent_rules(target)
        self.fork_notice()
        return 0


if __name__ == "__main__":
    sys.exit(UpstreamSync.main(sys.argv[1:]))
