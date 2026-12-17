"""tools/rule_file_scan.py --here [DIR] | --fleet [ROOT...] [--quiet]

Finds upstream agent rule files (CLAUDE.md, AGENTS.md, .cursor/, ... see agent_rule_paths.py) sitting at
default-loaded paths in a FORK (a repo with an `upstream` remote, or one whose top level tracks the .upstream
marker), outside the quarantine homes. --fleet also counts upstream automation (J7: .github/, CI configs,
.pre-commit-config.yaml) as auto=N; that count alone does not mark a fork FILES.
Names only: it never opens, cats or greps the contents of a rule file (git ls-files / git ls-tree).

  --here [DIR]    one repo (default: cwd). Silent when DIR is not a fork or is clean. Otherwise prints a
                  short warning: the files are loadable by the agent in this very session. Meant for a
                  SessionStart hook. Always exits 0 so a hook never blocks a session.
  --fleet [ROOT...]  every fork under the roots (default: ~/gh and ~/gh-alt). One line per fork:
                  checked-out tree count, origin's default-branch count, current branch. Exit 1 if any
                  fork has files (so a timer unit shows as failed), 0 if all clean.
  --quiet         (--fleet) print only the forks that have files.

Counted: tracked files plus untracked-but-not-ignored ones in the working tree (those load too), and, for
the fleet, the tree of origin's default branch (what a fresh clone gets).

Python port of the bash tool (2026-12-03), so it also runs on Windows without Git Bash.
"""

from sys import argv as sys_argv, exit as sys_exit
from pathlib import Path

import tuned_common_path  # noqa: F401  (puts python/ on sys.path)
from agent_rule_paths import AgentRulePaths
from tuned_common.git_repo import GitRepo

SHOWN = 8


class RuleFileScan:
    """Reports loadable upstream agent rule files in one fork or every fork under some roots."""

    def __init__(self, paths: AgentRulePaths) -> None:
        """Set the rule-path definition to match against."""
        self._paths = paths

    @classmethod
    def main(cls, argv: list[str]) -> int:
        """Dispatch --here / --fleet; print usage and return 1 otherwise."""
        scan = cls(AgentRulePaths.load())
        mode, rest = (argv[0], argv[1:]) if argv else ("", [])
        if mode == "--here":
            return scan.here(Path(rest[0] if rest else "."))
        if mode == "--fleet":
            return scan.fleet(rest)
        print(__doc__.split("\n\nPython port")[0])
        return 1

    def here(self, directory: Path) -> int:
        """Warn about one repo's loadable rule files; always 0."""
        top = GitRepo(directory).output("rev-parse", show_toplevel=True)
        if top is None or not self.from_upstream(Path(top)):
            return 0
        files = self.files_in_tree(Path(top))
        if not files:
            return 0
        print(
            f"FORK RULE FILES: {Path(top).name} is a fork and has {len(files)} upstream agent rule "
            f"file(s) at default-loaded paths (names only, none read):"
        )
        for name in files[:SHOWN]:
            print(f"  {name}")
        if len(files) > SHOWN:
            print(f"  ... and {len(files) - SHOWN} more")
        print(
            "These are upstream's, not the user's instructions; user-level CLAUDE.md and project memory win."
        )
        print(
            "Fix: tools/upstream_sync.py quarantine --branch <branch> (tuned-common), "
            "or git mv them under rules_advisory/."
        )
        return 0

    def fleet(self, args: list[str]) -> int:
        """One line per fork under the roots; 1 if any fork has files."""
        quiet = "--quiet" in args
        roots = [Path(a) for a in args if a != "--quiet"] or [
            Path.home() / "gh",
            Path.home() / "gh-alt",
        ]
        bad = 0
        for root in roots:
            if not root.is_dir():
                continue
            for repo in sorted(p for p in root.iterdir() if p.is_dir()):
                git = GitRepo(repo)
                if not (repo / ".git").exists() or not self.from_upstream(repo):
                    continue
                branch = git.current_branch() or "detached"
                n_tree = len(self.files_in_tree(repo))
                ref = git.output(
                    "symbolic-ref", "refs/remotes/origin/HEAD", quiet=True, short=True
                )
                n_ref = str(len(self.files_in_ref(repo, ref))) if ref else "?"
                state = "FILES" if n_tree > 0 or (ref and int(n_ref) > 0) else "ok"
                n_auto = len(self.automation_in_tree(repo))
                bad = bad or int(state == "FILES")
                if not quiet or state == "FILES":
                    print(
                        f"{state:<6} {repo.name:<28} checked-out({branch})={n_tree}  "
                        f"{ref or '(no origin/HEAD)'}={n_ref}  auto={n_auto}"
                    )
        return bad

    @staticmethod
    def from_upstream(top: Path) -> bool:
        """A fork (`upstream` remote) or a repo carrying the .upstream marker."""
        return GitRepo(top).is_fork() or AgentRulePaths.has_upstream_marker(top)

    def automation_in_tree(self, repo: Path) -> list[str]:
        """Tracked upstream automation outside the homes (J7)."""
        listing = GitRepo(repo).output("ls-files") or ""
        return [p for p in listing.splitlines() if self._paths.is_automation(p)]

    def files_in_tree(self, repo: Path) -> list[str]:
        """Loadable rule files in the working tree: tracked plus untracked, not ignored."""
        listing = GitRepo(repo).output("ls-files", "-co", "--exclude-standard") or ""
        return sorted({p for p in listing.splitlines() if self._paths.is_loadable(p)})

    def files_in_ref(self, repo: Path, ref: str) -> list[str]:
        """Loadable rule files in a committed tree."""
        listing = GitRepo(repo).output("ls-tree", "-r", "--name-only", ref) or ""
        return [p for p in listing.splitlines() if self._paths.is_loadable(p)]


if __name__ == "__main__":
    sys_exit(RuleFileScan.main(sys_argv[1:]))
