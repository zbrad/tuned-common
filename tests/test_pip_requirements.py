"""Tests for tuned_common.pip_requirements.PipRequirements.

The python under test is a fake: `-c` with importlib.metadata prints FAKE_VERSION (exit
1 when unset), any other `-c` prints "Python 3.14.10"; `-W ignore -` (spec_check.py on
stdin) prints the spec and version it got on stderr and exits FAKE_ALLOWS; `-m pip
install` prints its arguments and each -c file's text and exits FAKE_PIP_RC; `-m pip
freeze` prints FAKE_FREEZE and exits FAKE_FREEZE_RC. tests/test_common.sh holds the bash
specification, run against a real venv.
"""

from pathlib import Path
from platform import machine
from sys import executable

from pytest import CaptureFixture, MonkeyPatch, fixture

from tuned_common.pip_requirements import PipRequirements

_FAKE = """
import os, sys
args = sys.argv[1:]
if args[:1] == ["-c"] and "importlib.metadata" not in args[1]:
    print("Python 3.14.10")
    sys.exit(0)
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
if args[:3] == ["-m", "pip", "install"]:
    print("pip " + " ".join(args[3:]))
    for flag, value in zip(args, args[1:]):
        if flag == "-c":
            print("constraint " + open(value).read().strip())
    sys.exit(int(os.environ.get("FAKE_PIP_RC", "0")))
if args[:3] == ["-m", "pip", "freeze"]:
    sys.stdout.write(os.environ.get("FAKE_FREEZE", ""))
    sys.exit(int(os.environ.get("FAKE_FREEZE_RC", "0")))
sys.exit(3)
"""


@fixture
def fake(tmp_path: Path, monkeypatch: MonkeyPatch) -> str:
    """The fake python's path, with its environment cleared."""
    script = tmp_path / "python3"
    script.write_text(f"#!{executable}\n{_FAKE}")
    script.chmod(0o755)
    for name in (
        "FAKE_VERSION",
        "FAKE_ALLOWS",
        "FAKE_PIP_RC",
        "FAKE_FREEZE",
        "FAKE_FREEZE_RC",
    ):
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


def _install(
    python: str, req: Path, unlocked: bool = False
) -> tuple[int, list[tuple[bool, str]]]:
    """install()'s rc and lines for <req>, with no pip arguments of its own but -q."""
    lines: list[tuple[bool, str]] = []
    rc = PipRequirements(
        python, "pytest<9.2", lambda out, text: lines.append((out, text))
    ).install(str(req), ["-q"], unlocked, str(req.parent))
    return rc, lines


def test_install_under_lock_passes_lock_then_spec_then_args(
    fake: str, tmp_path: Path, capfd: CaptureFixture[str]
) -> None:
    """With a lock: -r req -c lock -c <spec file> -q, the spec file then removed."""
    req, lock = tmp_path / "r.txt", tmp_path / "r.lock"
    req.write_text("six\n")
    lock.write_text("six==1.17.0\n")
    rc, lines = _install(fake, req)
    assert (rc, lines) == (0, [(True, "installing r.txt under r.lock and pytest<9.2")])
    out = capfd.readouterr().out.splitlines()
    assert out[0].startswith(f"pip -r {req} -c {lock} -c {tmp_path}/gpu-tuned-")
    assert out[0].endswith(" -q")
    assert out[1:] == ["constraint six==1.17.0", "constraint pytest<9.2"]
    assert not list(tmp_path.glob("gpu-tuned-constraints.*"))


def test_install_unlocked_says_so_and_skips_the_lock(
    fake: str, tmp_path: Path, capfd: CaptureFixture[str]
) -> None:
    """unlocked: the lock is not passed, and a bad pytest pin in it does not matter."""
    req = tmp_path / "r.txt"
    req.write_text("")
    (tmp_path / "r.lock").write_text("pytest==9.2.0\n")
    rc, lines = _install(fake, req, unlocked=True)
    assert rc == 0 and lines == [
        (
            True,
            "installing r.txt UNLOCKED (no r.lock, or GPU_TUNED_UNLOCKED=1), under "
            "pytest<9.2",
        )
    ]
    assert " -c " + str(tmp_path / "r.lock") not in capfd.readouterr().out


def test_install_lock_pin_outside_spec_is_refused_before_pip(
    fake: str, tmp_path: Path, monkeypatch: MonkeyPatch, capfd: CaptureFixture[str]
) -> None:
    """A lock's Pytest==9.2.0 outside the spec: two lines, rc 1, pip never runs."""
    monkeypatch.setenv("FAKE_ALLOWS", "1")
    req = tmp_path / "r.txt"
    req.write_text("")
    (tmp_path / "r.lock").write_text("six==1\nPytest==9.2.0 ; python_version > '3'")
    rc, lines = _install(fake, req)
    assert rc == 1
    assert lines[0] == (
        False,
        "ERROR: r.lock pins pytest==9.2.0, outside pytest<9.2 (GPU_TUNED_PYTEST_SPEC).",
    )
    assert lines[1][1].startswith("  Regenerate the lock: build once with")
    captured = capfd.readouterr()
    assert "pip " not in captured.out
    assert captured.err == "spec_check pytest<9.2 9.2.0\n"


def test_install_upper_case_pytest_pin_is_not_read(
    fake: str, tmp_path: Path, monkeypatch: MonkeyPatch
) -> None:
    """sed's [Pp]ytest: PYTEST==9.2.0 is no pin, so pip runs under the lock."""
    monkeypatch.setenv("FAKE_ALLOWS", "1")
    req = tmp_path / "r.txt"
    req.write_text("")
    (tmp_path / "r.lock").write_text("PYTEST==9.2.0\n")
    assert _install(fake, req)[0] == 0


def test_install_returns_pips_rc(
    fake: str, tmp_path: Path, monkeypatch: MonkeyPatch
) -> None:
    """pip's exit code comes back as it is, and the spec file is still removed."""
    monkeypatch.setenv("FAKE_PIP_RC", "23")
    req = tmp_path / "r.txt"
    req.write_text("")
    assert _install(fake, req)[0] == 23
    assert not list(tmp_path.glob("gpu-tuned-constraints.*"))


def test_install_missing_tmpdir_fails_before_pip(
    fake: str, tmp_path: Path, capfd: CaptureFixture[str]
) -> None:
    """mktemp cannot make the spec file: its own message on stderr, rc 1."""
    lines: list[tuple[bool, str]] = []
    rc = PipRequirements(
        fake, "pytest<9.2", lambda out, text: lines.append((out, text))
    ).install(str(tmp_path / "r.txt"), [], False, str(tmp_path / "nope"))
    captured = capfd.readouterr()
    assert (rc, lines, captured.out) == (1, [], "")
    assert captured.err.startswith("mktemp: failed to create file via template")


def _freeze(python: str, tmp_path: Path, pipefail: bool) -> tuple[int, str]:
    """freeze()'s status and the lock text it wrote."""
    lock = tmp_path / "lock.txt"
    with lock.open("w") as out:
        rc = PipRequirements(python, "", lambda out, text: None).freeze(
            "/x/req.txt", pipefail, out
        )
    return rc, lock.read_text()


def test_freeze_keeps_pins_drops_pip_and_setuptools_sorted(
    fake: str, tmp_path: Path, monkeypatch: MonkeyPatch
) -> None:
    """Header, then name==version lines without pip/setuptools, sorted ignoring case."""
    frozen = "six==1.17.0\nPip==26.2\n-e git+x#egg=y\nJinja2==3.1.6\nsetuptools==84.2"
    monkeypatch.setenv("FAKE_FREEZE", frozen)
    rc, text = _freeze(fake, tmp_path, True)
    assert rc == 0
    assert text.splitlines() == [
        "# Locked by gpu_tuned_freeze_requirements from the build venv that passed, "
        "for req.txt.",
        f"# Python 3.14.10, {machine()}.",
        "# Regenerate: build once with GPU_TUNED_UNLOCKED=1, run "
        "gpu_tuned_freeze_requirements, review the diff.",
        "Jinja2==3.1.6",
        "six==1.17.0",
    ]


def test_freeze_nothing_kept_fails_only_under_pipefail(
    fake: str, tmp_path: Path, monkeypatch: MonkeyPatch
) -> None:
    """Only pip and setuptools: grep's rc 1 counts with pipefail, not without."""
    monkeypatch.setenv("FAKE_FREEZE", "pip==26.2\nsetuptools==84.2\n")
    assert _freeze(fake, tmp_path, True)[0] == 1
    assert _freeze(fake, tmp_path, False)[0] == 0


def test_freeze_pip_failure_counts_only_under_pipefail(
    fake: str, tmp_path: Path, monkeypatch: MonkeyPatch
) -> None:
    """pip freeze's own rc is the pipeline's first status."""
    monkeypatch.setenv("FAKE_FREEZE", "six==1.17.0\n")
    monkeypatch.setenv("FAKE_FREEZE_RC", "3")
    assert _freeze(fake, tmp_path, True)[0] == 3
    assert _freeze(fake, tmp_path, False)[0] == 0
