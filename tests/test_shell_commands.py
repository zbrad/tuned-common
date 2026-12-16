"""Tests for tuned_common.shell_commands, the Python side of the shell delegates.

Each command must answer as its bash function did: the same stdout, exit 0 on success
and 1 on a refusal, nothing on stdout when it refuses, and the error on stderr naming
the bash function. tests/test_common.sh runs the same cases through the bash functions.
"""

from datetime import UTC, datetime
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
    monkeypatch.delenv("GPU_TUNED_LABEL", raising=False)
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
    """Never a fallback to local tags: rc 1, nothing on stdout."""
    result = run("taken-date-labels", ".", "nowhere")
    assert (result.rc, result.out) == (1, "")
    assert "cannot read tags from remote 'nowhere'" in result.err


def test_allocate_date_label_is_the_utc_clock_stamp(run: RunFn, tagged: Path) -> None:
    """The label is the UTC minute of the call, 12 digits, whatever HEAD's date is."""
    before = datetime.now(UTC).strftime("%Y%m%d%H%M")
    result = run("allocate-date-label")
    after = datetime.now(UTC).strftime("%Y%m%d%H%M")
    assert (result.rc, result.err) == (0, "")
    assert before <= result.out.strip() <= after
    assert len(result.out.strip()) == 12


def test_allocate_date_label_reads_no_tags_and_no_remote(
    run: RunFn, tagged: Path
) -> None:
    """Published labels and an unreachable remote change nothing: no lookup is made."""
    _tag(tagged, "v0.29.1rc1.dev441+gabc.gb10.cu134.20261011")
    result = run("allocate-date-label", ".", "nowhere")
    assert result.rc == 0
    assert len(result.out.strip()) == 12


def test_allocate_date_label_override_gives_the_label(
    run: RunFn, tagged: Path, monkeypatch: MonkeyPatch
) -> None:
    """GPU_TUNED_LABEL=<stamp> is printed as given."""
    monkeypatch.setenv("GPU_TUNED_LABEL", "202612152045")
    assert run("allocate-date-label").out == "202612152045\n"


@mark.parametrize("label", ["20261215.1", "20261215", "202612152460", "02612152045"])
def test_allocate_date_label_override_not_a_stamp_is_refused(
    run: RunFn, tagged: Path, monkeypatch: MonkeyPatch, label: str
) -> None:
    """The older form is read, never written; a bad time is refused, not normalized."""
    monkeypatch.setenv("GPU_TUNED_LABEL", label)
    result = run("allocate-date-label")
    assert (result.rc, result.out) == (1, "")
    assert "<YYYYMMDDhhmm>" in result.err


def test_allocate_date_label_retired_sequence_override_is_refused(
    run: RunFn, tagged: Path, monkeypatch: MonkeyPatch
) -> None:
    """GPU_TUNED_LABEL_SEQ fails loudly and names its replacement, even at 0."""
    monkeypatch.setenv("GPU_TUNED_LABEL_SEQ", "0")
    result = run("allocate-date-label")
    assert (result.rc, result.out) == (1, "")
    assert "GPU_TUNED_LABEL=" in result.err


def test_allocate_date_label_needs_no_repo(run: RunFn, tmp_path: Path) -> None:
    """The clock needs no HEAD: a directory outside any repo still gets a label."""
    result = run("allocate-date-label", str(tmp_path))
    assert result.rc == 0
    assert len(result.out.strip()) == 12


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


@fixture
def cuda_home(tmp_path: Path, monkeypatch: MonkeyPatch) -> Path:
    """A toolkit home whose nvcc says release 99.9, and dpkg-query saying 1.0-1."""
    home = tmp_path / "cuda-99.9"
    (home / "bin").mkdir(parents=True)
    nvcc = home / "bin" / "nvcc"
    nvcc.write_text(
        '#!/bin/sh\necho "Cuda compilation tools, release 99.9, V99.9.1"\n',
        encoding="utf-8",
    )
    nvcc.chmod(0o755)
    stubs = tmp_path / "stubs"
    stubs.mkdir()
    dpkg = stubs / "dpkg-query"
    dpkg.write_text('#!/bin/sh\nprintf "${FAKE_NCCL-1.0-1}"\n', encoding="utf-8")
    dpkg.chmod(0o755)
    monkeypatch.setenv("PATH", f"{stubs}:/usr/bin:/bin")
    return home


def test_verify_toolkit_matching_nvcc_and_nccl_prints_the_ok_line(
    run: RunFn, cuda_home: Path
) -> None:
    """The OK line, alone, on stdout."""
    result = run(
        "verify-toolkit", "cu999", str(cuda_home), str(cuda_home), "99.9", "1.0-1"
    )
    assert (result.rc, result.err) == (0, "")
    assert (
        result.out == f"OK: toolkit cu999: nvcc 99.9 at {cuda_home}, libnccl2 1.0-1\n"
    )


def test_verify_toolkit_nccl_none_says_there_is_no_system_nccl(
    run: RunFn, cuda_home: Path
) -> None:
    """TOOLKIT_NCCL_VERSION=none skips dpkg and says so."""
    result = run(
        "verify-toolkit", "cu999", str(cuda_home), str(cuda_home), "99.9", "none"
    )
    assert result.rc == 0
    assert result.out.endswith(
        ", no system NCCL (a pinned zbrad/nccl release is the only NCCL)\n"
    )


def test_verify_toolkit_no_toolkit_loaded_is_refused(run: RunFn) -> None:
    """An empty TOOLKIT_ID: nothing was loaded."""
    result = run("verify-toolkit", "", "", "", "", "")
    assert (result.rc, result.out) == (1, "")
    assert result.err == (
        "ERROR: gpu_tuned_verify_toolkit: no toolkit loaded "
        "(call gpu_tuned_load_toolkit first).\n"
    )


def test_verify_toolkit_other_cuda_home_is_refused(run: RunFn, cuda_home: Path) -> None:
    """CUDA_HOME must be the toolkit's own."""
    result = run("verify-toolkit", "cu999", "/elsewhere", str(cuda_home), "99.9", "")
    assert result.rc == 1
    assert f"CUDA_HOME is '/elsewhere', expected {cuda_home}." in result.err


def test_verify_toolkit_release_mismatch_names_both(
    run: RunFn, cuda_home: Path
) -> None:
    """nvcc's release against the declared one, quoted as bash did."""
    result = run("verify-toolkit", "cu999", str(cuda_home), str(cuda_home), "98.0", "")
    assert (result.rc, result.out) == (1, "")
    assert "reports release '99.9', toolkit cu999 declares 98.0.\n" in result.err


def test_verify_toolkit_nvcc_that_cannot_run_reports_no_release(
    run: RunFn, cuda_home: Path
) -> None:
    """An nvcc whose interpreter is missing reads as release '' (bash's || true)."""
    (cuda_home / "bin" / "nvcc").write_text("#!/nonexistent/sh\n", encoding="utf-8")
    result = run("verify-toolkit", "cu999", str(cuda_home), str(cuda_home), "99.9", "")
    assert result.rc == 1
    assert "reports release '', toolkit cu999 declares 99.9." in result.err


def test_verify_toolkit_missing_nvcc_is_not_installed(
    run: RunFn, tmp_path: Path
) -> None:
    """No nvcc under the home: the toolkit is not installed."""
    home = str(tmp_path / "none")
    result = run("verify-toolkit", "cu999", home, home, "99.9", "")
    assert result.rc == 1
    assert f"{home}/bin/nvcc not found; toolkit cu999 is not installed.\n" in result.err


def test_verify_toolkit_foreign_nccl_is_refused(
    run: RunFn, cuda_home: Path, monkeypatch: MonkeyPatch
) -> None:
    """apt's libnccl2 must be exactly the declared version; empty is 'not installed'."""
    monkeypatch.setenv("FAKE_NCCL", "")
    result = run(
        "verify-toolkit", "cu999", str(cuda_home), str(cuda_home), "99.9", "1.0-1"
    )
    assert (result.rc, result.out) == (1, "")
    assert "libnccl2 is 'not installed', toolkit cu999 declares 1.0-1.\n" in result.err


def test_verify_toolkit_without_dpkg_query_warns_and_passes(
    run: RunFn, cuda_home: Path, monkeypatch: MonkeyPatch
) -> None:
    """No dpkg-query: a warning on stderr, and the OK line still names the NCCL."""
    monkeypatch.setenv("PATH", str(cuda_home / "bin"))
    result = run(
        "verify-toolkit", "cu999", str(cuda_home), str(cuda_home), "99.9", "1.0-1"
    )
    assert result.rc == 0
    assert result.err == (
        "WARNING: gpu_tuned_verify_toolkit: dpkg-query not found; "
        "NCCL 1.0-1 not checked.\n"
    )
    assert result.out.endswith(", libnccl2 1.0-1\n")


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
    done = run("release-gates", "colour=blue")
    assert done.rc == 2 and done.out == ""
    assert done.err == "ERROR: gpu_tuned_release_gates: unknown key 'colour'\n"


def test_release_gates_failures_go_to_stderr(run: RunFn, tmp_path: Path) -> None:
    """ok lines on stdout, FAIL lines on stderr, rc 1 when any gate fails."""
    done = run("release-gates", "tag=v1-gb10-cu134", f"notes={tmp_path}/n.md")
    assert done.rc == 1
    assert "  FAIL: tag v1-gb10-cu134 carries no date label\n" in done.err
    assert "FAIL" not in done.out


def test_release_ready_missing_notes_is_refused(run: RunFn, tmp_path: Path) -> None:
    """A notes file that does not exist: the bash function's error, no marker."""
    marker = tmp_path / "READY"
    done = run("release-ready", "", str(marker), "r", "t", "ti", "/no/notes", "/x")
    assert done.rc == 1 and done.out == "" and not marker.exists()
    assert done.err.startswith("ERROR: gpu_tuned_release_ready: ")
