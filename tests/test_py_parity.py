"""Parity: python/tuned_common against tuned-common.sh on the same inputs.

Each case runs the bash function through windows/tests/parity_case.sh (directly on Linux,
through WSL on Windows; TUNED_PARITY_DISTRO picks the distro) and the Python port, and
requires the same answer: the same text on success, failure on both otherwise.
Skipped when no bash can be reached.
"""

import os
import shutil
import subprocess
from pathlib import Path
from typing import Callable, Optional

import pytest

from tuned_common.build_target import BuildTarget
from tuned_common.date_label import DateLabel
from tuned_common.release_label import ReleaseLabel

ROOT = Path(__file__).resolve().parent.parent
CASE_SH = ROOT / "windows" / "tests" / "parity_case.sh"


class BashSide:
    """Runs one tuned-common.sh function and returns its stdout, or None on failure."""

    @staticmethod
    def _wsl_path(path: Path) -> str:
        p = str(path.resolve())
        return "/mnt/" + p[0].lower() + p[2:].replace("\\", "/")

    @classmethod
    def available(cls) -> bool:
        """True when bash (Linux) or wsl.exe (Windows) is on PATH."""
        return shutil.which("wsl" if os.name == "nt" else "bash") is not None

    @classmethod
    def call(cls, tmp: Path, fn: str, args: list[str]) -> Optional[str]:
        """Run <fn> with <args>, passed one per line through a file (as test_parity.ps1 does)."""
        args_file = tmp / "args.txt"
        args_file.write_bytes(("".join(a + "\n" for a in args)).encode("utf-8"))
        if os.name == "nt":
            distro = os.environ.get("TUNED_PARITY_DISTRO", "")
            cmd = [
                "wsl",
                *(["-d", distro] if distro else []),
                "--",
                "bash",
                cls._wsl_path(CASE_SH),
                fn,
                cls._wsl_path(args_file),
            ]
        else:
            cmd = ["bash", str(CASE_SH), fn, str(args_file)]
        r = subprocess.run(cmd, capture_output=True, check=False)
        if r.returncode != 0:
            return None
        return r.stdout.decode("utf-8").rstrip("\n")


def _py(fn: Callable[[], object]) -> Optional[str]:
    try:
        result = fn()
    except ValueError:
        return None
    if isinstance(result, bool):
        return "" if result else None
    return "" if result is None else str(result)


pytestmark = pytest.mark.skipif(not BashSide.available(), reason="no bash or WSL")

DATES = [
    "20261010",
    "20240229",
    "20230229",
    "20261301",
    "01234567",
    "2026101",
    "25001231",
    "abcdefgh",
]
VERSIONS = [
    "2.15.0+gb10.cu134.20261010.1",
    "2.15.0+gb10.cu134.20261010.0",
    "2.15.0+gb10.cu134.20261010",
    "0.7.0+gb10.cu134.tuning.35",
    "1.0+gb10.cu134.20261310",
    "1.0+gb10.cu134.20261010.01",
    "v0.20261016.0-gb10-cu133",
    "v0.20261105.3-n1x-win-cu134",
    "v0.20261016.00-gb10-cu133",
    "v1.1.1-20261210.1-gb10-cu135",
    "v1.1.1-20261210.0-rtx40-cu135",
    "v1.0.0-20261114.0-rtx50-cu134",
    "v1.0.1-dev.12431+20261116.0.gb10.cu134",
    "v1.0.0+20261116.2.rtx50-win.cu134",
    "v1.0.0+20261116.02.gb10.cu134",
    "v26.12-gb10-cu134-g9d97792e",
    "b7000",
    "",
]
TAGS = [
    ("rtx50-win", "cu134", "20261210", "1.1.1"),
    ("rtx50-win", "cu134", "20261210.3", "1.1.1"),
    ("gb10", "cu135", "20261210.1", ""),
    ("gb10", "cu135", "20261210.0", "1.1.1"),
    ("gb10", "cu135", "20261210", "0"),
    ("gb10", "cu135", "20261210", "1.2.3.4.5"),
    ("Rtx50", "cu134", "20261210", "1.1.1"),
    ("rtx50", "134", "20261210", "1.1.1"),
    ("rtx50--win", "cu134", "20261210", "1.1.1"),
]


@pytest.mark.parametrize("day", DATES)
def test_parity_valid_date(tmp_path: Path, day: str) -> None:
    assert BashSide.call(tmp_path, "gpu_tuned_valid_date", [day]) == _py(
        lambda: DateLabel.valid_date(day)
    )


@pytest.mark.parametrize(
    "variant", ["gb10", "rtx50-win", "n1x-win", "rtx50-", "-win", "Rtx50", "a--b", "r"]
)
def test_parity_valid_variant(tmp_path: Path, variant: str) -> None:
    assert BashSide.call(tmp_path, "gpu_tuned_valid_variant", [variant]) == _py(
        lambda: BuildTarget.valid_variant(variant)
    )


@pytest.mark.parametrize("version", VERSIONS)
def test_parity_date_label(tmp_path: Path, version: str) -> None:
    assert BashSide.call(tmp_path, "gpu_tuned_date_label", [version]) == _py(
        lambda: ReleaseLabel.date_label(version)
    )


@pytest.mark.parametrize("variant,cuda,label,version", TAGS)
def test_parity_native_tag(
    tmp_path: Path, variant: str, cuda: str, label: str, version: str
) -> None:
    args = [variant, cuda, label] + ([version] if version else [])
    assert BashSide.call(tmp_path, "gpu_tuned_native_tag", args) == _py(
        lambda: ReleaseLabel.native_tag(
            BuildTarget(variant, cuda), DateLabel.parse(label), version or None
        )
    )


@pytest.mark.parametrize(
    "day,taken",
    [
        ("20261210", []),
        ("20261210", ["20261210"]),
        ("20261210", ["20261210", "20261210.2"]),
        ("20261210", ["20261209", "20261210.1"]),
        ("20261310", []),
    ],
)
def test_parity_next_seq(tmp_path: Path, day: str, taken: list[str]) -> None:
    assert BashSide.call(tmp_path, "gpu_tuned_next_seq", [day, *taken]) == _py(
        lambda: ReleaseLabel.next_seq(day, map(DateLabel.parse, taken))
    )
