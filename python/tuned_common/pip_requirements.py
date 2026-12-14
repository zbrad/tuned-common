"""A venv's pytest against the fleet's pytest limit (H13), for tuned-common.sh.

Port of gpu_tuned_check_pytest (2026-12-14), with its lines and order. The interpreter
is the one the caller names, never this process's: the question is what that venv
imports. The spec check is spec_check.py fed on stdin to that interpreter, as
gpu_tuned_spec_allows feeds it, so the answer is that venv's pip's; its output reaches
the caller's streams as it prints it.
"""

from collections.abc import Callable
from logging import getLogger
from pathlib import Path
from subprocess import DEVNULL, PIPE
from subprocess import run as run_process
from typing import Optional

logger = getLogger(__name__)

Say = Callable[[bool, str], None]

_VERSION_OF = "from importlib.metadata import version; print(version({!r}))"
_SPEC_CHECK = Path(__file__).with_name("spec_check.py")


class PipRequirements:
    """The pytest checks a build runs in its venv, through that venv's python."""

    def __init__(self, python: str, pytest_spec: str, say: Say) -> None:
        """Check through <python>, against <pytest_spec>; lines go to say(on_stdout, text)."""
        self.python = python
        self.pytest_spec = pytest_spec
        self.say = say

    def check_pytest(self) -> bool:
        """The pytest that python imports satisfies the spec; prints the version.

        No pytest (or a python that does not run) is a failure, as is a version the
        spec does not allow or a spec that cannot be read (spec_check rc 2).
        """
        have = self.installed_version("pytest")
        if have is None:
            self.say(
                False,
                f"ERROR: {self.python} has no pytest installed (wanted "
                f"{self.pytest_spec}).",
            )
            return False
        if self.allows(have) != 0:
            self.say(
                False,
                f"ERROR: {self.python} has pytest {have}, outside {self.pytest_spec} "
                "(GPU_TUNED_PYTEST_SPEC).",
            )
            return False
        self.say(True, f"pytest {have} ({self.pytest_spec})")
        return True

    def installed_version(self, dist: str) -> Optional[str]:
        """The version of <dist> that python's importlib.metadata reads; None if it fails.

        Its stderr is dropped and trailing newlines stripped, as bash's
        `$(... 2>/dev/null)` did. An empty answer is None too: bash passed it on to
        gpu_tuned_spec_allows, whose `${3:?}` then ended the calling shell (rc 127).
        """
        argv = [self.python, "-c", _VERSION_OF.format(dist)]
        try:
            done = run_process(argv, stdout=PIPE, stderr=DEVNULL, check=False)
        except OSError as error:
            logger.debug("%s could not be started: %s", self.python, error)
            return None
        version = done.stdout.decode(errors="surrogateescape").rstrip("\n")
        return version if done.returncode == 0 and version else None

    def allows(self, version: str) -> int:
        """spec_check's rc for <version>: 0 allowed, 1 not, 2 unreadable spec.

        Run by python on the inherited streams; 127 when it cannot be started, as a
        shell gives for a missing command.
        """
        argv = [self.python, "-W", "ignore", "-", self.pytest_spec, version]
        try:
            with _SPEC_CHECK.open("rb") as script:
                return run_process(argv, stdin=script, check=False).returncode
        except OSError as error:
            logger.error("%s could not be started: %s", self.python, error)
            return 127
