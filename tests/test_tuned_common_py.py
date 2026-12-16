"""Unit tests for the python/tuned_common package (the cross-platform port)."""

from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Callable

import pytest

from tuned_common.build_jobs import BuildJobs
from tuned_common.build_target import BuildTarget
from tuned_common.build_tree import BuildTree
from tuned_common.date_label import DateLabel
from tuned_common.device_spec import DeviceSpec
from tuned_common.env_file import EnvFile
from tuned_common.git_repo import GitRepo
from tuned_common.host_platform import HostPlatform
from tuned_common.release_label import ReleaseLabel
from tuned_common.toolkit_spec import ToolkitSpec

DATA = Path(__file__).resolve().parent.parent


def test_env_file_reads_quoted_and_bare(tmp_path: Path) -> None:
    f = tmp_path / "a.env"
    f.write_text('# c\n\nA="x y"\nB=cu134\nA="z"\n', encoding="utf-8")
    assert EnvFile.read(f) == {"A": "z", "B": "cu134"}


@pytest.mark.parametrize(
    "line", ['A="$(id)"', "A=`id`", 'A="${B}"', "A=(x y)", "export A=1"]
)
def test_env_file_rejects_shell(tmp_path: Path, line: str) -> None:
    f = tmp_path / "a.env"
    f.write_text(line + "\n", encoding="utf-8")
    with pytest.raises(ValueError):
        EnvFile.read(f)


@pytest.mark.parametrize(
    "variant", ["gb10", "rtx40", "rtx50", "rtx40-win", "rtx50-win", "n1x-win"]
)
def test_device_spec_loads_every_shipped_device(variant: str) -> None:
    assert DeviceSpec.load(DATA, variant).variant == variant


def test_device_spec_rtx50_win_fields() -> None:
    d = DeviceSpec.load(DATA, "rtx50-win")
    assert (d.platform, d.host_os, d.cuda_arch, d.cmake_arch) == (
        "x86_64",
        "windows",
        "120a",
        "120",
    )


def test_device_spec_unknown_variant_fails() -> None:
    with pytest.raises(ValueError):
        DeviceSpec.load(DATA, "rtx99")


def test_host_platform_refuses_other_os() -> None:
    other = "linux" if HostPlatform.os_name() == "windows" else "windows"
    d = DeviceSpec("x", HostPlatform.machine(), other, "120a", "x")
    with pytest.raises(ValueError):
        HostPlatform.assert_matches(d)


def test_toolkit_select_requires_a_name() -> None:
    with pytest.raises(ValueError):
        ToolkitSpec.select(DATA, "rtx50", env={})


def test_toolkit_select_unnamed_error_lists_no_override_files() -> None:
    with pytest.raises(ValueError) as e:
        ToolkitSpec.select(DATA, "gb10", env={})
    assert "rtx50-win-cu134" not in str(e.value), "an override file is not a toolkit"


def test_toolkit_select_by_version() -> None:
    assert ToolkitSpec.select(DATA, "rtx50", env={"CUDA_VER": "13.4"}).tag == "cu134"


def test_toolkit_select_conflicting_tag_and_version_fails() -> None:
    with pytest.raises(ValueError):
        ToolkitSpec.select(DATA, "rtx50", env={"CUDA_TAG": "cu134", "CUDA_VER": "13.5"})


def test_toolkit_select_applies_variant_override() -> None:
    tk = ToolkitSpec.select(DATA, "rtx50-win", env={"CUDA_TAG": "cu134"})
    assert tk.cuda_home == Path(
        "C:/Program Files/NVIDIA GPU Computing Toolkit/CUDA/v13.4"
    )


def test_toolkit_select_linux_variant_keeps_base_home() -> None:
    tk = ToolkitSpec.select(DATA, "rtx50", env={"CUDA_TAG": "cu134"})
    assert tk.cuda_home == Path("/usr/local/cuda-13.4")


def test_toolkit_select_rejects_other_cuda_home() -> None:
    with pytest.raises(ValueError):
        ToolkitSpec.select(
            DATA, "rtx50", env={"CUDA_TAG": "cu134", "CUDA_HOME": "/opt/cuda"}
        )


@pytest.mark.parametrize(
    "text,expected",
    [
        ("2.15.0+gb10.cu134.20261010.1", "20261010.1"),
        ("2.15.0+gb10.cu134.20261010.0", "20261010"),
        ("v0.20261105.0-rtx50-win-cu134", "20261105"),
        ("v1.1.1-20261210.1-gb10-cu135", "20261210.1"),
        ("v1.0.1-dev.12431+20261116.2.rtx50-win.cu134", ""),  # SemVer, dropped
        ("v1.1.1-20261310.0-gb10-cu135", ""),
        ("v1.1.1-20261210.01-gb10-cu135", ""),
        ("v26.12.0-202612152147-gb10-cu134", "202612152147"),
        ("v26.12.0-202612150530-rtx50-win-cu134", "202612150530"),
        ("2.15.0+gb10.cu134.202612150530", "202612150530"),
        ("2.15.0+rtx50.win.cu134.202612152147", "202612152147"),
        ("v26.12.0-202612152400-gb10-cu134", ""),  # hour 24
        ("2.15.0+gb10.cu134.202612152160", ""),  # minute 60
        ("v0.202612152147-gb10-cu134", ""),  # the v0 form takes no stamp
        (
            "2.15.0+gb10.cu134.20261215.2147",
            "20261215.2147",
        ),  # an old .<seq>, not a stamp
        ("b7000", ""),
    ],
)
def test_release_label_date_label_forms(text: str, expected: str) -> None:
    label = ReleaseLabel.date_label(text)
    assert ("" if label is None else str(label)) == expected


def test_release_label_next_seq_fills_lowest_gap() -> None:
    taken = [DateLabel("20261210"), DateLabel("20261210", 2), DateLabel("20261209", 1)]
    assert ReleaseLabel.next_seq("20261210", taken) == 1


def test_release_label_native_tag_with_version() -> None:
    target = BuildTarget("rtx50-win", "cu134")
    tag = ReleaseLabel.native_tag(target, DateLabel("20261210", 1), "1.1.1")
    assert tag == "v1.1.1-20261210.1-rtx50-win-cu134"


def test_release_label_native_tag_bare_day_is_seq_zero() -> None:
    tag = ReleaseLabel.native_tag(BuildTarget("gb10", "cu135"), DateLabel("20261210"))
    assert tag == "v0.20261210.0-gb10-cu135"


@pytest.mark.parametrize("version", ["0", "1.2.3.4.5", "1.02"])
def test_release_label_native_tag_rejects_bad_version(version: str) -> None:
    with pytest.raises(ValueError):
        ReleaseLabel.native_tag(
            BuildTarget("gb10", "cu135"), DateLabel("20261210"), version
        )


def test_release_label_allocate_is_the_utc_clock_not_head_date(
    git_commit_at: Callable[[str], Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    repo = git_commit_at("2026-12-09T23:30:00-08:00")
    monkeypatch.delenv("GPU_TUNED_LABEL_SEQ", raising=False)
    monkeypatch.delenv("GPU_TUNED_LABEL", raising=False)
    now = datetime(2026, 12, 15, 12, 45, tzinfo=timezone(timedelta(hours=-8)))
    label = ReleaseLabel.allocate(GitRepo(repo), now=now)
    assert label == DateLabel.from_stamp("202612152045")
    assert str(label) == "202612152045"


def test_release_label_allocate_with_override(
    git_commit_at: Callable[[str], Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    repo = git_commit_at("2026-12-09T23:30:00-08:00")
    monkeypatch.delenv("GPU_TUNED_LABEL_SEQ", raising=False)
    monkeypatch.setenv("GPU_TUNED_LABEL", "202612150005")
    assert ReleaseLabel.allocate(GitRepo(repo)) == DateLabel.from_stamp("202612150005")


@pytest.mark.parametrize(
    ("name", "value"),
    [("GPU_TUNED_LABEL_SEQ", "0"), ("GPU_TUNED_LABEL", "20261215.1")],
)
def test_release_label_allocate_refuses_sequence_overrides(
    git_commit_at: Callable[[str], Path],
    monkeypatch: pytest.MonkeyPatch,
    name: str,
    value: str,
) -> None:
    repo = git_commit_at("2026-12-10T06:30:00-08:00")
    monkeypatch.delenv("GPU_TUNED_LABEL_SEQ", raising=False)
    monkeypatch.delenv("GPU_TUNED_LABEL", raising=False)
    monkeypatch.setenv(name, value)
    with pytest.raises(ValueError):
        ReleaseLabel.allocate(GitRepo(repo))


def test_release_label_taken_labels_ignores_unlabelled() -> None:
    names = ["v1.1.1-20261210.1-gb10-cu134", "v0.20261209.0-rtx50-cu134", "main-x"]
    expected = {DateLabel("20261210", 1), DateLabel("20261209")}
    assert ReleaseLabel.taken_labels(names) == expected


def test_build_tree_claim_refuses_other_variant(tmp_path: Path) -> None:
    BuildTree(tmp_path, BuildTarget("rtx50-win", "cu134")).claim()
    with pytest.raises(ValueError):
        BuildTree(tmp_path, BuildTarget("rtx50", "cu134")).claim()


def test_build_tree_rejects_long_cuda_tag(tmp_path: Path) -> None:
    with pytest.raises(ValueError):
        BuildTree(tmp_path, BuildTarget("gb10", "cu13456"))


def test_build_tree_out_dir_build_is_cmake(tmp_path: Path) -> None:
    assert (
        BuildTree(tmp_path, BuildTarget("gb10", "cu134")).out_dir("build")
        == tmp_path / "tuned/build/cu134/cmake"
    )


@pytest.mark.parametrize(
    "nproc,jobs", [(20, 17), (12, 7), (8, 5), (4, 2), (3, 1), (32, 29)]
)
def test_build_jobs_default_largest_prime(nproc: int, jobs: int) -> None:
    assert BuildJobs.default(nproc) == jobs


def test_device_spec_variants_lists_device_files() -> None:
    assert DeviceSpec.variants(DATA) == [
        "gb10",
        "n1x-win",
        "rtx40",
        "rtx40-win",
        "rtx50",
        "rtx50-win",
    ]


def test_release_label_native_tag_with_stamp() -> None:
    target = BuildTarget("gb10", "cu134")
    tag = ReleaseLabel.native_tag(target, DateLabel.parse("202612150530"), "26.12.0")
    assert tag == "v26.12.0-202612150530-gb10-cu134"


def test_release_label_native_tag_v0_refuses_stamp() -> None:
    with pytest.raises(ValueError):
        ReleaseLabel.native_tag(
            BuildTarget("gb10", "cu134"), DateLabel.parse("202612150530")
        )


def test_release_label_next_seq_ignores_stamps() -> None:
    taken = [DateLabel.parse("202612150000"), DateLabel("20261215")]
    assert ReleaseLabel.next_seq("20261215", taken) == 1


def test_release_label_tag_round_trips_stamp() -> None:
    label = DateLabel.parse("202612152147")
    tag = ReleaseLabel.native_tag(BuildTarget("rtx50-win", "cu134"), label, "1.1.1")
    assert ReleaseLabel.date_label(tag) == label
