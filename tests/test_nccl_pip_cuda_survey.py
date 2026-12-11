"""Tests for nccl_pip_cuda_survey.NcclPipCudaSurvey: fabricated wheels, no network."""

import zipfile
from pathlib import Path
from typing import Optional

import pytest
from nccl_pip_cuda_survey import NO_STRING, NcclPipCudaSurvey


def make_wheel(path: Path, members: dict[str, bytes]) -> Path:
    """A zip at `path` holding `members`."""
    with zipfile.ZipFile(path, "w") as z:
        for name, data in members.items():
            z.writestr(name, data)
    return path


def test_version_string_found_in_libnccl(tmp_path: Path) -> None:
    """The string is read out of the library's bytes."""
    wheel = make_wheel(
        tmp_path / "w.whl",
        {"lib/libnccl.so.2": b"\x00junk NCCL version 2.28.9+cuda13.0 \x00more"},
    )
    assert NcclPipCudaSurvey.version_string(wheel) == "NCCL version 2.28.9+cuda13.0"


def test_version_string_missing_string(tmp_path: Path) -> None:
    """A library without the string reports so."""
    wheel = make_wheel(tmp_path / "w.whl", {"nvidia/nccl/lib/libnccl.so.2": b"nothing"})
    assert NcclPipCudaSurvey.version_string(wheel) == NO_STRING


def test_version_string_missing_library(tmp_path: Path) -> None:
    """A wheel without libnccl.so.2 reports no string rather than failing."""
    wheel = make_wheel(tmp_path / "w.whl", {"other.txt": b"NCCL version 1.0+cuda1.0"})
    assert NcclPipCudaSurvey.version_string(wheel) == NO_STRING


class FakeDownload(NcclPipCudaSurvey):
    """Survey whose download writes a fabricated wheel, or fails for version "bad"."""

    def _download(self, version: str) -> Optional[Path]:
        if version == "bad":
            return None
        return make_wheel(
            self._work_dir / f"nvidia_nccl_cu13-{version}-py3-none-x.whl",
            {"lib/libnccl.so.2": f"NCCL version {version}+cuda13.2".encode()},
        )


def test_line_deletes_wheel_after_reading(tmp_path: Path) -> None:
    """Each line names the wheel and its string, and the wheel is gone afterwards."""
    line = FakeDownload("python3", tmp_path).line("2.30.4")
    assert (
        line
        == "2.30.4 nvidia_nccl_cu13-2.30.4-py3-none-x.whl NCCL version 2.30.4+cuda13.2"
    )
    assert list(tmp_path.iterdir()) == []


def test_main_download_failed(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """A failed download prints one line and the survey goes on."""
    rc = FakeDownload.main(["python3", str(tmp_path / "w"), "bad", "2.27.7"])
    out = capsys.readouterr().out.splitlines()
    assert rc == 0
    assert out[0] == "bad download-failed"
    assert out[1].startswith("2.27.7 nvidia_nccl_cu13-2.27.7-")


def test_main_missing_interpreter(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """An interpreter that does not exist is a usage error, not a traceback."""
    assert (
        NcclPipCudaSurvey.main([str(tmp_path / "nope"), str(tmp_path), "2.27.7"]) == 2
    )
    assert "no interpreter" in capsys.readouterr().err


def test_main_usage_too_few_args(capsys: pytest.CaptureFixture[str]) -> None:
    """Fewer than two arguments is a usage error."""
    assert NcclPipCudaSurvey.main(["python3"]) == 2
    assert "usage:" in capsys.readouterr().err
