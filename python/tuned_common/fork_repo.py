"""A fork checkout: its git repo, its GitHub remotes, and the checks both fork tools make.

upstream-sync.sh and migrate-fork-to-current.sh each found upstream's default branch,
checked that GitHub's parent of the fork is the `upstream` remote, and located the dotfiles
quarantine tool, in identical bash. ForkRepo holds that once for their Python ports.
"""

import logging
import os
import sys
from pathlib import Path
from subprocess import run
from typing import Optional

from tuned_common.gh_cli import GhCli
from tuned_common.git_repo import GitRepo
from tuned_common.github_remote import GitHubRemote

logger = logging.getLogger(__name__)

# dotfiles' implementation, run directly: the .sh beside it is a Linux-only shim.
QUARANTINE_TOOL = Path("common") / "quarantine_instructions.py"
_PARENT_JQ = '(.parent.id // empty | tostring) + " " + (.parent.full_name // "")'


class ForkRepo:
    """A checkout with an `upstream` remote and a github.com `origin` (docs/UPSTREAM_SYNC.md)."""

    def __init__(self, path: Path, gh: Optional[GhCli] = None) -> None:
        """Wrap the checkout at <path>; gh defaults to the real CLI (tests pass a stub)."""
        self.git = GitRepo(path)
        self.gh = gh or GhCli()

    def remote(self, name: str) -> Optional[GitHubRemote]:
        """The github.com repo remote <name> points at; None if missing or elsewhere."""
        url = self.git.output("remote", "get-url", name)
        return None if url is None else GitHubRemote.parse(url)

    def upstream_default_branch(self) -> Optional[str]:
        """upstream's default branch (main, master), from git; None if unknown."""
        return self.git.remote_default_branch("upstream")

    def parent_mismatch(self) -> Optional[str]:
        """Why GitHub's parent of origin is not the upstream remote; None when it is.

        Repository IDs are compared, not names: they survive renames and transfers
        (rapidsai/cuvs is now NVIDIA/cuvs, and GitHub lists the parent by the new name).
        Any gh failure is a mismatch, so a caller never syncs from an unchecked parent.
        """
        origin, upstream = self.remote("origin"), self.remote("upstream")
        if origin is None or upstream is None:
            return "origin and upstream must both be github.com remotes"
        parent = self.gh.api(f"repos/{origin.slug}", jq=_PARENT_JQ) or ""
        parent_id, _, parent_name = parent.partition(" ")
        upstream_id = self.gh.api(f"repos/{upstream.slug}", jq=".id | tostring") or ""
        if parent_id and upstream_id and parent_id == upstream_id:
            return None
        return (
            f"GitHub says {origin.slug}'s parent is '{parent_name}' "
            f"(id {parent_id or 'unknown'}), but the upstream remote {upstream.slug} "
            f"is id {upstream_id or 'unknown'}"
        )

    @staticmethod
    def quarantine_tool(dotfiles_dir: Optional[str] = None) -> Optional[Path]:
        """dotfiles' quarantine_instructions.py under <dotfiles_dir> or $DOTFILES_DIR."""
        root = (
            dotfiles_dir if dotfiles_dir is not None else os.environ.get("DOTFILES_DIR")
        )
        if not root:
            return None
        tool = Path(root) / QUARANTINE_TOOL
        return tool if tool.is_file() else None

    def quarantine(self, tool: Path, *args: str) -> int:
        """Run the quarantine tool on this checkout with <args>; its exit code."""
        cmd = [sys.executable, str(tool), *args, str(self.git.path)]
        logger.debug("running %s", " ".join(cmd))
        return run(cmd, check=False).returncode
