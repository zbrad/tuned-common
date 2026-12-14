"""Tests for tuned_common.venv_check.VenvCheck and its shell commands.

`pip show` is played by a small Python script (its #! line is this interpreter, so no
shell is involved) that knows the packages written next to it. tests/test_common.sh runs
the bash functions on a real venv; on 2026-12-12 the old functions and this module gave
identical output for 21 real build venvs on a GB10 node and for 29 edge cases.
"""

from io import StringIO
from json import dumps
from os import symlink
from pathlib import Path
from sys import executable

from pytest import fixture

from tuned_common.shell_commands import ShellCommands
from tuned_common.venv_check import ERR, OUT, VenvCheck

_FAKE_PIP = """#!{python}
from json import loads
from pathlib import Path
from sys import argv, exit as sys_exit
known = loads((Path(argv[0]).parent / "installed.json").read_text())
if argv[1:2] != ["show"] or argv[2] not in known:
    sys_exit(1)
print("Name: " + argv[2])
print("Version: " + known[argv[2]])
"""


class _Venv:
    """A directory that looks like a venv to these checks: bin/pip and its packages."""

    @staticmethod
    def make(path: Path, installed: dict[str, str], shebang: str = "") -> Path:
        """<path> with a fake bin/pip; its #! is <shebang>, else the venv's python."""
        bin_dir = path / "bin"
        bin_dir.mkdir(parents=True)
        if not shebang:
            symlink(executable, bin_dir / "python")  # inside the venv, as pip's is
            shebang = str(bin_dir / "python")
        pip = bin_dir / "pip"
        pip.write_text(_FAKE_PIP.format(python=shebang))
        pip.chmod(0o755)
        (bin_dir / "installed.json").write_text(dumps(installed))
        return path


@fixture
def venv(tmp_path: Path) -> Path:
    """A venv with leftover 1.0 installed."""
    return _Venv.make(tmp_path / "venv", {"leftover": "1.0"})


def _egg(repo: Path, version: str, name: str = "leftover.egg-info") -> None:
    """<repo>/<name>/PKG-INFO saying <version>."""
    (repo / name).mkdir(parents=True)
    (repo / name / "PKG-INFO").write_text(f"Name: leftover\nVersion: {version}\n")


def _cache(path: Path, home: str) -> None:
    """A CMakeCache.txt at <path> naming <home> as its source tree."""
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(f"CMAKE_HOME_DIRECTORY:INTERNAL={home}\n")


def test_verify_matching_venv_and_repo_passes(venv: Path, tmp_path: Path) -> None:
    """Same egg version as installed, and a cache naming this repo: no error."""
    repo = tmp_path / "repo"
    _egg(repo, "1.0")
    _cache(repo / "build/CMakeCache.txt", str(repo))
    assert VenvCheck.verify(str(venv), str(repo)) is None


def test_verify_copied_venv_is_refused(tmp_path: Path) -> None:
    """bin/pip's #! points outside the venv: copied from elsewhere."""
    venv = _Venv.make(tmp_path / "venv", {}, shebang="/elsewhere/bin/python")
    problem = VenvCheck.verify(str(venv), str(tmp_path))
    assert problem is not None
    assert "shebang ('/elsewhere/bin/python') does not resolve inside" in problem


def test_verify_missing_pip_says_unreadable(tmp_path: Path) -> None:
    """No bin/pip at all reads as an unreadable shebang."""
    problem = VenvCheck.verify(str(tmp_path / "none"), str(tmp_path))
    assert problem is not None and "('<unreadable>')" in problem


def test_verify_stale_egg_info_is_refused(venv: Path, tmp_path: Path) -> None:
    """An egg-info at another version than this venv's pip reports."""
    repo = tmp_path / "repo"
    _egg(repo, "2.0")
    problem = VenvCheck.verify(str(venv), str(repo))
    assert problem == (
        f"{repo}/leftover.egg-info/PKG-INFO's Version (2.0) does not match {venv}'s "
        "installed leftover (1.0) -- stale metadata, likely left over from a "
        f"different/deleted venv. Delete it: rm -rf {repo}/leftover.egg-info"
    )


def test_verify_ignores_hidden_and_uninstalled_eggs(venv: Path, tmp_path: Path) -> None:
    """A hidden .egg-info (bash's glob skips it) and an uninstalled package pass."""
    repo = tmp_path / "repo"
    _egg(repo, "2.0", ".leftover.egg-info")
    _egg(repo, "9.9", "other.egg-info")
    assert VenvCheck.verify(str(venv), str(repo)) is None


def test_verify_cache_from_another_repo_is_refused(venv: Path, tmp_path: Path) -> None:
    """A build/ cache naming another source tree; _deps/ caches are exempt."""
    repo = tmp_path / "repo"
    _cache(repo / "build/_deps/sub/CMakeCache.txt", "/sub-build")
    assert VenvCheck.verify(str(venv), str(repo)) is None
    _cache(repo / "build/x/CMakeCache.txt", "/elsewhere")
    problem = VenvCheck.verify(str(venv), str(repo))
    assert problem is not None
    assert problem.startswith(
        f"{repo}/build/x/CMakeCache.txt's CMAKE_HOME_DIRECTORY (/elsewhere)"
    )


def test_verify_symlinked_build_dir_is_not_entered(venv: Path, tmp_path: Path) -> None:
    """find does not follow a symlinked start point, so neither does this."""
    other = tmp_path / "other"
    _cache(other / "build/CMakeCache.txt", "/elsewhere")
    repo = tmp_path / "repo"
    repo.mkdir()
    symlink(other / "build", repo / "build")
    assert VenvCheck.verify(str(venv), str(repo)) is None


def test_pinned_reports_ok_missing_and_untagged(venv: Path) -> None:
    """OK and not-installed on stdout, a missing tag as a warning on stderr."""
    lines = VenvCheck.pinned(
        f"{venv}/bin/pip", ["leftover=1.0", "nosuch=x", "leftover=gb10"]
    )
    assert lines == [
        (OUT, "  leftover: 1.0 (OK)"),
        (OUT, "  nosuch: not installed"),
        (
            ERR,
            "WARNING: gpu_tuned_audit_pinned: leftover 1.0 does not carry expected "
            "tag 'gb10' -- a non-tuned build may have silently replaced it.",
        ),
    ]


def test_pinned_unrunnable_pip_reads_as_not_installed() -> None:
    """A pip that cannot run is the same as a package that is not there."""
    assert VenvCheck.pinned("/nonexistent/pip", ["a=1"]) == [
        (OUT, "  a: not installed")
    ]


def test_stray_warns_only_for_installed_packages(venv: Path) -> None:
    """The installed one is named with the uninstall hint; the absent one is silent."""
    assert VenvCheck.stray(f"{venv}/bin/pip", ["leftover", "nosuch"]) == [
        (
            ERR,
            "WARNING: gpu_tuned_audit_stray: leftover 1.0 is installed but isn't part "
            f"of this fleet's dependency chain -- consider: {venv}/bin/pip uninstall "
            "leftover",
        )
    ]


def test_command_verify_venv_refusal_names_the_function(tmp_path: Path) -> None:
    """rc 1, nothing on stdout, the message after the bash function's name."""
    out, err = StringIO(), StringIO()
    rc = ShellCommands(StringIO(""), out, err).run(
        ["verify-venv", str(tmp_path / "none"), str(tmp_path)]
    )
    assert (rc, out.getvalue()) == (1, "")
    assert err.getvalue().startswith("ERROR: gpu_tuned_verify_venv: ")
    assert err.getvalue().endswith(f"rm -rf {tmp_path / 'none'}\n")


def test_command_audit_pinned_always_succeeds(venv: Path) -> None:
    """Warnings never fail the build: rc 0, each line on its own stream."""
    out, err = StringIO(), StringIO()
    rc = ShellCommands(StringIO(""), out, err).run(
        ["audit-pinned", f"{venv}/bin/pip", "leftover=1.0", "leftover=gb10"]
    )
    assert rc == 0
    assert out.getvalue() == "  leftover: 1.0 (OK)\n"
    assert err.getvalue().startswith("WARNING: gpu_tuned_audit_pinned: leftover 1.0")


def _venv_python(tmp: Path, body: str) -> str:
    """A venv dir whose bin/python is a shell script with <body>."""
    (tmp / "v" / "bin").mkdir(parents=True)
    python = tmp / "v" / "bin" / "python"
    python.write_text(f"#!/bin/sh\n{body}\n")
    python.chmod(0o755)
    return str(tmp / "v")


def test_setuptools_minimum_newer_version_passes(tmp_path: Path) -> None:
    """84.10.0 against 84.2 sorts as a version, not text: one stdout line, rc 0."""
    venv = _venv_python(tmp_path, "echo 84.10.0")
    assert VenvCheck.setuptools_minimum(venv, "84.2") == (
        0,
        [(OUT, "build venv setuptools 84.10.0 (minimum 84.2)")],
    )


def test_setuptools_minimum_older_version_is_refused(tmp_path: Path) -> None:
    """80.10.2 is older than 84.2: the error names both and the remedy."""
    venv = _venv_python(tmp_path, "echo 80.10.2")
    rc, lines = VenvCheck.setuptools_minimum(venv, "84.2")
    assert rc == 1 and lines == [
        (
            ERR,
            f"ERROR: the build venv {venv} has setuptools 80.10.2, older than the "
            "minimum 84.2 (rebuild with GPU_TUNED_CLEAN_VENV=1 or run build.sh again).",
        )
    ]


def test_setuptools_minimum_without_setuptools_is_refused(tmp_path: Path) -> None:
    """A python whose import fails: the no-setuptools error."""
    venv = _venv_python(tmp_path, "exit 1")
    assert VenvCheck.setuptools_minimum(venv, "84.2") == (
        1,
        [(ERR, f"ERROR: the build venv {venv} has no importable setuptools.")],
    )


def test_setuptools_minimum_without_python_is_refused(tmp_path: Path) -> None:
    """No bin/python: the error names the path it looked at."""
    venv = str(tmp_path / "none")
    rc, lines = VenvCheck.setuptools_minimum(venv, "84.2")
    assert rc == 1 and lines == [
        (
            ERR,
            f"ERROR: no build venv python at {venv}/bin/python; the setuptools "
            "minimum cannot be checked.",
        )
    ]


def test_resolution_without_venv_says_nothing() -> None:
    """No active venv: rc 0 and no lines, whatever the shell resolved."""
    assert VenvCheck.resolution("", ["cmake=/usr/bin/cmake"]) == (0, [])


def test_resolution_venv_tools_first_passes(tmp_path: Path) -> None:
    """Every tool the venv has resolves into it: one stdout line."""
    (tmp_path / "bin").mkdir()
    (tmp_path / "bin" / "cmake").write_text("")
    venv = str(tmp_path)
    resolved = [f"cmake={venv}/bin/cmake", "ninja=/usr/bin/ninja"]
    assert VenvCheck.resolution(venv, resolved) == (
        0,
        [(OUT, f"build venv tools resolve to {venv}/bin")],
    )


def test_resolution_host_tool_ahead_is_named_and_refused(tmp_path: Path) -> None:
    """A venv tool resolved elsewhere, another not at all: an error each, then the hint."""
    (tmp_path / "bin").mkdir()
    for tool in ("cmake", "pip"):
        (tmp_path / "bin" / tool).write_text("")
    venv = str(tmp_path)
    rc, lines = VenvCheck.resolution(venv, ["pip=", "cmake=/usr/bin/cmake"])
    assert rc == 1
    assert lines == [
        (ERR, f"ERROR: pip resolves to nothing, not the build venv's {venv}/bin/pip."),
        (
            ERR,
            f"ERROR: cmake resolves to /usr/bin/cmake, not the build venv's "
            f"{venv}/bin/cmake.",
        ),
        (
            ERR,
            "  The build venv's bin must come first on PATH (is another venv or a "
            "host tool ahead of it?).",
        ),
    ]


def test_resolution_broken_link_in_venv_is_not_checked(tmp_path: Path) -> None:
    """A dangling bin/<tool> link does not exist (test -e), so it is skipped."""
    (tmp_path / "bin").mkdir()
    symlink(tmp_path / "nowhere", tmp_path / "bin" / "ninja")
    rc, _ = VenvCheck.resolution(str(tmp_path), ["ninja=/usr/bin/ninja"])
    assert rc == 0
