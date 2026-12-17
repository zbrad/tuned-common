"""tools/nccl_pip_cuda_survey.py <python> <work-dir> <version>...

For each nvidia-nccl-cu13 release: download the wheel for this platform, read the
"NCCL version X+cudaY" string out of its libnccl.so.2, print one line, delete the wheel.
Needs the network; each wheel is about 300 MB. <python> is any interpreter with pip (it
picks the platform tag). Output, one line per version: "<version> <wheel> <string>", or
"<version> download-failed".

Python port of nccl_pip_cuda_survey.sh (2026-12-11), so it also runs on Windows.
"""

from re import compile as re_compile
from shutil import which
import sys
from zipfile import ZipFile
from pathlib import Path
from subprocess import DEVNULL, run
from typing import Optional

VERSION_RE = re_compile(rb"NCCL version [0-9.]+\+cuda[0-9.]+")
NO_STRING = "no-version-string"
USAGE = "usage: nccl_pip_cuda_survey.py <python> <work-dir> <version>..."


class NcclPipCudaSurvey:
    """Reads the CUDA version each nvidia-nccl-cu13 pip wheel was built against."""

    def __init__(self, python: str, work_dir: Path) -> None:
        """Set the interpreter whose pip downloads and the scratch dir for wheels."""
        self._python = python
        self._work_dir = work_dir

    @classmethod
    def main(cls, argv: list[str]) -> int:
        """Command line entry point; prints one line per version."""
        if len(argv) < 2:
            print(USAGE, file=sys.stderr)
            return 2
        if which(argv[0]) is None:
            print(f"error: no interpreter at {argv[0]}", file=sys.stderr)
            return 2
        survey = cls(argv[0], Path(argv[1]))
        survey._work_dir.mkdir(parents=True, exist_ok=True)
        for version in argv[2:]:
            print(survey.line(version), flush=True)
        return 0

    def line(self, version: str) -> str:
        """Download one release, read its version string, delete the wheel."""
        wheel = self._download(version)
        if wheel is None:
            return f"{version} download-failed"
        try:
            return f"{version} {wheel.name} {self.version_string(wheel)}"
        finally:
            wheel.unlink()

    @staticmethod
    def version_string(wheel: Path) -> str:
        """The "NCCL version X+cudaY" string in the wheel's libnccl.so.2."""
        with ZipFile(wheel) as z:
            names = [n for n in z.namelist() if n.endswith("libnccl.so.2")]
            if not names:
                return NO_STRING
            match = VERSION_RE.search(z.read(names[0]))
        return match.group(0).decode() if match else NO_STRING

    def _download(self, version: str) -> Optional[Path]:
        """pip download the release into the work dir; its wheel, or None."""
        result = run(
            [
                self._python,
                "-m",
                "pip",
                "download",
                "--no-deps",
                "--quiet",
                "--disable-pip-version-check",
                "--dest",
                str(self._work_dir),
                f"nvidia-nccl-cu13=={version}",
            ],
            stdout=DEVNULL,
            stderr=DEVNULL,
        )
        if result.returncode != 0:
            return None
        wheels = sorted(self._work_dir.glob(f"nvidia_nccl_cu13-{version}-*.whl"))
        return wheels[0] if wheels else None


if __name__ == "__main__":
    sys.exit(NcclPipCudaSurvey.main(sys.argv[1:]))
