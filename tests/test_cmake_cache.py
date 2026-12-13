"""Tests for tuned_common.cmake_cache.CMakeCache and LoaderCheck.resolves_in.

tests/test_common.sh runs the same cases through the bash functions (slice 7 checks,
recorded against the bash bodies before the port).
"""

from pathlib import Path

from pytest import MonkeyPatch

from tuned_common.cmake_cache import CMakeCache
from tuned_common.loader_check import LoaderCheck


def _cache(directory: Path, text: str) -> Path:
    """<directory>/CMakeCache.txt holding <text>."""
    directory.mkdir(parents=True, exist_ok=True)
    cache = directory / "CMakeCache.txt"
    cache.write_text(text, encoding="utf-8")
    return cache


def test_value_is_the_first_matching_line_even_unterminated(tmp_path: Path) -> None:
    """sed -n 's/^K=//p' | head -1 reads an unterminated last line too."""
    cache = _cache(tmp_path, "A:STRING=1\nA:STRING=2\nB:PATH=/b")
    lines = CMakeCache.lines(cache)
    assert CMakeCache.value(lines, "A:STRING") == "1"
    assert CMakeCache.value(lines, "B:PATH") == "/b"
    assert CMakeCache.value(lines, "C:PATH") == ""


def test_inconsistency_no_cache_or_matching_cache_is_none(tmp_path: Path) -> None:
    """No cache yet, or one for this toolkit and source tree, is consistent."""
    assert CMakeCache.inconsistency(str(tmp_path / "none"), "/cuda", "/src") is None
    _cache(
        tmp_path / "b",
        "CMAKE_CUDA_COMPILER:FILEPATH=/cuda/bin/nvcc\n"
        "CMAKE_HOME_DIRECTORY:INTERNAL=/src\n",
    )
    assert CMakeCache.inconsistency(str(tmp_path / "b"), "/cuda", "/src") is None


def test_inconsistency_names_the_other_toolkit_first(tmp_path: Path) -> None:
    """A cache for another toolkit is refused before the source tree is looked at."""
    build = tmp_path / "b"
    _cache(
        build,
        "CMAKE_CUDA_COMPILER:FILEPATH=/old/bin/nvcc\n"
        "CMAKE_HOME_DIRECTORY:INTERNAL=/elsewhere\n",
    )
    assert CMakeCache.inconsistency(str(build), "/cuda", "/src") == (
        f"ERROR: {build}/CMakeCache.txt was configured with /old/bin/nvcc, but "
        f"CUDA_HOME=/cuda. Remove that tree first: rm -rf {build}"
    )


def test_inconsistency_names_the_other_source_tree(tmp_path: Path) -> None:
    """A cache copied from another checkout is refused."""
    build = tmp_path / "b"
    _cache(build, "CMAKE_HOME_DIRECTORY:INTERNAL=/elsewhere\n")
    problem = CMakeCache.inconsistency(str(build), "/cuda", "/src")
    assert problem is not None
    assert "configured for source tree /elsewhere, not /src -- looks copied" in problem


def test_pin_override_nothing_pinned_or_same_directory_is_none(tmp_path: Path) -> None:
    """No pin; the pin itself; a symlink to it: all honoured."""
    (tmp_path / "real").mkdir()
    (tmp_path / "link").symlink_to(tmp_path / "real")
    assert CMakeCache.pin_override("CUB", "", "/anything") is None
    assert (
        CMakeCache.pin_override("CUB", str(tmp_path / "real"), str(tmp_path / "link"))
        is None
    )


def test_pin_override_other_directory_gives_six_lines(tmp_path: Path) -> None:
    """The override message, starting with the pin and what was used."""
    errors = CMakeCache.pin_override("CUB", "/", str(tmp_path))
    assert errors is not None and len(errors) == 6
    assert errors[0] == 'ERROR: explicit -DCUB_DIR="/" was silently overridden by CMake'
    assert errors[1].startswith(f'  (actually resolved to "{tmp_path}").')


def test_pin_override_empty_actual_is_an_override() -> None:
    """readlink -f fails on an empty path, so it never equals a real pin."""
    assert CMakeCache.pin_override("CUB", "/", "") is not None


def test_pin_override_nonexistent_pin_fails_even_if_actual_matches() -> None:
    """A pin naming nothing fails, also where bash's readlink -f compared equal."""
    for actual in ("/none/b", "/none/a"):
        errors = CMakeCache.pin_override("CUB", "/none/a", actual)
        assert errors is not None
        assert errors[0] == (
            'ERROR: explicit -DCUB_DIR="/none/a" does not exist, so CMake cannot '
            "have used it"
        )


def test_pin_override_broken_symlink_pin_fails(tmp_path: Path) -> None:
    """A symlink to nowhere is a pin to a path that does not exist."""
    (tmp_path / "pin").symlink_to(tmp_path / "gone")
    assert (
        CMakeCache.pin_override("CUB", str(tmp_path / "pin"), str(tmp_path)) is not None
    )


def test_pip_entries_names_each_entry_then_note_and_remedy(tmp_path: Path) -> None:
    """Cache order, CMAKE_ and SWIG_DIR skipped, the nvtx3 note, the remedy last."""
    cache = _cache(
        tmp_path,
        "nvtx3_DIR:PATH=/sp/a/nvtx3\nrmm_ROOT:PATH=/sp\nCMAKE_X_DIR:PATH=/sp/x\n"
        "SWIG_DIR:PATH=/sp/swig\nok_DIR:PATH=/spX/y\n",
    )
    errors = CMakeCache.pip_entries(cache, "/sp;;/other")
    assert errors[:2] == [
        "ERROR: CMake resolved nvtx3_DIR from a pip wheel: /sp/a/nvtx3",
        "ERROR: CMake resolved rmm_ROOT from a pip wheel: /sp",
    ]
    assert "NOT the tuned copy" in errors[2]
    assert errors[-1].startswith("  Remove the wheel")
    assert len(errors) == 6


def test_pip_entries_no_nvtx3_from_pip_means_no_note(tmp_path: Path) -> None:
    """Only an nvtx3 from a wheel gets the note."""
    cache = _cache(tmp_path, "nvtx3_DIR:PATH=/opt/n\nrmm_DIR:PATH=/sp/r\n")
    errors = CMakeCache.pip_entries(cache, "/sp")
    assert len(errors) == 2
    assert not any("NOT the tuned" in error for error in errors)


def test_pip_entries_nothing_ignored_is_clean(tmp_path: Path) -> None:
    """With no prefixes to ignore, nothing is from a wheel."""
    cache = _cache(tmp_path, "nvtx3_DIR:PATH=/sp/a\n")
    assert CMakeCache.pip_entries(cache, "") == []


def _ldd(tmp_path: Path, monkeypatch: MonkeyPatch, output: str, rc: int = 0) -> Path:
    """A stub ldd on PATH printing <output> (and LD_LIBRARY_PATH to ldd.env)."""
    stubs = tmp_path / "stubs"
    stubs.mkdir()
    (tmp_path / "ldd.out").write_text(output, encoding="utf-8")
    ldd = stubs / "ldd"
    ldd.write_text(
        "#!/bin/sh\n"
        f'printf "%s" "$LD_LIBRARY_PATH" > "{tmp_path}/ldd.env"\n'
        f'cat "{tmp_path}/ldd.out"\necho "a warning" >&2\nexit {rc}\n',
        encoding="utf-8",
    )
    ldd.chmod(0o755)
    monkeypatch.setenv("PATH", f"{stubs}:/usr/bin:/bin")
    return tmp_path


def test_resolves_in_inside_passes_and_sets_ld_library_path(
    tmp_path: Path, monkeypatch: MonkeyPatch
) -> None:
    """The package's lib dirs, then the extra entries, are first."""
    pkg = tmp_path / "pkg"
    _ldd(tmp_path, monkeypatch, f"\tlibfoo.so.1 => {pkg}/lib/libfoo.so.1 (0x1)\n")
    assert LoaderCheck.resolves_in(str(pkg), "/x/elf", ["^libfoo"], "/t/lib") == []
    env = (tmp_path / "ldd.env").read_text(encoding="utf-8")
    assert env == f"{pkg}/lib:{pkg}/lib64:/t/lib"


def test_resolves_in_reports_outside_and_unlisted(
    tmp_path: Path, monkeypatch: MonkeyPatch
) -> None:
    """One error per failing pattern; the name is matched, not the path."""
    _ldd(tmp_path, monkeypatch, "\tlibbar.so => /usr/lib/libbar.so (0x2)\n")
    errors = LoaderCheck.resolves_in("/pkg", "/x/elf", ["^libbar", "usr/lib"], "")
    assert errors == [
        "ERROR: gpu_tuned_verify_resolves_in: elf: '^libbar' resolves outside /pkg: "
        "\tlibbar.so => /usr/lib/libbar.so (0x2)",
        "ERROR: gpu_tuned_verify_resolves_in: elf does not list a library matching "
        "'usr/lib'.",
    ]


def test_resolves_in_failing_ldd_lists_nothing(
    tmp_path: Path, monkeypatch: MonkeyPatch
) -> None:
    """ldd's own message is part of the listing but names no library."""
    _ldd(tmp_path, monkeypatch, "\tnot a dynamic executable\n", rc=1)
    errors = LoaderCheck.resolves_in("/pkg", "/x/elf", ["^libfoo"], "")
    assert errors == [
        "ERROR: gpu_tuned_verify_resolves_in: elf does not list a library matching "
        "'^libfoo'."
    ]


def test_ignored_pip_prefixes_globs_as_bash(tmp_path: Path) -> None:
    """python* site-packages, then each package with lib*/cmake or share/cmake."""
    site = tmp_path / "home" / ".local" / "lib" / "python3.14" / "site-packages"
    for sub in (
        "b/lib64/cmake",
        "a/share",
        ".hid/lib/cmake",
        "plain/include",
        "c/libz",
    ):
        (site / sub).mkdir(parents=True)
    (site / "a" / "share" / "cmake").write_text("", encoding="utf-8")
    (site / "c" / "libz" / "cmake").symlink_to("/nonexistent")
    (site / "link").symlink_to(site / "b")
    (site / "file").write_text("", encoding="utf-8")
    (tmp_path / "home" / ".local" / "lib" / "notpython").mkdir()
    prefixes = CMakeCache.ignored_pip_prefixes(str(tmp_path / "home"), "")
    assert prefixes == [str(site)] + [str(site / n) for n in ("a", "b", "c", "link")]


def test_ignored_pip_prefixes_venv_comes_after_home(tmp_path: Path) -> None:
    """The venv's site-packages follow the user's; empty inputs add nothing."""
    home = tmp_path / "home" / ".local" / "lib" / "python3.14" / "site-packages"
    venv = tmp_path / "venv" / "lib" / "python3.14" / "site-packages"
    home.mkdir(parents=True)
    venv.mkdir(parents=True)
    assert CMakeCache.ignored_pip_prefixes(
        str(tmp_path / "home"), str(tmp_path / "venv")
    ) == [str(home), str(venv)]
    assert CMakeCache.ignored_pip_prefixes("", "") == []


def test_clashing_wheels_first_listing_dist_info_decides(tmp_path: Path) -> None:
    """The first *.dist-info listing <pkg>/ owns it, clash or not."""
    site = tmp_path / "site-packages"
    for name, record in (
        ("aaa-1.dist-info", "rmm/a.py,,\n"),
        ("libkvikio_cu13-26.12.dist-info", "kv/x,,\n"),
        ("librmm-2.dist-info", "rmm/y,,\nzz/z,,\n"),
    ):
        (site / name).mkdir(parents=True)
        (site / name / "RECORD").write_text(record, encoding="utf-8")
    prefixes = [str(site)] + [str(site / p) for p in ("kv", "rmm", "zz")]
    assert CMakeCache.clashing_wheels(prefixes, "") == ["libkvikio_cu13", "librmm"]
    assert CMakeCache.clashing_wheels(prefixes, "^aaa") == ["aaa"]
    assert CMakeCache.clashing_wheels(prefixes, "(") == []


def test_clash_warning_has_the_nvtx3_note_only_for_librmm() -> None:
    """librmm adds the nvtx3 note; the remove command names every wheel."""
    assert CMakeCache.clash_warning([]) == []
    plain = CMakeCache.clash_warning(["libcuvs_cu13"])
    assert not any(line.startswith("nvtx3: librmm") for line in plain)
    assert "    python3 -m pip uninstall -y libcuvs_cu13" in plain
    assert plain[0] == "" and plain[1] == "#" * 80 and plain[-1] == ""
    noted = CMakeCache.clash_warning(["librmm_cu13", "libkvikio"])
    assert any(line.startswith("nvtx3: librmm") for line in noted)
    assert "    python3 -m pip uninstall -y librmm_cu13 libkvikio" in noted
