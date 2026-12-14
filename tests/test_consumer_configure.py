"""Tests for CMakeCache.consumer_configure (gpu_tuned_verify_consumer_configure).

cmake is a fake first on PATH: it copies the CMakeLists.txt it is given and its
arguments to FAKE_SEEN, then either prints FAKE_LOG and fails (FAKE_FAIL=1) or writes
FAKE_CACHE as <build>/CMakeCache.txt. tests/test_common.sh runs the real cmake.
"""

from os import environ
from pathlib import Path
from sys import executable

from pytest import MonkeyPatch, fixture

from tuned_common.cmake_cache import CMakeCache

_CMAKE = """
import os, sys
args = sys.argv[1:]
source, build = args[args.index("-S") + 1], args[args.index("-B") + 1]
with open(os.environ["FAKE_SEEN"], "w") as seen:
    seen.write(open(os.path.join(source, "CMakeLists.txt")).read())
    seen.write("\\n".join(args[4:]) + "\\n")
if os.environ.get("FAKE_FAIL") == "1":
    print(os.environ.get("FAKE_LOG", ""))
    sys.exit(1)
os.makedirs(build)
with open(os.path.join(build, "CMakeCache.txt"), "w") as cache:
    cache.write(os.environ.get("FAKE_CACHE", ""))
"""


@fixture
def pkg(tmp_path: Path, monkeypatch: MonkeyPatch) -> Path:
    """A package directory, with the fake cmake first on PATH."""
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    cmake = bin_dir / "cmake"
    cmake.write_text(f"#!{executable}\n{_CMAKE}")
    cmake.chmod(0o755)
    monkeypatch.setenv("PATH", f"{bin_dir}:{environ['PATH']}")
    monkeypatch.setenv("FAKE_SEEN", str(tmp_path / "seen.txt"))
    for name in ("FAKE_FAIL", "FAKE_LOG", "FAKE_CACHE"):
        monkeypatch.delenv(name, raising=False)
    package = tmp_path / "pkg"
    package.mkdir()
    return package


def test_consumer_configure_inside_package_passes(
    pkg: Path, monkeypatch: MonkeyPatch
) -> None:
    """nvtx3_DIR and rmm_DIR inside the package, rapids_logger unset: rc 0, silent."""
    monkeypatch.setenv(
        "FAKE_CACHE",
        f"nvtx3_DIR:PATH={pkg}/lib/cmake/nvtx3\nrmm_DIR:PATH={pkg}/lib/cmake/rmm\n",
    )
    assert CMakeCache.consumer_configure(str(pkg), ["rmm", "raft"], "/a;/b") == (0, [])
    seen = (pkg.parent / "seen.txt").read_text().splitlines()
    assert seen[:4] == [
        "cmake_minimum_required(VERSION 3.26)",
        "project(tuned_consumer CXX)",
        "find_package(rmm REQUIRED CONFIG)",
        "find_package(raft REQUIRED CONFIG)",
    ]
    assert seen[-2:] == [
        f"-DCMAKE_PREFIX_PATH={pkg}",
        "-DCMAKE_IGNORE_PREFIX_PATH=/a;/b",
    ]


def test_consumer_configure_failure_prints_cmakes_output_indented(
    pkg: Path, monkeypatch: MonkeyPatch
) -> None:
    """cmake fails: the ERROR line with the names, then its output, two spaces in."""
    monkeypatch.setenv("FAKE_FAIL", "1")
    monkeypatch.setenv("FAKE_LOG", "CMake Error: nvtx3\n  not found")
    rc, lines = CMakeCache.consumer_configure(str(pkg), ["foo", "bar"], "")
    assert rc == 1
    assert lines == [
        f"ERROR: a consumer cannot configure against {pkg} (find_package foo bar):",
        "  CMake Error: nvtx3",
        "    not found",
    ]


def test_consumer_configure_without_nvtx3_fails(
    pkg: Path, monkeypatch: MonkeyPatch
) -> None:
    """A -NOTFOUND nvtx3_DIR is the never-resolved error; a missing rmm_DIR is fine."""
    monkeypatch.setenv("FAKE_CACHE", "nvtx3_DIR:PATH=nvtx3_DIR-NOTFOUND\n")
    assert CMakeCache.consumer_configure(str(pkg), ["foo"], "") == (
        1,
        [
            f"ERROR: the consumer never resolved nvtx3 from {pkg}; the package does "
            "not ship it."
        ],
    )


def test_consumer_configure_outside_package_names_each_variable(
    pkg: Path, monkeypatch: MonkeyPatch
) -> None:
    """rmm_DIR and rapids_logger_DIR outside the package: one error each, in order."""
    monkeypatch.setenv(
        "FAKE_CACHE",
        f"rapids_logger_DIR:PATH=/x/rl\nnvtx3_DIR:PATH={pkg}/n\nrmm_DIR:PATH=/x/rmm\n",
    )
    rc, lines = CMakeCache.consumer_configure(str(pkg), ["foo"], "")
    assert rc == 1
    assert lines == [
        "ERROR: the consumer resolved rmm_DIR outside the package: /x/rmm",
        "ERROR: the consumer resolved rapids_logger_DIR outside the package: /x/rl",
    ]


def test_consumer_configure_package_is_resolved_physically(
    pkg: Path, monkeypatch: MonkeyPatch
) -> None:
    """A symlinked package directory is compared by its target, as `pwd -P`."""
    link = pkg.parent / "link"
    link.symlink_to(pkg)
    monkeypatch.setenv("FAKE_CACHE", f"nvtx3_DIR:PATH={pkg}/n\n")
    assert CMakeCache.consumer_configure(str(link), ["foo"], "") == (0, [])


def test_consumer_configure_needs_a_directory_and_a_name(pkg: Path) -> None:
    """No package names, or a package that is not a directory: the usage error."""
    usage = (
        "ERROR: gpu_tuned_verify_consumer_configure: need <package-dir> and at least "
        "one package name."
    )
    assert CMakeCache.consumer_configure(str(pkg), [], "") == (1, [usage])
    assert CMakeCache.consumer_configure(str(pkg / "no"), ["foo"], "") == (1, [usage])
