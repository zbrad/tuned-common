"""Tests for tuned_common.loader_check.LoaderCheck.

readelf and ldd are fakes on PATH that print a prepared listing, as tests/test_common.sh
fakes ldd; the bash specification of both checks is there.
"""

from os import environ
from pathlib import Path
from sys import executable

from pytest import MonkeyPatch, fixture

from tuned_common.loader_check import LoaderCheck


@fixture
def listing(tmp_path: Path, monkeypatch: MonkeyPatch) -> Path:
    """The file fake readelf and ldd print; they record LD_LIBRARY_PATH beside it."""
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    out = tmp_path / "listing"
    for tool in ("readelf", "ldd"):
        script = bin_dir / tool
        script.write_text(
            f"#!{executable}\n"
            "from os import environ\n"
            "from sys import stdout\n"
            f"open({str(tmp_path / 'env')!r}, 'w').write("
            "environ.get('LD_LIBRARY_PATH', ''))\n"
            f"stdout.buffer.write(open({str(out)!r}, 'rb').read())\n"
        )
        script.chmod(0o755)
    monkeypatch.setenv("PATH", f"{bin_dir}:{environ['PATH']}")
    return out


def test_runpath_unversioned_paths_are_named(listing: Path) -> None:
    """/usr/local/cuda and /usr/local/cuda-13 fail; a full version or cudax does not."""
    listing.write_text(
        " 0x1d (RUNPATH)  Library runpath: "
        "[$ORIGIN:/usr/local/cuda/lib64:/usr/local/cuda-13.4/lib64:/usr/local/cudax:"
        "/usr/local/cuda-13]\n"
    )
    assert LoaderCheck.unversioned_runpath("/x/libf.so") == (
        "ERROR: /x/libf.so has an unversioned CUDA path in its RUNPATH: "
        "/usr/local/cuda/lib64\n/usr/local/cuda-13"
    )


def test_runpath_versioned_or_none_passes(listing: Path) -> None:
    """A toolkit-versioned RPATH, an unterminated last line, or no RUNPATH at all."""
    listing.write_text(" 0xf (RPATH)  Library rpath: [/usr/local/cuda-13.4/lib64]")
    assert LoaderCheck.unversioned_runpath("/x/a.so") is None
    listing.write_text(" 0x1 (NEEDED)  Shared library: [libc.so.6]\n")
    assert LoaderCheck.unversioned_runpath("/x/a.so") is None


def test_runpath_unterminated_last_line_is_read(listing: Path) -> None:
    """sed reads a last line without a newline, so it is checked."""
    listing.write_text(" (RUNPATH) Library runpath: [/usr/local/cuda]")
    assert LoaderCheck.unversioned_runpath("a.so") is not None


def test_toolkit_libs_cuda_runtime_outside_cuda_home(
    listing: Path, tmp_path: Path, monkeypatch: MonkeyPatch
) -> None:
    """libcudart elsewhere, and any library from another /usr/local/cuda* tree.

    Paths resolve to themselves here, so the host's /usr/local/cuda* links do not
    matter.
    """
    monkeypatch.setattr("tuned_common.loader_check.realpath", lambda path: path)
    monkeypatch.setattr("tuned_common.loader_check.isdir", lambda path: True)
    home = tmp_path / "cuda-99.9"
    (home / "lib").mkdir(parents=True)
    (home / "lib/libcudart.so.99").touch()
    listing.write_text(
        f"\tlibcudart.so.99 => {home}/lib/libcudart.so.99 (0x1)\n"
        "\tlibcublasLt.so.13 => /usr/local/cuda-13.0/lib64/libcublasLt.so.13 (0x2)\n"
        "\tlibnvrtc.so.13 => /usr/local/cuda-13.0/lib64/libnvrtc.so.13 (0x3)\n"
        "\tlibfoo.so => not found\n"
        "\tlinux-vdso.so.1 (0x4)\n"
    )
    errors = LoaderCheck.toolkit_libs("/b/libx.so", str(home), "/tk/lib")
    assert errors == [
        "ERROR: libx.so: libcublasLt.so.13 resolves to "
        f"/usr/local/cuda-13.0/lib64/libcublasLt.so.13, not under {home}.",
        "ERROR: libx.so: libnvrtc.so.13 resolves to "
        f"/usr/local/cuda-13.0/lib64/libnvrtc.so.13, a different CUDA tree than "
        f"{home}.",
    ]
    assert (tmp_path / "env").read_text() == "/tk/lib"


def test_toolkit_libs_missing_directory_resolves_to_nothing(
    listing: Path, tmp_path: Path
) -> None:
    """readlink -f prints nothing for a path whose directory is missing; an
    unterminated last line is not read, as with `while read`."""
    listing.write_text(
        "\tlibcudart.so.99 => /no/such/dir/libcudart.so.99 (0x1)\n"
        "\tlibcudart.so.99 => /usr/local/cuda-13.0/lib64/libcudart.so.13 (0x1)"
    )
    errors = LoaderCheck.toolkit_libs("a.so", str(tmp_path), "/l")
    assert errors == [
        f"ERROR: a.so: libcudart.so.99 resolves to , not under {tmp_path}."
    ]
