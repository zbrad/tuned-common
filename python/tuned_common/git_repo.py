"""Git queries for one repository, shared by the tuned_common modules and tools.

Every git call in the package goes through GitRepo, so the tools ported from bash
(upstream-sync, sync-common, tuned_compliance) reuse one runner instead of each
growing its own subprocess wrapper.
"""

import logging
import os
from pathlib import Path
from subprocess import run
from typing import Optional

logger = logging.getLogger(__name__)


class GitRepo:
    """A git working tree (or worktree) addressed by path; every call is git -C <path>."""

    def __init__(self, path: Path) -> None:
        """Remember the repository path; nothing is run until a query is made."""
        self.path = Path(path)

    def output(self, *args: str, env: Optional[dict[str, str]] = None) -> Optional[str]:
        """Run git with <args>; its stripped stdout, or None when git fails.

        Args:
            *args: the git arguments after -C <path>.
            env: extra environment variables for this call only.
        """
        full_env = dict(os.environ, **env) if env else None
        result = run(
            ["git", "-C", str(self.path), *args],
            capture_output=True,
            text=True,
            env=full_env,
            check=False,
        )
        if result.returncode != 0:
            logger.debug(
                "git %s failed (%d): %s",
                " ".join(args),
                result.returncode,
                result.stderr,
            )
            return None
        return result.stdout.strip()

    def head_date(self) -> Optional[str]:
        """The UTC committer date of HEAD as YYYYMMDD (not the wall clock), or None."""
        return self.output(
            "log",
            "-1",
            "--format=%cd",
            "--date=format-local:%Y%m%d",
            "HEAD",
            env={"TZ": "UTC"},
        )

    def tag_names(self, remote: str = "origin") -> Optional[set[str]]:
        """Every tag name in <remote> and locally, or None when the remote cannot be read.

        Peeled entries (<tag>^{}) are folded into their tag. None rather than local tags
        only, so a caller never mistakes an unreachable remote for one without tags.
        """
        remote_out = self.output("ls-remote", "--tags", remote)
        if remote_out is None:
            return None
        local_out = self.output("tag", "--list")
        if local_out is None:
            return None
        names = {
            fields[1].removeprefix("refs/tags/").removesuffix("^{}")
            for fields in (line.split() for line in remote_out.splitlines())
            if len(fields) == 2
        }
        names.update(local_out.split())
        return names
