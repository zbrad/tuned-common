"""Tests for tuned_common.cuda_check.CudaCheck.

cuobjdump, objdump, dpkg and dpkg-query are fakes on PATH that print a prepared
answer; sort and readlink are the real ones. tests/test_common.sh holds the bash
specification of the same checks.
"""

from os import environ
from pathlib import Path
from sys import executable

from pytest import MonkeyPatch, fixture, mark

from tuned_common.cuda_check import CudaCheck


class _Tools:
    """Fake tools that print the file <answers>/<tool> holds."""

    def __init__(self, root: Path) -> None:
        """Install the fakes under <root>/bin."""
        self.answers = root / "answers"
        self.answers.mkdir()
        self.bin = root / "bin"
        self.bin.mkdir()
        for tool in ("cuobjdump", "objdump", "dpkg", "dpkg-query"):
            script = self.bin / tool
            script.write_text(
                f"#!{executable}\n"
                "from pathlib import Path\nfrom sys import exit, stdout\n"
                f"answer = Path({str(self.answers / tool)!r})\n"
                "if not answer.exists():\n    exit(1)\n"
                "stdout.write(answer.read_text())\n"
            )
            script.chmod(0o755)

    def answer(self, tool: str, text: str) -> None:
        """What <tool> prints from now on."""
        (self.answers / tool).write_text(text)


@fixture
def tools(tmp_path: Path, monkeypatch: MonkeyPatch) -> _Tools:
    """The fakes, first on PATH."""
    made = _Tools(tmp_path)
    monkeypatch.setenv("PATH", f"{made.bin}:{environ['PATH']}")
    return made


@fixture
def lib(tmp_path: Path) -> str:
    """A file to check (its contents do not matter to the fakes)."""
    path = tmp_path / "libx.so"
    path.write_text("x")
    return str(path)


def test_arch_single_matching_target_passes(tools: _Tools, lib: str) -> None:
    """One sm_121a cubin, asked for as 12.1a: the OK line on stdout."""
    tools.answer(
        "cuobjdump", "ELF file 1: a.sm_121a.cubin\nELF file 2: b.sm_121a.cubin\n"
    )
    assert CudaCheck.arch(lib, "12.1a") == (
        0,
        [
            (
                True,
                f"OK: {lib} confirmed single-arch sm_121a (matches requested sm_121a)",
            )
        ],
    )


def test_arch_wrong_multiple_or_no_targets_fail(tools: _Tools, lib: str) -> None:
    """Another arch, several archs (sorted, space-ended), or no cubins at all."""
    tools.answer("cuobjdump", "ELF file 1: a.sm_120.cubin\n")
    assert CudaCheck.arch(lib, "121a")[1][0][1].endswith(
        "is not built for sm_121a (found: sm_120)."
    )
    tools.answer("cuobjdump", "x.sm_90.cubin\ny.sm_121a.cubin\nz.sm_90.cubin\n")
    assert "(sm_121a sm_90 ) -- this is supposed" in CudaCheck.arch(lib, "90")[1][0][1]
    tools.answer("cuobjdump", "")
    assert CudaCheck.arch(lib, "90")[1][0][1].endswith(
        "no embedded cubins in " + lib + " at all."
    )


def test_arch_missing_file_or_tool(lib: str, monkeypatch: MonkeyPatch) -> None:
    """No file; no cuobjdump on PATH."""
    assert CudaCheck.arch("/no/such", "90")[0] == 1
    monkeypatch.setenv("PATH", "/nonexistent")
    assert "cuobjdump not found on PATH" in CudaCheck.arch(lib, "90")[1][0][1]


@mark.parametrize(
    "expected,rc,stream", [("13.4", 0, True), ("13", 0, True), ("12.8", 1, False)]
)
def test_cuda_compat_compares_runtime_major(
    tools: _Tools, lib: str, expected: str, rc: int, stream: bool
) -> None:
    """Only the major of the NEEDED libcudart counts."""
    tools.answer("objdump", "  NEEDED   libcudart.so.13\n  NEEDED   libc.so.6\n")
    found_rc, lines = CudaCheck.cuda_compat(lib, expected)
    assert (found_rc, lines[0][0]) == (rc, stream)


def test_cuda_compat_without_cudart_warns(tools: _Tools, lib: str) -> None:
    """No libcudart NEEDED entry: a warning and success."""
    tools.answer("objdump", "  NEEDED   libc.so.6\n")
    rc, lines = CudaCheck.cuda_compat(lib, "13.4")
    assert rc == 0 and lines[0][1].startswith("WARNING: ")


@mark.parametrize(
    "minimum,rc", [("3.4.0", 0), ("3.5.0", 0), ("3.5.1", 1), ("3.4", 0), ("4", 1)]
)
def test_cccl_version_against_minimum(tmp_path: Path, minimum: str, rc: int) -> None:
    """Compared field by field, missing minimum fields read as 0."""
    (tmp_path / "cccl-version.json").write_text('{ "major" : 3, "minor":5,"patch":0}')
    found_rc, lines = CudaCheck.cccl_version(str(tmp_path), minimum)
    assert found_rc == rc
    assert len(lines) == (5 if rc else 1)


def test_cccl_version_missing_or_unparsable_warns(tmp_path: Path) -> None:
    """No file, or a field missing: a warning and success."""
    assert CudaCheck.cccl_version(str(tmp_path), "3.4.0")[1][0][1].startswith(
        "WARNING: gpu_tuned_verify_cccl_version: no cccl-version.json"
    )
    (tmp_path / "cccl-version.json").write_text('{"major":3,"minor":5}')
    rc, lines = CudaCheck.cccl_version(str(tmp_path), "3.4.0")
    assert rc == 0 and "could not parse" in lines[0][1]


def test_cccl_toolkit_match_major_minor_and_strict(tmp_path: Path) -> None:
    """Same version: OK; another minor: a warning, fatal when strict; another
    major: fatal, naming CUDA_HOME."""
    dep = tmp_path / "CUDA/v13.3/lib/cmake/cub"
    dep.mkdir(parents=True)
    pair = [str(dep), "CUB"]
    assert CudaCheck.cccl_toolkit_match(pair, "13.3", "", False)[1][0][0]
    rc, lines = CudaCheck.cccl_toolkit_match(pair, "13.4", "", False)
    assert rc == 0 and lines[0][1].startswith("WARNING: CUB resolved to CUDA 13.3")
    assert CudaCheck.cccl_toolkit_match(pair, "13.4", "", True)[0] == 1
    rc, lines = CudaCheck.cccl_toolkit_match(pair, "12.9", "", False)
    assert rc == 1 and "(CUDA_HOME=<unset>) -- MAJOR" in lines[0][1]


def test_cccl_toolkit_match_no_dir_or_version_is_a_note(tmp_path: Path) -> None:
    """Nothing to compare: a NOTE and success."""
    assert CudaCheck.cccl_toolkit_match(["", "CCCL"], "13.4", "", False)[0] == 0
    rc, lines = CudaCheck.cccl_toolkit_match([str(tmp_path), "CCCL"], "13", "", False)
    assert rc == 0 and "could not extract a CUDA version" in lines[0][1]


def test_bundled_flavor_other_cuda_is_refused(tools: _Tools, lib: str) -> None:
    """A file owned by a +cuda13.3 package, bundled for 13.4."""
    tools.answer("dpkg", f"libnccl2:arm64: {lib}\n")
    tools.answer("dpkg-query", "2.30.1-1+cuda13.3")
    rc, lines = CudaCheck.bundled_flavor("13.4", [lib])
    assert rc == 1
    assert "belongs to libnccl2 2.30.1-1+cuda13.3, built for CUDA 13.3" in lines[0][1]
    assert CudaCheck.bundled_flavor("13.3", [lib]) == (0, [])


def test_bundled_flavor_unowned_file_or_bad_version(tools: _Tools, lib: str) -> None:
    """No owning package is not judged; a bad <cuda-version> is refused."""
    assert CudaCheck.bundled_flavor("13.4", [lib]) == (0, [])
    assert CudaCheck.bundled_flavor("13", [lib])[0] == 1
