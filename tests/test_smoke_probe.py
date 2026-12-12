"""Tests for tuned_common/smoke_probe.py, run the way gpu_tuned_smoke_wheel runs it.

The probe is fed on stdin to `python -I -` from an empty directory. Here the interpreter
is the test's own; the real smoke run (a clean venv, torch on a GPU) is exercised by
tests/test_common.sh with fake wheels, and on 2026-12-12 the old heredoc and this file
gave identical results smoke-testing torch 2.15.0+gb10.cu134.20261112.0 on a GB10 node.
"""

from importlib.metadata import version
from pathlib import Path
from subprocess import CompletedProcess
from subprocess import run as run_process
from sys import executable

PROBE = Path(__file__).resolve().parent.parent / "python/tuned_common/smoke_probe.py"


def _probe(cwd: Path, *args: str) -> CompletedProcess:
    """The probe on stdin, isolated, from <cwd>."""
    with PROBE.open() as source:
        return run_process(
            [executable, "-I", "-", *args],
            stdin=source,
            capture_output=True,
            text=True,
            cwd=cwd,
        )


def test_probe_reports_installed_versions_and_module(tmp_path: Path) -> None:
    """dists, module_version and module_file for an installed package."""
    result = _probe(tmp_path, "pytest", "pytest")
    assert result.returncode == 0, result.stderr
    lines = dict(line.split("=", 1) for line in result.stdout.splitlines())
    assert lines["dists"] == version("pytest")
    assert lines["module_version"] == version("pytest")
    assert lines["module_file"].endswith("__init__.py")
    assert "cuda_available" not in lines


def test_probe_matches_distribution_names_as_pep_503(tmp_path: Path) -> None:
    """PyTest names the pytest distribution too (case folded)."""
    result = _probe(tmp_path, "PyTest", "pytest")
    assert result.stdout.splitlines()[0] == f"dists={version('pytest')}"


def test_probe_does_not_see_tuned_common(tmp_path: Path) -> None:
    """The package the probe lives in is not on its sys.path: import fails, rc 1."""
    result = _probe(tmp_path, "tuned-common", "tuned_common")
    assert result.returncode == 1
    assert result.stdout == "dists=\n"
    assert "ModuleNotFoundError" in result.stderr


def test_probe_wrong_arguments_is_usage(tmp_path: Path) -> None:
    """Not exactly two arguments: rc 64."""
    assert _probe(tmp_path, "only-one").returncode == 64
