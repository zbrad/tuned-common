"""Tests for tools/tuned_common_path.py (tools can import the tuned_common package)."""

from subprocess import run
from sys import executable
from pathlib import Path

TOOLS = Path(__file__).resolve().parent.parent / "tools"


def test_tuned_common_path_makes_package_importable() -> None:
    # A fresh interpreter with only tools/ on the path, as `python3 tools/<tool>.py` has.
    code = (
        f"import sys; sys.path[:0] = [{str(TOOLS)!r}]; "
        "import tuned_common_path; from tuned_common.release_label import ReleaseLabel"
    )
    result = run([executable, "-I", "-c", code], capture_output=True, text=True)
    assert result.returncode == 0, result.stderr
