"""Tests for tuned_common.shell_commands, the Python side of the shell delegates.

Each command must answer as its bash function did: the same stdout, exit 0 on success
and 1 on a refusal, nothing on stdout when it refuses, and the error on stderr naming
the bash function. tests/test_common.sh runs the same cases through the bash functions.
"""

from io import StringIO
from pathlib import Path
from subprocess import run as run_process
from typing import Callable

from conftest import GitFixture
from pytest import MonkeyPatch, fixture, mark

from tuned_common.shell_commands import ShellCommands


class _Run:
    """One ShellCommands run on in-memory streams."""

    def __init__(self, argv: list[str], stdin: str = "") -> None:
        """Run argv with <stdin> and keep the exit status and both outputs."""
        out, err = StringIO(), StringIO()
        self.rc = ShellCommands(StringIO(stdin), out, err).run(argv)
        self.out = out.getvalue()
        self.err = err.getvalue()


RunFn = Callable[..., _Run]


@fixture
def run() -> RunFn:
    """Runs one command: run(<argv...>, stdin=...)."""
    return lambda *argv, stdin="": _Run(list(argv), stdin)


@fixture
def tagged(tmp_path: Path, monkeypatch: MonkeyPatch) -> Path:
    """A repo whose HEAD is dated 2026-10-11 UTC, pushed to a bare origin, as cwd.

    The commit is 23:30 on the 10th at -07:00, so only the UTC reading gives the 11th.
    """
    origin = GitFixture.init(tmp_path / "origin.git", bare=True)
    work = GitFixture.init(tmp_path / "w")
    GitFixture.commit(work, "2026-10-10T23:30:00-0700")
    run_process(
        ["git", "-C", str(work), "remote", "add", "origin", str(origin)], check=True
    )
    monkeypatch.chdir(work)
    monkeypatch.delenv("GPU_TUNED_LABEL_SEQ", raising=False)
    return work


def _tag(work: Path, name: str, push: bool = True) -> None:
    """Tag HEAD in <work>, and push the tag to origin unless told not to."""
    run_process(["git", "-C", str(work), "tag", name], check=True)
    if push:
        run_process(
            ["git", "-C", str(work), "push", "-q", "origin", name],
            check=True,
            capture_output=True,
        )


@mark.parametrize(
    "version,label",
    [
        ("0.7.0+gb10.cu134.20261010.12", "20261010.12\n"),
        ("0.7.0+gb10.cu134.20261010.0", "20261010\n"),
        ("v1.0.0-20261114.2-rtx50-win-cu134", "20261114.2\n"),
        ("v1.0.1-dev.12431+20261116.1.gb10.cu134", "20261116.1\n"),
    ],
)
def test_date_label_prints_label_of_version_or_tag(
    run: RunFn, version: str, label: str
) -> None:
    """Wheel versions and every native tag form; sequence 0 reads as the bare date."""
    result = run("date-label", version)
    assert (result.rc, result.out, result.err) == (0, label, "")


@mark.parametrize(
    "version", ["0.7.0+gb10.cu134.tuning.62", "0.7.0+gb10.cu134.20260230", "v2.32.6-1"]
)
def test_date_label_prints_nothing_and_succeeds_without_label(
    run: RunFn, version: str
) -> None:
    """No label is not a failure: callers run under pipefail."""
    result = run("date-label", version)
    assert (result.rc, result.out, result.err) == (0, "", "")


def test_next_seq_skips_taken_and_lines_that_are_no_label(run: RunFn) -> None:
    """Lowest unused; .0, zero-padded, other-date and prefix lines take nothing."""
    taken = "20261011\n20261011.2\n20261011.0\n20261011.01\n202610111\n20261012.1\n"
    result = run("next-seq", "20261011", stdin=taken)
    assert (result.rc, result.out) == (0, "1\n")


def test_next_seq_bad_date_is_refused_naming_bash_function(run: RunFn) -> None:
    """An impossible date: rc 1, nothing on stdout, bash's message."""
    result = run("next-seq", "20261301")
    assert (result.rc, result.out) == (1, "")
    assert result.err == (
        "ERROR: gpu_tuned_next_seq: '20261301' is not a valid YYYYMMDD date.\n"
    )


@mark.parametrize(
    "args,tag",
    [
        (["gb10", "cu134", "20261011", ""], "v0.20261011.0-gb10-cu134\n"),
        (["gb10", "cu134", "20261011.2", ""], "v0.20261011.2-gb10-cu134\n"),
        (
            ["rtx50-win", "cu135", "20261114.3", "2.32.6"],
            "v2.32.6-20261114.3-rtx50-win-cu135\n",
        ),
    ],
)
def test_native_tag_writes_v0_and_versioned_forms(
    run: RunFn, args: list[str], tag: str
) -> None:
    """The sequence is always written; a hyphenated variant keeps its hyphen."""
    result = run("native-tag", *args)
    assert (result.rc, result.out, result.err) == (0, tag, "")


@mark.parametrize(
    "args",
    [
        ["gb10", "cu134", "20261011.0", ""],
        ["gb10", "134", "20261011", ""],
        ["rtx50--win", "cu134", "20261105", ""],
        ["gb10", "cu134", "20261301", ""],
    ],
)
def test_native_tag_bad_target_or_label_is_refused(run: RunFn, args: list[str]) -> None:
    """Bash's one message for a bad variant, cuda tag or label; nothing on stdout."""
    result = run("native-tag", *args)
    assert (result.rc, result.out) == (1, "")
    assert result.err.startswith("ERROR: gpu_tuned_native_tag: need <variant> <cuNNN>")


@mark.parametrize("version", ["1.0.0-dev", "1.01.0", "0"])
def test_native_tag_bad_upstream_version_is_refused(run: RunFn, version: str) -> None:
    """A malformed version, or 0 alone, is refused with the upstream-version message."""
    result = run("native-tag", "gb10", "cu134", "20261114", version)
    assert (result.rc, result.out) == (1, "")
    assert result.err.startswith("ERROR: gpu_tuned_native_tag: upstream version")


def test_taken_date_labels_lists_remote_and_local_tags_sorted(
    run: RunFn, tagged: Path
) -> None:
    """Remote tags count after the local one is gone, local-only ones count too."""
    _tag(tagged, "v0.29.1rc1.dev441+gabc.gb10.cu134.20261011")
    run_process(
        ["git", "tag", "-d", "v0.29.1rc1.dev441+gabc.gb10.cu134.20261011"],
        check=True,
        capture_output=True,
    )
    _tag(tagged, "v9+gb10.cu134.20261011.2", push=False)
    _tag(tagged, "v0.20261010.3-gb10-cu134")
    _tag(tagged, "v0.7.0+gb10.cu134.tuning.62")
    result = run("taken-date-labels")
    assert (result.rc, result.err) == (0, "")
    assert result.out == "20261010.3\n20261011\n20261011.2\n"


def test_taken_date_labels_unreadable_remote_is_refused(
    run: RunFn, tagged: Path
) -> None:
    """Never a fallback to local tags: rc 1, nothing on stdout, the override named."""
    result = run("taken-date-labels", ".", "nowhere")
    assert (result.rc, result.out) == (1, "")
    assert "cannot read tags from remote 'nowhere'" in result.err
    assert "GPU_TUNED_LABEL_SEQ" in result.err


def test_allocate_date_label_first_build_is_bare_utc_date(
    run: RunFn, tagged: Path
) -> None:
    """No tags yet: the UTC commit day, sequence 0, written bare."""
    result = run("allocate-date-label")
    assert (result.rc, result.out, result.err) == (0, "20261011\n", "")


def test_allocate_date_label_takes_lowest_unused_sequence(
    run: RunFn, tagged: Path
) -> None:
    """Published .0 and .1 for the day: the next build is .2; other days are ignored."""
    _tag(tagged, "v0.29.1rc1.dev441+gabc.gb10.cu134.20261011")
    _tag(tagged, "v0.29.1rc1.dev442+gdef.gb10.cu134.20261011.1")
    _tag(tagged, "v0.29+gb10.cu134.20261010")
    result = run("allocate-date-label", "", "")
    assert (result.rc, result.out) == (0, "20261011.2\n")


def test_allocate_date_label_unreadable_remote_is_refused(
    run: RunFn, tagged: Path
) -> None:
    """An unreachable remote is a loud refusal naming the override, never a guess."""
    result = run("allocate-date-label", ".", "nowhere")
    assert (result.rc, result.out) == (1, "")
    assert result.err.startswith("ERROR: gpu_tuned_allocate_date_label: cannot read")
    assert "GPU_TUNED_LABEL_SEQ" in result.err


def test_allocate_date_label_override_works_offline(
    run: RunFn, tagged: Path, monkeypatch: MonkeyPatch
) -> None:
    """GPU_TUNED_LABEL_SEQ skips the remote lookup; 0 is the bare date."""
    monkeypatch.setenv("GPU_TUNED_LABEL_SEQ", "3")
    assert run("allocate-date-label", ".", "nowhere").out == "20261011.3\n"
    monkeypatch.setenv("GPU_TUNED_LABEL_SEQ", "0")
    assert run("allocate-date-label", ".", "nowhere").out == "20261011\n"


def test_allocate_date_label_non_canonical_override_is_refused(
    run: RunFn, tagged: Path, monkeypatch: MonkeyPatch
) -> None:
    """A zero-padded override is refused, not normalized."""
    monkeypatch.setenv("GPU_TUNED_LABEL_SEQ", "01")
    result = run("allocate-date-label")
    assert (result.rc, result.out) == (1, "")
    assert "canonical integer" in result.err


def test_allocate_date_label_outside_a_repo_is_refused(
    run: RunFn, tmp_path: Path
) -> None:
    """No HEAD to date: rc 1 and nothing on stdout."""
    result = run("allocate-date-label", str(tmp_path))
    assert (result.rc, result.out) == (1, "")
    assert "HEAD commit date" in result.err


def test_run_unknown_command_is_usage_error(run: RunFn) -> None:
    """An unknown command exits 64 and lists the commands."""
    result = run("no-such-command")
    assert (result.rc, result.out) == (64, "")
    assert "allocate-date-label" in result.err


def test_run_too_many_arguments_is_usage_error(run: RunFn) -> None:
    """Arity is checked before any work: date-label takes at most one argument."""
    result = run("date-label", "a", "b")
    assert (result.rc, result.out) == (64, "")
    assert "gpu_tuned_date_label" in result.err
