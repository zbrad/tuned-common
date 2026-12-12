"""Tests for tuned_common/spec_check.py, run the way gpu_tuned_spec_allows runs it.

It needs an interpreter with pip (it uses pip's vendored packaging), so the tests make
one throwaway venv. On 2026-12-12 the old heredoc and this file answered 32 cases alike
under system python3 and a venv.
"""

from pathlib import Path
from subprocess import CompletedProcess
from subprocess import run as run_process
from sys import executable

from pytest import TempPathFactory, fixture, mark

SCRIPT = Path(__file__).resolve().parent.parent / "python/tuned_common/spec_check.py"


@fixture(scope="module")
def venv_python(tmp_path_factory: TempPathFactory) -> Path:
    """A venv with pip in it, made once for this file."""
    venv = tmp_path_factory.mktemp("spec") / "venv"
    run_process([executable, "-m", "venv", str(venv)], check=True)
    return venv / "bin/python"


def _check(python: Path, *args: str) -> CompletedProcess:
    """The script on stdin to <python>, as tuned-common.sh feeds it."""
    with SCRIPT.open() as source:
        return run_process(
            [str(python), "-W", "ignore", "-", *args],
            stdin=source,
            capture_output=True,
            text=True,
        )


@mark.parametrize(
    "spec,version,rc",
    [
        ("pytest<9.2", "9.1.0", 0),
        ("pytest<9.2", "9.2.0", 1),
        ("pytest>=9", "9.1.0rc1", 0),
        ("pytest<9.3", "9.3.0rc1", 1),
        ("pytest~=9.1", "9.1.3", 0),
        ("pytest!=9.1.0", "9.1.0", 1),
        ("torch>=2.11", "2.11.0+gb10", 0),
    ],
)
def test_spec_check_answers_as_pip(
    venv_python: Path, spec: str, version: str, rc: int
) -> None:
    """rc 0 allowed, 1 not; pre-releases count, but <V excludes V's own (PEP 440)."""
    assert _check(venv_python, spec, version).returncode == rc


def test_spec_check_unreadable_spec_is_rc_2(venv_python: Path) -> None:
    """A spec pip cannot read: rc 2 and a one-line ERROR naming it."""
    result = _check(venv_python, "not a spec!!", "1")
    assert result.returncode == 2
    assert result.stderr.startswith("ERROR: cannot read the requirement spec 'not")


def test_spec_check_wrong_arguments_is_usage(venv_python: Path) -> None:
    """Not exactly two arguments: rc 64."""
    assert _check(venv_python, "pytest").returncode == 64
