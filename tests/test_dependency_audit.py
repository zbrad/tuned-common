"""Tests for tuned_common.dependency_audit.DependencyAudit.

The running Python is a fake (dependency_audit.executable): `-m venv DIR` makes
DIR/bin/python (the fake again) and
DIR/bin/pip-audit (prints the file FAKE_AUDIT names, or nothing), and `-m pip install`
writes the file FAKE_REPORT names to --report. tests/test_audit_deps.sh runs the real
audit against PyPI; tests/test_common.sh holds the bash specification.
"""

from io import StringIO
from json import dumps
from os import environ
from pathlib import Path
from sys import executable

from pytest import MonkeyPatch, fixture

from tuned_common import dependency_audit
from tuned_common.dependency_audit import DependencyAudit

_PYTHON3 = """
import os, shutil, sys
from pathlib import Path
args = sys.argv[1:]
if args[:2] == ["-m", "venv"]:
    if os.environ.get("FAKE_MODE") == "venvfail":
        print("venv: cannot", file=sys.stderr)
        sys.exit(1)
    bin_dir = Path(args[2]) / "bin"
    bin_dir.mkdir(parents=True)
    shutil.copy(sys.argv[0], bin_dir / "python")
    audit = bin_dir / "pip-audit"
    audit.write_text(
        "#!" + sys.executable + "\\nimport os\\nsrc = os.environ.get('FAKE_AUDIT')\\n"
        "print(open(src).read(), end='') if src else None\\n"
    )
    audit.chmod(0o755)
    sys.exit(0)
if args[:3] == ["-m", "pip", "install"]:
    print("pip: resolving", file=sys.stderr)
    if "--report" in args:
        target = args[args.index("--report") + 1]
        shutil.copy(os.environ["FAKE_REPORT"], target)
    sys.exit(0)
sys.exit(1)
"""


@fixture
def fake(tmp_path: Path, monkeypatch: MonkeyPatch) -> Path:
    """The fake as the running Python; returns the scratch directory."""
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    script = bin_dir / "python3"
    script.write_text(f"#!{executable}\n{_PYTHON3}")
    script.chmod(0o755)
    monkeypatch.setattr(dependency_audit, "executable", str(script))
    for name in ("FAKE_MODE", "FAKE_AUDIT", "FAKE_REPORT"):
        monkeypatch.delenv(name, raising=False)
    return tmp_path


def _report(path: Path, names: list[str]) -> str:
    """A pip install report installing the wheel w and <names> at 1.0."""
    items = [{"metadata": {"name": name, "version": "1.0"}} for name in ["w", *names]]
    path.write_text(dumps({"install": items}))
    return str(path)


def _audit(fake: Path) -> tuple[int, str, str, str]:
    """(rc, stdout, stderr, log) of an audit of w-1.0-py3-none-any.whl."""
    out, err = StringIO(), StringIO()
    log = fake / "log.txt"
    rc = DependencyAudit("2.10.1", str(fake / "allow.txt")).run(
        str(fake / "w-1.0-py3-none-any.whl"), str(log), [], out, err
    )
    text = log.read_text() if log.exists() else ""
    return rc, out.getvalue(), err.getvalue(), text


def test_run_without_dependencies_passes_and_logs_the_report(
    fake: Path, monkeypatch: MonkeyPatch
) -> None:
    """Header, pip's messages, the no-dependency note and RESULT, in the log too."""
    monkeypatch.setenv("FAKE_REPORT", _report(fake / "r.json", []))
    rc, out, err, log = _audit(fake)
    assert rc == 0 and err == "" and out == log
    lines = out.splitlines()
    assert lines[0] == (
        "=== dependency audit: runtime dependencies of w-1.0-py3-none-any.whl ==="
    )
    assert lines[1].startswith("date: ") and lines[1].endswith("; pip-audit 2.10.1")
    assert "pip: resolving" in lines
    assert lines[-2:] == [
        "the wheel has no runtime dependencies; nothing to audit.",
        "RESULT: no vulnerable package has a fix available",
    ]


def test_run_venv_failure_fails_closed(fake: Path, monkeypatch: MonkeyPatch) -> None:
    """A venv that cannot be made: the reason, and no RESULT line."""
    monkeypatch.setenv("FAKE_MODE", "venvfail")
    rc, out, _, _ = _audit(fake)
    assert rc == 1
    assert out.splitlines()[-2:] == [
        "venv: cannot",
        "ERROR: could not set up the audit venv or resolve the wheel's dependencies "
        "(network?).",
    ]


def test_run_pip_audit_without_result_fails(
    fake: Path, monkeypatch: MonkeyPatch
) -> None:
    """Dependencies, but pip-audit prints nothing: the audit cannot run, rc 1."""
    monkeypatch.setenv("FAKE_REPORT", _report(fake / "r.json", ["Jinja2"]))
    rc, out, _, _ = _audit(fake)
    assert rc == 1 and out.splitlines()[-1] == "ERROR: pip-audit produced no result."


def test_run_clean_audit_passes(fake: Path, monkeypatch: MonkeyPatch) -> None:
    """A pip-audit result with no vulnerabilities passes."""
    monkeypatch.setenv("FAKE_REPORT", _report(fake / "r.json", ["Jinja2"]))
    clean = fake / "clean.json"
    clean.write_text(
        dumps({"dependencies": [{"name": "jinja2", "version": "1.0", "vulns": []}]})
    )
    monkeypatch.setenv("FAKE_AUDIT", str(clean))
    rc, out, _, _ = _audit(fake)
    assert rc == 0
    assert out.splitlines()[-1] == "RESULT: no vulnerable package has a fix available"


def test_run_bad_report_names_the_reason(fake: Path, monkeypatch: MonkeyPatch) -> None:
    """pip's report is not an install report: the bash function's ERROR line."""
    bad = fake / "bad.json"
    bad.write_text("{}")
    monkeypatch.setenv("FAKE_REPORT", str(bad))
    rc, out, _, _ = _audit(fake)
    assert rc == 1
    assert out.splitlines()[-1] == (
        "ERROR: gpu_tuned_audit_deps: not a pip install report (missing 'install')."
    )


def test_run_venv_uses_the_running_python_not_path_python3(
    fake: Path, monkeypatch: MonkeyPatch
) -> None:
    """A python3 first on PATH that does not run (or is 3.12) is never used."""
    broken = fake / "oldbin"
    broken.mkdir()
    (broken / "python3").write_text("#!/bin/sh\nexit 1\n")
    (broken / "python3").chmod(0o755)
    monkeypatch.setenv("PATH", f"{broken}:{environ['PATH']}")
    monkeypatch.setenv("FAKE_REPORT", _report(fake / "r.json", []))
    rc, out, err, _ = _audit(fake)
    assert (rc, err) == (0, "")
    assert out.splitlines()[-1] == "RESULT: no vulnerable package has a fix available"
