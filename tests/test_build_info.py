"""Tests for tuned_common.build_info.BuildInfo and its shell_commands entries.

The ELF files are built here, byte by byte (little-endian ELF64: a header, the section
data, then the section table), so nothing depends on objcopy or on what is installed.
tests/test_common.sh runs the bash functions on objcopy-stamped files; on 2026-12-12 the
old heredocs and this module read 400 real ELF files on a GB10 node identically.
"""

from io import StringIO
from json import loads
from pathlib import Path
from shutil import which
from struct import pack
from subprocess import run

from pytest import mark, raises

from tuned_common.build_info import BuildInfo
from tuned_common.shell_commands import ShellCommands


class _Elf:
    """Writes a minimal little-endian ELF64 file with the named sections."""

    @staticmethod
    def write(path: Path, sections: dict[str, bytes]) -> Path:
        """<path> holding <sections> (name -> content) and a section-name table."""
        names = b"\0" + b"".join(n.encode() + b"\0" for n in [*sections, ".shstrtab"])
        blobs = [*sections.values(), names]
        body, offsets, at = b"", [], 64
        for blob in blobs:
            offsets.append(at + len(body))
            body += blob
        shoff = 64 + len(body)
        headers = [bytes(64)]  # the SHT_NULL entry
        name_at = 1
        for (name, blob), offset in zip(
            [*sections.items(), (".shstrtab", names)], offsets
        ):
            headers.append(
                pack("<IIQQQQIIQQ", name_at, 1, 0, 0, offset, len(blob), 0, 0, 1, 0)
            )
            name_at += len(name) + 1
        ident = b"\x7fELF\x02\x01\x01" + bytes(9)
        header = ident + pack(
            "<HHIQQQIHHHHHH",
            3,
            183,
            1,
            0,
            0,
            shoff,
            0,
            64,
            0,
            0,
            64,
            len(headers),
            len(headers) - 1,
        )
        path.write_bytes(header + body + b"".join(headers))
        return path


def test_json_text_puts_schema_first_and_types_fields() -> None:
    """Dotted names nest; :int, :bool and :null set the JSON type."""
    text = BuildInfo.json_text(
        ["release=r", "fork.dirty:bool=false", "fork.count:int=12", "x:null="]
    )
    assert text == (
        '{"schema":"tuned-build-info/1","release":"r",'
        '"fork":{"dirty":false,"count":12},"x":null}'
    )


def test_json_text_escapes_non_ascii_as_json_does() -> None:
    """ensure_ascii: the stamp is pure ASCII, quotes and backslashes escaped."""
    assert BuildInfo.json_text(['s=a"b\\c', "u=☃"]).endswith(
        '"s":"a\\"b\\\\c","u":"\\u2603"}'
    )


@mark.parametrize(
    "fields,message",
    [
        (["lonely"], "'lonely' is not name=value"),
        (["Bad-Name=1"], "bad field name or type"),
        (["a:float=1"], "bad field name or type"),
        (["n:int=007"], "n is not a canonical integer: '007'"),
        (["b:bool=yes"], "b must be true or false, got 'yes'"),
        (["x=a\nb"], "x contains a control character"),
        (["a=1", "a=2"], "duplicate or conflicting field a"),
        (["a=1", "a.b=2"], "a is both a value and a parent"),
    ],
)
def test_json_text_bad_field_is_refused(fields: list[str], message: str) -> None:
    """Every refusal the heredoc made, with its wording."""
    with raises(ValueError, match=message):
        BuildInfo.json_text(fields)


def test_read_returns_tuned_build_info_section(tmp_path: Path) -> None:
    """The JSON section is returned as stored, trailing NUL and newline removed."""
    stamp = BuildInfo.json_text(["release=r"])
    elf = _Elf.write(
        tmp_path / "a.so",
        {".text": b"\x90" * 8, ".tuned_build_info": stamp.encode() + b"\n\0"},
    )
    assert BuildInfo.read(elf) == stamp


def test_read_wraps_legacy_text_section_as_json(tmp_path: Path) -> None:
    """An older <name>_build_info text section stays readable by the same tooling."""
    elf = _Elf.write(tmp_path / "b.so", {".llama_build_info": b"fork abc, commit 1\n"})
    assert loads(BuildInfo.read(elf)) == {
        "schema": "text",
        "section": ".llama_build_info",
        "text": "fork abc, commit 1",
    }


def test_read_prefers_json_section_over_legacy(tmp_path: Path) -> None:
    """With both sections, the JSON one wins."""
    stamp = BuildInfo.json_text(["release=r"])
    elf = _Elf.write(
        tmp_path / "c.so",
        {".llama_build_info": b"old", ".tuned_build_info": stamp.encode()},
    )
    assert BuildInfo.read(elf) == stamp


@mark.parametrize(
    "content,message",
    [
        (b"#!/bin/sh\n", "not a little-endian ELF64 file"),
        (b"\x7fEL", "not a little-endian ELF64 file"),
        (b"\x7fELF\x01\x01" + bytes(58), "not a little-endian ELF64 file"),
        (b"\x7fELF\x02\x01" + bytes(10), "truncated or corrupt section table"),
    ],
)
def test_read_non_elf_or_truncated_file_is_refused(
    tmp_path: Path, content: bytes, message: str
) -> None:
    """A script, a 32-bit ELF and a cut-off file are refusals, never a traceback."""
    path = tmp_path / "f"
    path.write_bytes(content)
    with raises(ValueError, match=message):
        BuildInfo.read(path)


def test_read_section_that_is_not_json_is_refused(tmp_path: Path) -> None:
    """A .tuned_build_info that does not parse, or is not UTF-8, is an error."""
    for name, blob in (("d.so", b"{not json"), ("e.so", b"\xff\xfe")):
        elf = _Elf.write(tmp_path / name, {".tuned_build_info": blob})
        with raises(ValueError, match="is not valid JSON"):
            BuildInfo.read(elf)


def test_read_elf_without_stamp_is_refused(tmp_path: Path) -> None:
    """An ELF with neither section names both kinds it looked for."""
    elf = _Elf.write(tmp_path / "g.so", {".text": b"\x90"})
    with raises(ValueError, match=r"has no \.tuned_build_info \(or legacy"):
        BuildInfo.read(elf)


def test_mismatches_compares_typed_fields() -> None:
    """Equal fields pass; a wrong or missing one is named with both values."""
    text = BuildInfo.json_text(["release=r", "fork.dirty:bool=false", "n:int=3"])
    assert BuildInfo.mismatches(text, ["release=r", "fork.dirty:bool=false"]) == []
    assert BuildInfo.mismatches(text, ["release=x", "n:int=4", "no.such=y"]) == [
        "field release is 'r', expected 'x'",
        "field n is 3, expected 4",
        "field no.such is None, expected 'y'",
    ]


def test_mismatches_bad_json_or_int_is_refused() -> None:
    """Not JSON, or an expected :int that is no integer: errors, not tracebacks."""
    with raises(ValueError, match="the stamp is not valid JSON"):
        BuildInfo.mismatches("not json", [])
    with raises(ValueError, match="expected n:int is not an integer: 'x'"):
        BuildInfo.mismatches("{}", ["n:int=x"])


def _run(*argv: str) -> tuple[int, str, str]:
    """ShellCommands on in-memory streams: (rc, stdout, stderr)."""
    out, err = StringIO(), StringIO()
    rc = ShellCommands(StringIO(""), out, err).run(list(argv))
    return rc, out.getvalue(), err.getvalue()


def test_command_build_info_json_prints_object_or_refuses() -> None:
    """One line of JSON, or bash's message with rc 1 and nothing on stdout."""
    assert _run("build-info-json", "a=1") == (
        0,
        '{"schema":"tuned-build-info/1","a":"1"}\n',
        "",
    )
    assert _run("build-info-json", "lonely") == (
        1,
        "",
        "ERROR: gpu_tuned_build_info_json: 'lonely' is not name=value.\n",
    )


def test_command_read_build_info_missing_file_is_refused(tmp_path: Path) -> None:
    """An unreadable path is a refusal (bash checks -f first, this is the backstop)."""
    rc, out, err = _run("read-build-info", str(tmp_path / "nope"))
    assert (rc, out) == (1, "")
    assert err.startswith("ERROR: gpu_tuned_read_build_info: ")


def test_command_verify_json_fields_prints_each_wrong_field() -> None:
    """One error line per wrong field, all under the verifier's name, then rc 1."""
    text = BuildInfo.json_text(["release=r", "n:int=3"])
    assert _run("verify-json-fields", text, "release=r") == (0, "", "")
    rc, out, err = _run("verify-json-fields", text, "release=x", "n:int=4")
    assert (rc, out) == (1, "")
    assert err == (
        "ERROR: gpu_tuned_verify_build_info_json: field release is 'r', "
        "expected 'x'.\n"
        "ERROR: gpu_tuned_verify_build_info_json: field n is 3, expected 4.\n"
    )


@mark.parametrize(
    ("package", "override", "section"),
    [
        ("pkg", "", ".pkg_build_info"),
        ("my-pkg.x", "", ".my_pkg_x_build_info"),
        ("é", "", ".___build_info"),
        ("torch", "tuned_build_info", ".tuned_build_info"),
        ("torch", ".tuned_build_info", ".tuned_build_info"),
    ],
)
def test_section_name_follows_tr_or_the_override(
    package: str, override: str, section: str
) -> None:
    """Each non-alphanumeric byte becomes _ (é is two); an override gains a dot."""
    assert BuildInfo.section_name(package, override) == section


def test_section_text_reads_as_bash_command_substitution(tmp_path: Path) -> None:
    """Trailing newlines go, NUL bytes are dropped, other text is kept."""
    elf = _Elf.write(tmp_path / "a.so", {".pkg_build_info": b"pkg v1\0.0\n\n"})
    assert BuildInfo.section_text(elf, ".pkg_build_info") == "pkg v1.0"


def test_section_text_absent_section_or_file_is_none(tmp_path: Path) -> None:
    """No such section, no such file, or not ELF64: None."""
    elf = _Elf.write(tmp_path / "a.so", {".other": b"x"})
    text_file = tmp_path / "t.txt"
    text_file.write_text("not elf\n", encoding="utf-8")
    assert BuildInfo.section_text(elf, ".pkg_build_info") is None
    assert BuildInfo.section_text(tmp_path / "nope", ".pkg_build_info") is None
    assert BuildInfo.section_text(text_file, ".pkg_build_info") is None


def test_command_verify_build_info_ok_line_and_refusals(tmp_path: Path) -> None:
    """The OK line on stdout; each refusal is bash's message with rc 1."""
    elf = _Elf.write(
        tmp_path / "a.so",
        {
            ".pkg_build_info": b"pkg-gb10 build: pkg v1.0 (HW)\n",
            ".empty_build_info": b"",
        },
    )
    assert _run("verify-build-info", str(elf), "pkg", "1.0", "") == (
        0,
        f"OK: {elf}'s .pkg_build_info section: pkg-gb10 build: pkg v1.0 (HW)\n",
        "",
    )
    fn = "ERROR: gpu_tuned_verify_build_info: "
    assert _run("verify-build-info", str(elf), "pkg", "2.0") == (
        1,
        "",
        f"{fn}{elf}'s .pkg_build_info section ('pkg-gb10 build: pkg v1.0 (HW)') "
        "does not mention expected version '2.0' -- wrong/stale binary shipped.\n",
    )
    assert _run("verify-build-info", str(elf), "x", "1.0", "empty_build_info") == (
        1,
        "",
        f"{fn}{elf}'s .empty_build_info section is empty.\n",
    )
    rc, out, err = _run("verify-build-info", str(elf), "other", "1.0")
    assert (rc, out) == (1, "")
    assert err.startswith(f"{fn}{elf} has no .other_build_info section -- ")


_TOOLS = which("gcc") is not None and which("objcopy") is not None


def _shared_object(path: Path) -> Path:
    """A real shared object at <path>, built by gcc, for objcopy to rewrite."""
    source = path.with_suffix(".c")
    source.write_text("int f(void){return 1;}\n", encoding="utf-8")
    run(["gcc", "-shared", "-fPIC", str(source), "-o", str(path)], check=True)
    return path


@mark.skipif(not _TOOLS, reason="needs gcc and objcopy")
def test_embed_replaces_the_stamp_and_reads_back(tmp_path: Path) -> None:
    """A second embed replaces the first; a non-ELF file is False, not a raise."""
    lib = _shared_object(tmp_path / "liba.so")
    assert BuildInfo.embed(lib, BuildInfo.json_text(["release=r1"]))
    assert BuildInfo.embed(lib, BuildInfo.json_text(["release=r2"]))
    assert loads(BuildInfo.read(lib))["release"] == "r2"
    text = tmp_path / "note.so"
    text.write_text("text\n", encoding="utf-8")
    assert not BuildInfo.embed(text, "{}")


# package, release, variant, hardware, cuda arch, cuda tag, cuda version, nvcc ("").
_LIB_ARGS = ("p", "r1", "v", "hw", "121a", "c", "13.4", "")


@mark.skipif(not _TOOLS, reason="needs gcc and objcopy")
def test_command_stamp_lib_json_refuses_before_embedding(tmp_path: Path) -> None:
    """A bad field is the JSON writer's error, and the file is left unstamped."""
    lib = _shared_object(tmp_path / "libb.so")
    rc, out, err = _run("stamp-lib-json", "", str(lib), *_LIB_ARGS, "release=r2")
    assert (rc, out) == (1, "")
    assert err == (
        "ERROR: gpu_tuned_build_info_json: duplicate or conflicting field release.\n"
    )
    with raises(ValueError):
        BuildInfo.read(lib)
    assert _run("stamp-lib-json", "", str(lib), *_LIB_ARGS) == (0, "", "")
    stamp = loads(BuildInfo.read(lib))
    assert (stamp["component"], stamp["arch"], stamp["cuda"]["nvcc"]) == (
        "libb.so",
        "sm_121a",
        "unknown",
    )
