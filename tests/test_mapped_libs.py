"""Tests for MappedLibs, the memory-map probe gate (gpu_tuned_check_mapped_libs).

The maps come from a synthetic file (GPU_TUNED_MAPS_FILE), so no GPU is needed; the
interpreter under test is this one.
"""

from pathlib import Path
from sys import executable

from pytest import MonkeyPatch, fixture

from tuned_common.mapped_libs import MappedLibs


@fixture
def maps(tmp_path: Path, monkeypatch: MonkeyPatch) -> Path:
    """Two byte-identical libfoo copies and two different libbar files."""
    for d in ("a", "b"):
        (tmp_path / d).mkdir()
        (tmp_path / d / "libfoo.so.1").write_text("same\n")
        (tmp_path / d / "libbar.so").write_text(d)
    path = tmp_path / "maps"
    monkeypatch.setenv("GPU_TUNED_MAPS_FILE", str(path))
    return path


def _map(maps: Path, *paths: Path) -> None:
    """Write <paths> as /proc/self/maps lines."""
    maps.write_text("".join(f"7f00-7f01 r-xp 0 00:00 1   {p}\n" for p in paths))


def test_check_one_file_each_is_clean(maps: Path) -> None:
    """One file per name: rc 0 and the bare verdict."""
    _map(maps, maps.parent / "a" / "libfoo.so.1", maps.parent / "a" / "libbar.so")
    assert MappedLibs.check(executable, "strict", "", "pass") == (0, ["clean"])


def test_check_identical_copies_pass_only_when_allowed(maps: Path) -> None:
    """Byte-identical copies: named in allow-identical, refused in strict."""
    _map(maps, maps.parent / "a" / "libfoo.so.1", maps.parent / "b" / "libfoo.so.1")
    assert MappedLibs.check(executable, "allow-identical", "", "pass") == (
        0,
        ["clean (byte-identical copies of: libfoo)"],
    )
    rc, lines = MappedLibs.check(executable, "strict", "", "pass")
    assert rc == 1 and lines[-1].startswith("libfoo: ")


def test_check_venv_only_prefix_outside_sys_prefix_is_refused(maps: Path) -> None:
    """A venv-only name mapped from outside sys.prefix is a problem."""
    _map(maps, maps.parent / "a" / "libbar.so")
    rc, lines = MappedLibs.check(executable, "strict", "libbar", "pass")
    assert rc == 1 and lines == [f"libbar from ['{maps.parent / 'a' / 'libbar.so'}']"]


def test_check_failing_setup_prints_the_error_tail(maps: Path) -> None:
    """The setup's traceback is shown, named <setup-code>, ending with the error."""
    rc, lines = MappedLibs.check(executable, "strict", "", "import no_such_module")
    assert rc == 1 and len(lines) <= 5
    assert '  File "<setup-code>", line 1, in <module>' in lines
    assert lines[-1] == "ModuleNotFoundError: No module named 'no_such_module'"


def test_check_missing_python_prints_envs_error(maps: Path, tmp_path: Path) -> None:
    """A python that cannot start: env's message, rc 1."""
    rc, lines = MappedLibs.check(str(tmp_path / "none"), "strict", "", "pass")
    assert rc == 1 and "No such file or directory" in lines[-1]
