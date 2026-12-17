"""tools/ignored_tracked.py [--repo DIR] [--branch NAME] [--keep PATH]...
                           [--breaks FILE | --unreviewed] [--apply]

The fixer for requirement J6 (docs/ARCHITECTURE.md): no tracked file may match one of
the repo's own ignore rules (`git ls-files -ci --exclude-per-directory=.gitignore`;
repo .gitignore files only, not the global ignore or .git/info/exclude). Tools that
honour .gitignore skip such files silently: osv-scanner missed sglang's go.mod files
under upstream's *.mod (user, 2026-11-15).

Each listed file is handled one of three ways:
  move     to ignored_tracked/<same relative path>, unchanged. ignored_tracked/.gitignore
           holds !* and !*/, since unanchored rules such as *.png still match the copy.
  keep     --keep PATH: stays where it is (code imports it, a build reads it by path)
           and is un-ignored by a "!/<name>" line in a fork-owned .gitignore in its
           own directory (the existing .gitignore there, or the rule's own file when
           a new one would itself be ignored). When the rule excludes a parent
           directory, the line names that directory instead (git cannot re-include a
           file inside an excluded one), written in the directory above it.
  home     a file under rules_advisory/, rules_local/ or advisory_github/ stays in its
           quarantine home, and the home gets the same !* / !*/ .gitignore.

Dry run unless --apply: lists each file with the rule that matches it. --apply makes
one commit on the checked-out branch (--branch asserts its name) that lists the files
by rule and says what the move breaks: the text of --breaks FILE, or with --unreviewed
a line saying nobody has checked (upstream_sync.py merge uses that). Never pushes.
Refused on a detached HEAD, uncommitted changes to tracked files, unmerged paths, or a
destination that already exists. After the commit the J6 check is run again; a file
still listed is an error (a negation cannot re-include a file whose parent directory
is excluded: move it instead).

Exit: 0 nothing to do, or applied and clean; 1 dry run found files; 2 refused or still
not clean; argparse usage errors also exit 2.
"""

from argparse import ArgumentParser, Namespace, RawDescriptionHelpFormatter
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from subprocess import run
from sys import argv as sys_argv
from sys import exit as sys_exit
from sys import stderr
from typing import Optional

HOME = "ignored_tracked"
QUARANTINE_HOMES = ("rules_advisory", "rules_local", "advisory_github")
FORK_IGNORE = (
    "# Fork-owned: re-includes tracked files that upstream's ignore rules match,\n"
    "# kept in place because something reads them by path (tuned-common\n"
    "# tools/ignored_tracked.py --keep, requirement J6).\n"
)
REINCLUDE = (
    "# Re-include everything: the repo's own ignore rules (unanchored ones such as\n"
    "# *.png, or an exception that names the original path) must not hide these\n"
    "# files (tuned-common tools/ignored_tracked.py, requirement J6).\n"
    "!*\n!*/\n"
)


@dataclass(frozen=True)
class Hit:
    """One tracked file that a repo .gitignore rule matches, and what to do with it."""

    path: str
    source: str  # the .gitignore that holds the matching rule, repo-relative
    rule: str  # "<source>:<line> <pattern>", as git check-ignore -v reports it
    action: str  # move, keep or home


class _Refused(Exception):
    """A precondition failed; printed after "refusing: ", exit 2."""


class ignored_tracked:
    """Plan and apply the J6 fix in one checkout."""

    def __init__(self, repo: Path, branch: Optional[str], keep: list[str]) -> None:
        """Remember the checkout, the branch it must be on and the --keep paths."""
        self.repo = repo
        self.want_branch = branch
        self.keep = set(keep)

    @classmethod
    def main(cls, argv: list[str]) -> int:
        """CLI entry point; returns the exit code."""
        args = cls.parse_args(argv)
        tool = cls(Path(args.repo), args.branch, args.keep or [])
        try:
            return tool.run(args.apply, args.breaks, args.unreviewed)
        except _Refused as why:
            print(f"refusing: {why}", file=stderr)
            return 2

    @staticmethod
    def parse_args(argv: list[str]) -> Namespace:
        """Parse the command line."""
        parser = ArgumentParser(
            prog="ignored_tracked.py",
            description=__doc__,
            formatter_class=RawDescriptionHelpFormatter,
        )
        parser.add_argument("--repo", default=".")
        parser.add_argument("--branch", metavar="NAME")
        parser.add_argument("--keep", metavar="PATH", action="append")
        parser.add_argument("--apply", action="store_true")
        group = parser.add_mutually_exclusive_group()
        group.add_argument("--breaks", metavar="FILE", type=Path)
        group.add_argument("--unreviewed", action="store_true")
        return parser.parse_args(argv)

    # ---- git ----------------------------------------------------------------------

    def git(self, *args: str, stdin: Optional[str] = None, check: bool = True) -> str:
        """Run git in the checkout; its stdout. Raises _Refused when <check> fails."""
        done = run(
            ["git", "-C", str(self.repo), *args],
            input=stdin,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="surrogateescape",
            check=False,
        )
        if check and done.returncode != 0:
            raise _Refused(f"git {' '.join(args)}: {done.stderr.strip()}")
        return done.stdout

    def listed(self) -> list[str]:
        """The J6 list: tracked files that match a repo .gitignore rule."""
        out = self.git("ls-files", "-z", "-ci", "--exclude-per-directory=.gitignore")
        return [p for p in out.split("\0") if p]

    def rules(self, paths: list[str]) -> dict[str, tuple[str, str]]:
        """The matching rule of each path, by git check-ignore -v --no-index."""
        if not paths:
            return {}
        out = self.git(
            "check-ignore",
            "-v",
            "-z",
            "--no-index",
            "--stdin",
            stdin="\0".join(paths) + "\0",
            check=False,
        )
        fields = out.split("\0")
        found: dict[str, tuple[str, str]] = {}
        for i in range(0, len(fields) - 3, 4):
            source, line, pattern, path = fields[i : i + 4]
            found[path] = (source, f"{source}:{line} {pattern}")
        return found

    def is_ignored(self, path: str) -> bool:
        """True when an ignore rule excludes <path>, a file or directory on disk.

        No trailing slash: with one, check-ignore matches "/data/*" against the
        directory data/ itself even when "!/data" re-includes it (open-webui's
        backend/.gitignore); without one, git looks at the path on disk.
        """
        done = run(
            ["git", "-C", str(self.repo), "check-ignore", "-q", "--no-index", path],
            capture_output=True,
            check=False,
        )
        return done.returncode == 0

    # ---- the plan -----------------------------------------------------------------

    def plan(self) -> list[Hit]:
        """Every listed file with its rule and action; refuses an unknown --keep."""
        paths = self.listed()
        unknown = sorted(self.keep - set(paths))
        if unknown:
            raise _Refused(f"--keep names a file J6 does not list: {unknown[0]}")
        rules = self.rules(paths)
        hits = []
        for path in paths:
            if path.startswith(f"{HOME}/"):
                raise _Refused(
                    f"{path} is ignored inside {HOME}/: restore {HOME}/.gitignore"
                )
            if path in self.keep:
                action = "keep"
            elif path.split("/", 1)[0] in QUARANTINE_HOMES:
                action = "home"
            else:
                action = "move"
            source, rule = rules.get(path, ("", "(rule not reported)"))
            hits.append(Hit(path, source, rule, action))
        return hits

    def report(self, hits: list[Hit]) -> None:
        """Print the plan, grouped by rule."""
        for rule, group in self.by_rule(hits).items():
            print(f"  {rule}")
            for hit in group:
                where = {
                    "move": f"-> {HOME}/{hit.path}",
                    "keep": "kept in place (negation)",
                    "home": "stays in its quarantine home (home .gitignore)",
                }[hit.action]
                print(f"    {hit.path}  {where}")

    @staticmethod
    def by_rule(hits: list[Hit]) -> dict[str, list[Hit]]:
        """<hits> grouped by rule, in the order the rules first appear."""
        groups: dict[str, list[Hit]] = {}
        for hit in hits:
            groups.setdefault(hit.rule, []).append(hit)
        return groups

    # ---- the run ------------------------------------------------------------------

    def run(self, apply: bool, breaks: Optional[Path], unreviewed: bool) -> int:
        """Print the plan; with <apply>, fix it in one commit and check again."""
        if not (self.repo / ".git").exists():
            raise _Refused(f"{self.repo} is not the top of a git checkout")
        branch = self.git("branch", "--show-current").strip()
        if not branch:
            raise _Refused("detached HEAD: check out the branch the move belongs on")
        if self.want_branch and branch != self.want_branch:
            raise _Refused(f"on branch '{branch}', not '{self.want_branch}'")
        hits = self.plan()
        if not hits:
            print("J6: no tracked file matches a repo .gitignore rule; nothing to do.")
            return 0
        print(f"J6: {len(hits)} tracked file(s) match a repo .gitignore rule:")
        self.report(hits)
        if not apply:
            print(
                f"DRY RUN: nothing changed. Re-run with --apply (and --breaks FILE or"
                f" --unreviewed) to fix them in one commit on '{branch}'."
            )
            return 1
        if breaks is None and not unreviewed:
            raise _Refused(
                "--apply needs --breaks FILE (what the move breaks) or --unreviewed"
            )
        breaks_text = (
            breaks.read_text(encoding="utf-8").strip()
            if breaks is not None
            else "Not reviewed: nobody has checked what reads these files by path."
        )
        self.require_clean()
        self.apply(hits)
        self.git("commit", "-q", "-m", self.message(hits, breaks_text))
        sha = self.git("rev-parse", "--short=10", "HEAD").strip()
        left = self.listed()
        if left:
            print(
                f"ERROR: committed {sha} on {branch}, but J6 still lists"
                f" {len(left)} file(s), e.g. {left[0]}",
                file=stderr,
            )
            return 2
        print(
            f"fixed {len(hits)} file(s) in one commit, {sha} on {branch}. Not pushed."
        )
        return 0

    def require_clean(self) -> None:
        """Refuse uncommitted changes to tracked files and unmerged paths."""
        if self.git("ls-files", "--unmerged"):
            raise _Refused("unmerged paths; finish the merge first (nothing changed)")
        if self.git("status", "--porcelain", "--untracked-files=no"):
            raise _Refused(
                "uncommitted changes to tracked files; commit or stash first"
                " (nothing changed)"
            )

    def apply(self, hits: list[Hit]) -> None:
        """Move, negate or re-include each hit; stage everything."""
        for hit in hits:
            if hit.action == "move" and (self.repo / HOME / hit.path).exists():
                raise _Refused(f"{HOME}/{hit.path} already exists (nothing changed)")
        # Every negation is worked out before any is written: one written first
        # would un-ignore the shared ancestor and change the answer for the rest.
        negations = [self.negation(hit) for hit in hits if hit.action == "keep"]
        homes: set[str] = set()
        for hit in hits:
            if hit.action == "move":
                homes.add(HOME)
                dest = self.repo / HOME / hit.path
                dest.parent.mkdir(parents=True, exist_ok=True)
                self.git("mv", "--", hit.path, f"{HOME}/{hit.path}")
                self.remove_empty_parents(hit.path)
            elif hit.action == "home":
                homes.add(hit.path.split("/", 1)[0])
        for source, line in negations:
            self.append_line(source, line)
        for home in sorted(homes):
            ignore = self.repo / home / ".gitignore"
            if not ignore.exists():
                ignore.write_text(REINCLUDE, encoding="utf-8", newline="\n")
            self.git("add", "-f", "--", f"{home}/.gitignore")

    def negation(self, hit: Hit) -> tuple[PurePosixPath, str]:
        """The .gitignore to write <hit>'s negation into, and the line.

        git cannot re-include a file whose parent directory is excluded, so the line
        names the highest excluded ancestor when there is one (pytorch's qnnpack
        "deps/" rule and the vendored deps/clog/): that re-includes the directory.
        The line goes into a fork-owned .gitignore in the directory holding what it
        names, a file upstream never edits, so merges do not conflict on it (user,
        2026-12-16). It goes into the existing .gitignore there instead, or into the
        one holding the rule when the new file would itself be ignored (open-webui's
        "/data/*" ignores everything in data/).
        """
        source = PurePosixPath(hit.source)
        if (
            source.name != ".gitignore"
            or source.is_absolute()
            or ".git" in source.parts
        ):
            raise _Refused(f"--keep {hit.path}: its rule is not in a repo .gitignore")
        parts = PurePosixPath(hit.path).parts
        target, slash = PurePosixPath(hit.path), ""
        for depth in range(len(source.parts) - 1, len(parts) - 1):
            ancestor = "/".join(parts[: depth + 1])
            if self.is_ignored(ancestor):
                target, slash = PurePosixPath(ancestor), "/"
                break
        home = target.parent / ".gitignore"
        if not self.is_ignored(home.as_posix()):
            return home, f"!/{target.name}{slash}"
        return source, f"!/{target.relative_to(source.parent)}{slash}"

    def append_line(self, source: PurePosixPath, line: str) -> None:
        """Append <line> to the .gitignore <source> unless it is there; stage it.

        A new file starts with a comment saying why it exists.
        """
        ignore = self.repo / source
        text = ignore.read_text(encoding="utf-8") if ignore.exists() else FORK_IGNORE
        if line in text.splitlines():
            return
        if text and not text.endswith("\n"):
            text += "\n"
        text += f"{line}\n"
        ignore.write_text(text, encoding="utf-8", newline="\n")
        self.git("add", "-f", "--", source.as_posix())

    def remove_empty_parents(self, path: str) -> None:
        """Remove the directories <path> lived in, bottom up, while empty."""
        parent = Path(path).parent
        while parent != Path("."):
            try:
                (self.repo / parent).rmdir()
            except OSError:
                return
            parent = parent.parent

    def message(self, hits: list[Hit], breaks_text: str) -> str:
        """The commit message: the files by rule, and what the move breaks."""
        moved = sum(h.action == "move" for h in hits)
        lines = [
            f"{HOME}: fix {len(hits)} tracked file(s) that match the repo's own"
            " ignore rules",
            "",
            "Tools that honour .gitignore (scanners, linters) skip these files",
            "silently (requirement J6).",
        ]
        if moved:
            lines.append(
                f"{moved} moved unchanged to {HOME}/<same path>, whose .gitignore"
                " re-includes everything (!* and !*/)."
            )
        if any(h.action == "keep" for h in hits):
            lines.append(
                "Kept in place, un-ignored by a negation in the .gitignore of the rule:"
            )
            lines += [f"  {h.path}" for h in hits if h.action == "keep"]
        if any(h.action == "home" for h in hits):
            lines.append("In a quarantine home, which now re-includes everything:")
            lines += [f"  {h.path}" for h in hits if h.action == "home"]
        lines.append("")
        for rule, group in self.by_rule(hits).items():
            lines.append(f"  {rule}")
            lines += [f"    {h.path}" for h in group]
        lines += ["", "What this breaks:", breaks_text, "", "Assisted-by: Claude"]
        return "\n".join(lines) + "\n"


if __name__ == "__main__":
    sys_exit(ignored_tracked.main(sys_argv[1:]))
