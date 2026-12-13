"""Tests for tuned_common.lib_stamp.LibStamp.

tests/test_common.sh holds the bash specification of gpu_tuned_stamp_lib_json, which
runs on LibStamp through the bridge.
"""

from json import loads
from pathlib import Path
from shutil import which
from subprocess import run

from pytest import mark

from tuned_common.build_info import BuildInfo
from tuned_common.lib_stamp import LibStamp

_TOOLS = which("gcc") is not None and which("objcopy") is not None

_ENV = {
    "GPU_TUNED_VARIANT": "gb10",
    "GPU_TUNED_HW_LABEL": "GB10",
    "GPU_TUNED_CUDA_ARCH": "121a",
    "CUDA_TAG": "cu134",
    "CUDA_VER": "13.4",
}


def test_lib_fields_are_bash_order_and_names() -> None:
    """package, component (base name), release, target fields, nvcc or unknown."""
    assert LibStamp.lib_fields("/s/libx.so", "pkg", "1.0", _ENV, "") == [
        "package=pkg",
        "component=libx.so",
        "release=1.0",
        "variant=gb10",
        "hardware=GB10",
        "arch=sm_121a",
        "cuda.tag=cu134",
        "cuda.version=13.4",
        "cuda.nvcc=unknown",
    ]
    assert LibStamp.lib_fields("libx.so", "p", "r", _ENV, "13.4.92")[-1] == (
        "cuda.nvcc=13.4.92"
    )


def test_nvcc_version_reads_the_v_number(tmp_path: Path) -> None:
    """The V<x.y.z> of the release line; none or no nvcc is ""."""
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    nvcc = bin_dir / "nvcc"
    nvcc.write_text(
        "#!/bin/sh\necho 'nvcc: NVIDIA (R) Cuda compiler driver'\n"
        "echo 'Cuda compilation tools, release 13.4, V13.4.92'\n"
    )
    nvcc.chmod(0o755)
    assert LibStamp.nvcc_version(str(tmp_path)) == "13.4.92"
    nvcc.write_text("#!/bin/sh\necho 'no version here'\n")
    assert LibStamp.nvcc_version(str(tmp_path)) == ""
    assert LibStamp.nvcc_version(str(tmp_path / "none")) == ""


@mark.skipif(not _TOOLS, reason="needs gcc and objcopy")
def test_stamp_embeds_and_reads_back(tmp_path: Path) -> None:
    """The fields, provenance (none outside a repo) and built; a bad field refuses."""
    lib = tmp_path / "libb.so"
    source = tmp_path / "b.c"
    source.write_text("int f(void){return 1;}\n", encoding="utf-8")
    run(["gcc", "-shared", "-fPIC", str(source), "-o", str(lib)], check=True)
    stamper = LibStamp("", tmp_path)
    fields = LibStamp.lib_fields(str(lib), "p", "r1", _ENV, "13.4.92")
    assert stamper.stamp(lib, fields) == (True, [])
    stamp = loads(BuildInfo.read(lib))
    assert (stamp["release"], stamp["cuda"]["nvcc"]) == ("r1", "13.4.92")
    assert "built" in stamp
    assert stamper.stamp(lib, [*fields, "release=r2"]) == (
        False,
        ["ERROR: gpu_tuned_build_info_json: duplicate or conflicting field release."],
    )
    text = tmp_path / "note.so"
    text.write_text("text\n")
    assert stamper.stamp(text, fields) == (False, [])
