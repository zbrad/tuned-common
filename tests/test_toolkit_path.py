"""Tests for ToolkitSpec.check_path, the toolkit PATH gate (gpu_tuned_check_toolkit_path).

Toolkits are fake trees under tmp_path: <name>/bin/nvcc, executable. The
update-alternatives link is a tmp_path symlink too, so the host's /usr/local/cuda is
never read. tests/test_common.sh holds the bash specification.
"""

from pathlib import Path

from pytest import fixture

from tuned_common.toolkit_spec import ToolkitSpec

_FN = "gpu_tuned_check_toolkit_path"


@fixture
def tk(tmp_path: Path) -> Path:
    """Toolkits a and b, a non-executable nvcc, and alternatives -> b."""
    for name in ("a", "b"):
        (tmp_path / name / "bin").mkdir(parents=True)
        nvcc = tmp_path / name / "bin" / "nvcc"
        nvcc.write_text("#!/bin/sh\n")
        nvcc.chmod(0o755)
    (tmp_path / "noexec").mkdir()
    (tmp_path / "noexec" / "nvcc").write_text("x\n")
    (tmp_path / "alt").symlink_to(tmp_path / "b")
    return tmp_path


def _gate(tk: Path, home: str, first: str, path: str, strict: bool = False) -> tuple:
    """check_path's (rc, lines) with the fixture's alternatives link."""
    return ToolkitSpec.check_path(home, first, path, strict, str(tk / "alt"))


def test_check_path_home_toolkit_only_is_silent(tk: Path) -> None:
    """The first and only nvcc is CUDA_HOME's: rc 0, nothing printed."""
    home = str(tk / "a")
    assert _gate(tk, home, f"{home}/bin/nvcc", f"{home}/bin:/usr/bin") == (0, [])


def test_check_path_other_toolkit_later_warns_and_notes(tk: Path) -> None:
    """Another toolkit's nvcc later on PATH: a warning, then where alternatives points."""
    home, other = str(tk / "a"), str(tk / "b")
    rc, lines = _gate(tk, home, f"{home}/bin/nvcc", f"{home}/bin::{other}/bin")
    assert rc == 0
    assert lines == [
        f"WARNING: {_FN}: PATH also holds an nvcc from another toolkit (shadowed by "
        f"{home}/bin): {other}/bin -> {other}/bin/nvcc",
        f"note: {tk}/alt (update-alternatives) points at {other}; this build uses "
        f"{home}.",
    ]


def test_check_path_strict_makes_the_warning_a_failure(tk: Path) -> None:
    """GPU_TUNED_STRICT_TOOLKIT_PATH=1: the same lines, rc 1."""
    home, other = str(tk / "a"), str(tk / "b")
    rc, lines = _gate(tk, home, f"{home}/bin/nvcc", f"{home}/bin:{other}/bin", True)
    assert rc == 1 and lines[0].startswith(f"WARNING: {_FN}:")


def test_check_path_alternatives_at_home_is_not_noted(tk: Path) -> None:
    """With alternatives pointing at CUDA_HOME's toolkit there is no note line."""
    home, other = str(tk / "b"), str(tk / "a")
    rc, lines = _gate(tk, home, f"{home}/bin/nvcc", f"{home}/bin:{other}/bin")
    assert rc == 0 and len(lines) == 1


def test_check_path_other_toolkit_first_is_refused(tk: Path) -> None:
    """The first nvcc is another toolkit's: the error names it and its target."""
    home, other = str(tk / "a"), str(tk / "b")
    first = f"{other}/bin/nvcc"
    assert _gate(tk, home, first, f"{other}/bin:{home}/bin") == (
        1,
        [
            f"ERROR: {_FN}: the first nvcc on PATH is {first} ({first}), not under "
            f"CUDA_HOME {home}."
        ],
    )


def test_check_path_without_nvcc_is_refused(tk: Path) -> None:
    """No nvcc the shell resolves: the error names CUDA_HOME's bin."""
    home = str(tk / "a")
    assert _gate(tk, home, "", "/usr/bin") == (
        1,
        [f"ERROR: {_FN}: no nvcc on PATH; expected {home}/bin first."],
    )


def test_check_path_unresolvable_home_fails_silently(tk: Path) -> None:
    """A CUDA_HOME readlink -f cannot resolve: rc 1, nothing printed, as bash."""
    home = str(tk / "nope" / "x" / "y")
    assert _gate(tk, home, str(tk / "a" / "bin" / "nvcc"), "/usr/bin") == (1, [])


def test_check_path_non_executable_nvcc_is_skipped(tk: Path) -> None:
    """A non-executable nvcc further down PATH is not another toolkit."""
    home = str(tk / "a")
    path = f"{home}/bin:{tk / 'noexec'}"
    assert _gate(tk, home, f"{home}/bin/nvcc", path) == (0, [])


def test_check_path_symlinked_home_matches_its_target(tk: Path) -> None:
    """CUDA_HOME through a symlink is compared resolved, as readlink -f does."""
    (tk / "link").symlink_to(tk / "a")
    first = str(tk / "a" / "bin" / "nvcc")
    assert _gate(tk, str(tk / "link"), first, str(tk / "a" / "bin")) == (0, [])
