"""Tests for tuned_common.pip_requirements.PipRequirements.

The python under test is a fake: `-c` prints FAKE_VERSION (exit 1 when unset), and
`-W ignore -` (spec_check.py on stdin) prints the spec and version it got on stderr and
exits FAKE_ALLOWS. tests/test_common.sh holds the bash specification, run against a
real venv.
"""

from pathlib import Path
from sys import executable

from pytest import CaptureFixture, MonkeyPatch, fixture

from tuned_common.pip_requirements import PipRequirements

_FAKE = """
import os, sys
args = sys.argv[1:]
if args[:1] == ["-c"]:
    version = os.environ.get("FAKE_VERSION")
    if version is None:
        sys.exit(1)
    print(version)
    sys.exit(0)
if args[:3] == ["-W", "ignore", "-"]:
    assert "SpecCheck" in sys.stdin.read()
    print(f"spec_check {args[3]} {args[4]}", file=sys.stderr)
    sys.exit(int(os.environ.get("FAKE_ALLOWS", "0")))
sys.exit(3)
"""


@fixture
def fake(tmp_path: Path, monkeypatch: MonkeyPatch) -> str:
    """The fake python's path, with its environment cleared."""
    script = tmp_path / "python3"
    script.write_text(f"#!{executable}\n{_FAKE}")
    script.chmod(0o755)
    for name in ("FAKE_VERSION", "FAKE_ALLOWS"):
        monkeypatch.delenv(name, raising=False)
    return str(script)


def _check(python: str) -> tuple[bool, list[tuple[bool, str]]]:
    """check_pytest's verdict and its lines, against pytest<9.2."""
    lines: list[tuple[bool, str]] = []
    passed = PipRequirements(
        python, "pytest<9.2", lambda out, text: lines.append((out, text))
    ).check_pytest()
    return passed, lines


def test_check_pytest_allowed_version_passes_and_is_printed(
    fake: str, monkeypatch: MonkeyPatch, capfd: CaptureFixture[str]
) -> None:
    """An allowed version: one stdout line, and the spec check saw spec and version."""
    monkeypatch.setenv("FAKE_VERSION", "9.1.0")
    assert _check(fake) == (True, [(True, "pytest 9.1.0 (pytest<9.2)")])
    assert capfd.readouterr().err == "spec_check pytest<9.2 9.1.0\n"


def test_check_pytest_outside_version_is_refused(
    fake: str, monkeypatch: MonkeyPatch
) -> None:
    """spec_check rc 1: the outside message naming the python and the variable."""
    monkeypatch.setenv("FAKE_VERSION", "9.2.0")
    monkeypatch.setenv("FAKE_ALLOWS", "1")
    message = (
        f"ERROR: {fake} has pytest 9.2.0, outside pytest<9.2 (GPU_TUNED_PYTEST_SPEC)."
    )
    assert _check(fake) == (False, [(False, message)])


def test_check_pytest_unreadable_spec_is_refused(
    fake: str, monkeypatch: MonkeyPatch
) -> None:
    """spec_check rc 2 gives the same outside message, as bash's || did."""
    monkeypatch.setenv("FAKE_VERSION", "9.1.0")
    monkeypatch.setenv("FAKE_ALLOWS", "2")
    passed, lines = _check(fake)
    assert not passed and "outside pytest<9.2" in lines[0][1]


def test_check_pytest_without_pytest_is_refused(fake: str) -> None:
    """The metadata lookup fails: the no-pytest message, and no spec check."""
    message = f"ERROR: {fake} has no pytest installed (wanted pytest<9.2)."
    assert _check(fake) == (False, [(False, message)])


def test_check_pytest_empty_version_is_no_pytest(
    fake: str, monkeypatch: MonkeyPatch
) -> None:
    """A python that answers with nothing is refused, not passed to the spec check."""
    monkeypatch.setenv("FAKE_VERSION", "")
    passed, lines = _check(fake)
    assert not passed and "has no pytest installed" in lines[0][1]


def test_check_pytest_missing_python_is_no_pytest(tmp_path: Path) -> None:
    """A python that cannot be started is the no-pytest failure."""
    missing = str(tmp_path / "nope" / "python3")
    passed, lines = _check(missing)
    assert not passed and lines == [
        (False, f"ERROR: {missing} has no pytest installed (wanted pytest<9.2).")
    ]
