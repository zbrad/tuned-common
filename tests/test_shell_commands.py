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


@fixture
def toolkits(tmp_path: Path) -> Path:
    """A data dir with toolkits cu133 and cu1310, and a gb10 override of cu133."""
    data = tmp_path / "data"
    (data / "toolkits").mkdir(parents=True)
    (data / "toolkits" / "cu133.env").write_text(
        'TOOLKIT_ID="cu133"\nTOOLKIT_CUDA_VER="13.3"\n'
        'TOOLKIT_CUDA_HOME="/opt/cuda 13.3"\nTOOLKIT_NVCC_RELEASE="13.3"\n'
        'TOOLKIT_NCCL_VERSION="none"\n',
        encoding="utf-8",
    )
    (data / "toolkits" / "cu1310.env").write_text(
        '# a comment\nTOOLKIT_ID="cu1310"\nTOOLKIT_CUDA_VER="13.10"\n'
        'TOOLKIT_CUDA_HOME="/y"\nTOOLKIT_NVCC_RELEASE="13.10"\n',
        encoding="utf-8",
    )
    (data / "toolkits" / "gb10-cu133.env").write_text(
        'TOOLKIT_NVCC_RELEASE="98.0"\n', encoding="utf-8"
    )
    return data


def test_toolkit_list_prints_each_toolkit_sorted_without_overrides(
    run: RunFn, toolkits: Path
) -> None:
    """Id, CUDA version and home, tab-separated; gb10-cu133.env is not a toolkit."""
    result = run("toolkit-list", str(toolkits))
    assert (result.rc, result.err) == (0, "")
    assert result.out == "cu1310\t13.10\t/y\ncu133\t13.3\t/opt/cuda 13.3\n"


def test_toolkit_list_unreadable_file_lists_its_id_with_question_mark(
    run: RunFn, toolkits: Path
) -> None:
    """A file that is not plain KEY="value" still lists, so the listing is complete."""
    (toolkits / "toolkits" / "cu999.env").write_text("export X=1\n", encoding="utf-8")
    assert "cu999\t?\t\n" in run("toolkit-list", str(toolkits)).out


def test_toolkit_list_no_toolkits_prints_nothing(run: RunFn, tmp_path: Path) -> None:
    """An empty or missing toolkits dir lists nothing and succeeds."""
    result = run("toolkit-list", str(tmp_path))
    assert (result.rc, result.out) == (0, "")


def test_toolkit_env_prints_shell_quoted_keys_with_override_on_top(
    run: RunFn, toolkits: Path
) -> None:
    """Each key once, the variant file's value winning, quoted so eval keeps spaces."""
    result = run("toolkit-env", str(toolkits), "gb10", "cu133")
    assert (result.rc, result.err) == (0, "")
    assert result.out.splitlines() == [
        "TOOLKIT_ID=cu133",
        "TOOLKIT_CUDA_VER=13.3",
        "TOOLKIT_CUDA_HOME='/opt/cuda 13.3'",
        "TOOLKIT_NVCC_RELEASE=98.0",
        "TOOLKIT_NCCL_VERSION=none",
    ]


def test_toolkit_env_other_variant_gets_base_file(run: RunFn, toolkits: Path) -> None:
    """The gb10 override does not apply to rtx40."""
    result = run("toolkit-env", str(toolkits), "rtx40", "cu133")
    assert "TOOLKIT_NVCC_RELEASE=13.3\n" in result.out


def test_toolkit_env_unknown_id_is_refused_listing_available(
    run: RunFn, toolkits: Path
) -> None:
    """Bash's two lines, without a full stop; nothing on stdout."""
    result = run("toolkit-env", str(toolkits), "gb10", "cu000")
    assert (result.rc, result.out) == (1, "")
    assert result.err == (
        f"ERROR: gpu_tuned_load_toolkit: no toolkit file "
        f"{toolkits / 'toolkits' / 'cu000.env'}\n"
        f"       available toolkits: cu1310 cu133\n"
    )


def test_toolkit_env_missing_key_is_refused(run: RunFn, toolkits: Path) -> None:
    """A required key unset is named, and nothing is printed for eval."""
    (toolkits / "toolkits" / "cu140.env").write_text(
        'TOOLKIT_ID="cu140"\nTOOLKIT_CUDA_VER="14.0"\n', encoding="utf-8"
    )
    result = run("toolkit-env", str(toolkits), "gb10", "cu140")
    assert (result.rc, result.out) == (1, "")
    assert "does not set TOOLKIT_CUDA_HOME" in result.err


def test_toolkit_env_wrong_toolkit_id_is_refused(run: RunFn, toolkits: Path) -> None:
    """A file whose TOOLKIT_ID disagrees with its name."""
    (toolkits / "toolkits" / "cu112.env").write_text(
        'TOOLKIT_ID="cu111"\nTOOLKIT_CUDA_VER="1.1"\nTOOLKIT_CUDA_HOME="/x"\n'
        'TOOLKIT_NVCC_RELEASE="1.1"\n',
        encoding="utf-8",
    )
    result = run("toolkit-env", str(toolkits), "gb10", "cu112")
    assert (result.rc, result.out) == (1, "")
    assert "sets TOOLKIT_ID=cu111, expected cu112" in result.err


@mark.parametrize(
    "line",
    [
        'TOOLKIT_CUDA_HOME="$(touch /tmp/owned)"',
        "TOOLKIT_CUDA_HOME=`id`",
        'export TOOLKIT_CUDA_HOME="/x"',
        'TOOLKIT_CUDA_HOME="/x"; id',
    ],
)
def test_toolkit_env_shell_code_in_file_is_refused_before_eval(
    run: RunFn, toolkits: Path, line: str
) -> None:
    """The files used to be sourced; now anything but KEY="value" is refused."""
    (toolkits / "toolkits" / "gb10-cu133.env").write_text(f"{line}\n", encoding="utf-8")
    result = run("toolkit-env", str(toolkits), "gb10", "cu133")
    assert (result.rc, result.out) == (1, "")
    assert "not a plain KEY=" in result.err


def test_jobs_prints_largest_prime_below_nproc_minus_two(
    run: RunFn, monkeypatch: MonkeyPatch
) -> None:
    """GPU_TUNED_NPROC=20 gives 17, as gpu_tuned_jobs did."""
    monkeypatch.setenv("GPU_TUNED_NPROC", "20")
    result = run("jobs")
    assert (result.rc, result.out, result.err) == (0, "17\n", "")


def test_jobs_bad_override_is_refused(run: RunFn, monkeypatch: MonkeyPatch) -> None:
    """A non-integer GPU_TUNED_NPROC: rc 1, nothing on stdout."""
    monkeypatch.setenv("GPU_TUNED_NPROC", "abc")
    result = run("jobs")
    assert (result.rc, result.out) == (1, "")
    assert result.err.startswith("ERROR: gpu_tuned_jobs: GPU_TUNED_NPROC=")


@fixture
def arm_linux(monkeypatch: MonkeyPatch) -> None:
    """This host is aarch64 Linux, whatever it really is."""
    monkeypatch.setattr(
        "tuned_common.host_platform.HostPlatform.machine", lambda: "aarch64"
    )
    monkeypatch.setattr(
        "tuned_common.host_platform.HostPlatform.os_name", lambda: "linux"
    )
    monkeypatch.setattr("tuned_common.shell_commands.system", lambda: "Linux")


def test_assert_platform_matching_host_is_silent(run: RunFn, arm_linux: None) -> None:
    """The host's own uname -m passes with no output."""
    result = run("assert-platform", "aarch64", "gb10")
    assert (result.rc, result.out, result.err) == (0, "", "")


def test_assert_platform_other_platform_is_refused(run: RunFn, arm_linux: None) -> None:
    """Bash's message, naming expected and actual."""
    result = run("assert-platform", "x86_64", "rtx40")
    assert (result.rc, result.out) == (1, "")
    assert result.err == (
        "ERROR: gpu_tuned_assert_platform: expected platform 'x86_64' for variant "
        "'rtx40', but uname -m reports 'aarch64'.\n"
    )


def test_assert_platform_without_variant_says_unset(
    run: RunFn, arm_linux: None
) -> None:
    """No variant label reads as <unset>, as in bash."""
    assert "variant '<unset>'" in run("assert-platform", "x86_64").err


def test_assert_host_os_matching_host_is_silent(run: RunFn, arm_linux: None) -> None:
    """linux on Linux passes with no output."""
    result = run("assert-host-os", "linux", "gb10")
    assert (result.rc, result.out, result.err) == (0, "", "")


def test_assert_host_os_windows_variant_is_refused_naming_powershell(
    run: RunFn, arm_linux: None
) -> None:
    """A windows variant on Linux: both of bash's lines, the loader named."""
    result = run("assert-host-os", "windows", "rtx50-win")
    assert (result.rc, result.out) == (1, "")
    assert result.err == (
        "ERROR: gpu_tuned_assert_host_os: variant 'rtx50-win' declares "
        "GPU_TUNED_HOST_OS='windows', but this host is 'linux' (uname -s: Linux).\n"
        "       A windows variant is built through windows/tuned-common.ps1, not these "
        "bash scripts. Building it here would emit an ELF labelled as Windows.\n"
    )


def test_assert_host_os_other_os_is_refused_without_windows_note(
    run: RunFn, arm_linux: None
) -> None:
    """Only a windows variant gets the PowerShell line."""
    result = run("assert-host-os", "darwin", "x")
    assert result.rc == 1
    assert "tuned-common.ps1" not in result.err


def test_release_gates_unknown_key_exits_2(run: RunFn) -> None:
    """An unknown key is refused with rc 2, as bash's gpu_tuned_release_gates did."""
    done = run("release-gates", "", "colour=blue")
    assert done.rc == 2 and done.out == ""
    assert done.err == "ERROR: gpu_tuned_release_gates: unknown key 'colour'\n"


def test_release_gates_failures_go_to_stderr(run: RunFn, tmp_path: Path) -> None:
    """ok lines on stdout, FAIL lines on stderr, rc 1 when any gate fails."""
    done = run("release-gates", "", "tag=v1-gb10-cu134", f"notes={tmp_path}/n.md")
    assert done.rc == 1
    assert "  FAIL: tag v1-gb10-cu134 carries no date label\n" in done.err
    assert "FAIL" not in done.out


def test_release_ready_missing_notes_is_refused(run: RunFn, tmp_path: Path) -> None:
    """A notes file that does not exist: the bash function's error, no marker."""
    marker = tmp_path / "READY"
    done = run("release-ready", "", str(marker), "r", "t", "ti", "/no/notes", "/x")
    assert done.rc == 1 and done.out == "" and not marker.exists()
    assert done.err.startswith("ERROR: gpu_tuned_release_ready: ")
