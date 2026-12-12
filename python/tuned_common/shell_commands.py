"""The commands tuned-common.sh delegates to Python, each answering as bash did.

tuned-common.sh is moving onto this package one function group at a time (design
note "tuned-fleet-python-consolidation", end state 3): a ported gpu_tuned_* function
keeps its name, arguments, stdout and exit code, and its body becomes one call to
_gpu_tuned_py, which runs

    python3 -I -c '<load this class>' <package-dir> <command> [args...]

so consumers' scripts and the compliance rows that name the function do not change.
The logic itself is in the typed classes (ReleaseLabel, DateLabel, BuildTarget,
GitRepo); this class only reads bash-style arguments, prints the bash function's
output, and writes its failures as "ERROR: <bash function>: <reason>." on stderr with
exit 1.

Commands (the bash function each serves):

    date-label <version>                    gpu_tuned_date_label
    next-seq <YYYYMMDD>   (labels on stdin)  gpu_tuned_next_seq
    native-tag <variant> <cuda-tag> <label> [<upstream-version>]
                                            gpu_tuned_native_tag
    taken-date-labels [<dir>] [<remote>]     gpu_tuned_taken_date_labels
    allocate-date-label [<dir>] [<remote>]   gpu_tuned_allocate_date_label

Exit status: 0 ok, 1 refused (the bash function's failure), 64 usage.
"""

from collections.abc import Callable
from logging import getLogger
from pathlib import Path
from sys import stderr as sys_stderr
from sys import stdin as sys_stdin
from sys import stdout as sys_stdout
from typing import TextIO

from tuned_common.build_target import BuildTarget
from tuned_common.date_label import DateLabel
from tuned_common.git_repo import GitRepo
from tuned_common.release_label import ReleaseLabel

logger = getLogger(__name__)

USAGE = 64


class _Refused(Exception):
    """A command's failure: its message goes to stderr after the bash function name."""


class ShellCommands:
    """Runs one delegated command with bash-style arguments, printing what bash did."""

    def __init__(self, stdin: TextIO, stdout: TextIO, stderr: TextIO) -> None:
        """Set the streams the command reads and writes."""
        self._stdin = stdin
        self._stdout = stdout
        self._stderr = stderr
        self._commands: dict[str, tuple[str, int, int, Callable[[list[str]], None]]] = {
            "date-label": ("gpu_tuned_date_label", 0, 1, self.date_label),
            "next-seq": ("gpu_tuned_next_seq", 0, 1, self.next_seq),
            "native-tag": ("gpu_tuned_native_tag", 0, 4, self.native_tag),
            "taken-date-labels": (
                "gpu_tuned_taken_date_labels",
                0,
                2,
                self.taken_date_labels,
            ),
            "allocate-date-label": (
                "gpu_tuned_allocate_date_label",
                0,
                2,
                self.allocate_date_label,
            ),
        }

    @classmethod
    def main(cls, argv: list[str]) -> int:
        """Run <command> [args...] on the process's streams; the exit status.

        The streams are bound when this module is imported, which is right for the
        fresh process _gpu_tuned_py starts; tests call run() with their own streams.
        """
        return cls(sys_stdin, sys_stdout, sys_stderr).run(argv)

    def run(self, argv: list[str]) -> int:
        """Dispatch argv[0]; 0 ok, 1 refused, 64 for an unknown command or arity."""
        name, args = (argv[0], argv[1:]) if argv else ("", [])
        if name not in self._commands:
            self._stderr.write(
                f"ERROR: shell_commands: unknown command {name!r}; "
                f"one of {', '.join(self._commands)}.\n"
            )
            return USAGE
        function, low, high, command = self._commands[name]
        if not low <= len(args) <= high:
            self._stderr.write(
                f"ERROR: {function}: takes {low} to {high} arguments, "
                f"got {len(args)}.\n"
            )
            return USAGE
        try:
            command(args)
        except _Refused as refused:
            self._stderr.write(f"ERROR: {function}: {refused}.\n")
            return 1
        return 0

    def date_label(self, args: list[str]) -> None:
        """The <YYYYMMDD>[.<seq>] label a version or tag ends with; nothing if none."""
        label = ReleaseLabel.date_label(args[0] if args else "")
        if label is not None:
            self._print(str(label))

    def next_seq(self, args: list[str]) -> None:
        """The lowest unused sequence for <day>, given the taken labels on stdin."""
        day = args[0] if args else ""
        if not DateLabel.valid_date(day):
            raise _Refused(f"{day!r} is not a valid YYYYMMDD date")
        self._print(str(ReleaseLabel.next_seq(day, self._read_labels(self._stdin))))

    def native_tag(self, args: list[str]) -> None:
        """The release tag of a native build (bash's two refusals, same wording)."""
        variant, cuda_tag, text, version = (args + ["", "", "", ""])[:4]
        try:
            target = BuildTarget(variant, cuda_tag)
            label = DateLabel.parse(text)
        except ValueError:
            raise _Refused(
                f"need <variant> <cuNNN> <YYYYMMDD[.seq]> [<upstream-version>], got "
                f"'{variant}' '{cuda_tag}' '{text}' '{version}'"
            ) from None
        try:
            tag = ReleaseLabel.native_tag(target, label, version or None)
        except ValueError as error:
            raise _Refused(str(error)) from None
        self._print(tag)

    def taken_date_labels(self, args: list[str]) -> None:
        """Every label a tag in <remote> or a local tag carries, sorted, one a line."""
        directory, remote = self._dir_remote(args)
        names = GitRepo(Path(directory)).tag_names(remote)
        if names is None:
            raise _Refused(
                f"cannot read tags from remote '{remote}' in {directory}, so an unused "
                f"sequence cannot be chosen. Check the network, or choose it yourself "
                f"with GPU_TUNED_LABEL_SEQ=<n>"
            )
        for text in sorted(str(label) for label in ReleaseLabel.taken_labels(names)):
            self._print(text)

    def allocate_date_label(self, args: list[str]) -> None:
        """The label for a build of HEAD in <dir>: its date, lowest unused sequence."""
        directory, remote = self._dir_remote(args)
        try:
            label = ReleaseLabel.allocate(GitRepo(Path(directory)), remote)
        except ValueError as error:
            raise _Refused(str(error)) from None
        self._print(str(label))

    def _print(self, text: str) -> None:
        """One line of the command's answer on stdout."""
        self._stdout.write(f"{text}\n")

    @staticmethod
    def _dir_remote(args: list[str]) -> tuple[str, str]:
        """[<dir>] [<remote>], defaulted as bash's ${1:-.} ${2:-origin} (empty too)."""
        directory = args[0] if args and args[0] else "."
        remote = args[1] if len(args) > 1 and args[1] else "origin"
        return directory, remote

    @staticmethod
    def _read_labels(stream: TextIO) -> list[DateLabel]:
        """The labels on <stream>, one a line; a line that is no label matches none."""
        labels = []
        for line in stream.read().splitlines():
            try:
                labels.append(DateLabel.parse(line))
            except ValueError:
                continue
        return labels
