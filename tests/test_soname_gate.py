"""Tests for tuned_common.soname_gate.SonameGate.

patchelf and cuobjdump are fakes on PATH. A "library" is a file whose text starts with
ELF (anything else is not an ELF: patchelf fails on it); DEVICE in it means device code,
NOCLASS means cuobjdump cannot tell. <lib>.needed and <lib>.soname, kept outside the
stage, hold what patchelf prints. tests/test_common.sh holds the bash specification,
run against real gcc/nvcc-built libraries.
"""

from os import environ
from pathlib import Path
from sys import executable
from typing import Optional

from pytest import MonkeyPatch, fixture, mark

from tuned_common.soname_gate import SonameGate

_PATCHELF = """
from pathlib import Path
from sys import argv, exit
option, path = argv[1], Path(argv[2])
if not path.read_text().startswith("ELF"):
    exit(1)
meta = Path(META) / path.name
key = {"--print-needed": ".needed", "--print-soname": ".soname"}[option]
side = meta.with_name(path.name + key)
print(side.read_text(), end="") if side.exists() else None
"""

_CUOBJDUMP = """
from pathlib import Path
from sys import argv
option, text = argv[1], Path(argv[2]).read_text()
if "NOCLASS" in text:
    print("cuobjdump fatal: weird file")
elif "DEVICE" in text and option == "--list-elf":
    print("ELF file    1: x.sm_121a.cubin")
elif "DEVICE" not in text:
    print("cuobjdump info    : File 'x' does not contain device code")
"""


class _Stage:
    """A stage directory of fake libraries, with their patchelf answers beside it."""

    def __init__(self, root: Path) -> None:
        """An empty stage under <root>."""
        self.dir = root / "stage"
        self.dir.mkdir()
        self.meta = root / "meta"
        self.meta.mkdir()

    def lib(
        self,
        name: str,
        body: str = "ELF",
        needed: tuple[str, ...] = (),
        soname: str = "",
    ) -> str:
        """Add <name>; its path."""
        (self.dir / name).write_text(body)
        if needed:
            (self.meta / f"{name}.needed").write_text("".join(f"{n}\n" for n in needed))
        if soname:
            (self.meta / f"{name}.soname").write_text(f"{soname}\n")
        return str(self.dir / name)

    def files(self) -> list[str]:
        """The stage's entries, as the shell's glob would pass them (C order here)."""
        return sorted(str(path) for path in self.dir.iterdir())


@fixture
def stage(tmp_path: Path, monkeypatch: MonkeyPatch) -> _Stage:
    """A stage, with fake patchelf and cuobjdump first on PATH."""
    made = _Stage(tmp_path)
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    for tool, body in (("patchelf", _PATCHELF), ("cuobjdump", _CUOBJDUMP)):
        script = bin_dir / tool
        script.write_text(f"#!{executable}\nMETA = {str(made.meta)!r}\n{body}")
        script.chmod(0o755)
    monkeypatch.setenv("PATH", f"{bin_dir}:{environ['PATH']}")
    return made


@mark.parametrize("body,code", [("ELF DEVICE", 0), ("ELF", 1), ("ELF NOCLASS", 2)])
def test_has_device_code_classifies_by_contents(
    stage: _Stage, body: str, code: int
) -> None:
    """Device code, none, or cannot tell (with cuobjdump's first line)."""
    found, message = SonameGate("").has_device_code(stage.lib("libx.so", body))
    assert found == code
    assert (message is None) == (code != 2)
    if code == 2:
        assert message is not None and message.endswith(": cuobjdump fatal: weird file")


def test_has_device_code_missing_file_or_tool(stage: _Stage) -> None:
    """No such file; a CUDA_HOME without cuobjdump is a failure, not a no."""
    assert SonameGate("").has_device_code("/no/such")[0] == 2
    code, message = SonameGate("/nonexistent").has_device_code(stage.lib("libx.so"))
    assert code == 2 and message is not None and "cuobjdump not found" in message


def test_mark_for_device_code_and_transitive_variant(stage: _Stage) -> None:
    """Device code, or a NEEDED name already carrying the variant: both axes."""
    gate = SonameGate("")
    assert gate.mark_for(stage.lib("libd.so", "ELF DEVICE"), "gb10", "cu135")[0] == (
        "-gb10-cu135"
    )
    wrapper = stage.lib("libw.so", needed=("libd-gb10-cu135.so.1",))
    assert gate.mark_for(wrapper, "gb10", "cu135")[0] == "-gb10-cu135"
    assert gate.mark_for(stage.lib("libh.so"), "gb10", "cu135")[0] == "-cu135"


def test_mark_for_bad_arguments_are_refused(stage: _Stage) -> None:
    """A bad variant or toolkit: no mark, the bash function's message."""
    mark, said = SonameGate("").mark_for(stage.lib("libh.so"), "GB10", "cu135")
    assert mark == ""
    assert said == [
        (
            False,
            "ERROR: gpu_tuned_so_mark_for: need <elf> <variant> <cuNNN>, got 'GB10' "
            "'cu135'.",
        )
    ]


def test_verify_axes_good_stage_passes(stage: _Stage) -> None:
    """Right marks in names and SONAMEs; non-ELF, system and kept files are skipped."""
    stage.lib("libd-gb10-cu135.so.1", "ELF DEVICE", soname="libd-gb10-cu135.so.1")
    stage.lib("libh-cu135.so", soname="libh-cu135.so")
    stage.lib("libtext.so", "text")
    stage.lib("libssl.so.3")
    stage.lib("libkeep.so")
    manifest = stage.meta / "system"
    manifest.write_text("libssl.so.3\n")
    target = ["gb10", "cu135", str(manifest)]
    assert SonameGate("").verify_axes(
        str(stage.dir), stage.files(), target, "^libkeep"
    ) == (True, [])


def test_verify_axes_violations_in_file_order(stage: _Stage) -> None:
    """Missing marks, a host library carrying the variant, a stale SONAME and a
    library that cannot be classified, ERROR before its VIOLATION."""
    stage.lib("liba.so", "ELF DEVICE")
    stage.lib("libb-gb10-cu135.so")
    stage.lib("libc-cu135.so", soname="libc.so")
    stage.lib("libd.so", "ELF NOCLASS")
    passed, lines = SonameGate("").verify_axes(
        str(stage.dir), stage.files(), ["gb10", "cu135", "-"], ""
    )
    assert not passed
    texts = [text for _, text in lines]
    assert texts[0] == (
        "VIOLATION: liba.so must end in '-gb10-cu135' before .so (it has device "
        "code: variant and toolkit)."
    )
    assert texts[1].startswith("VIOLATION: libb-gb10-cu135.so has no device code")
    assert texts[2] == (
        "VIOLATION: libc-cu135.so has SONAME 'libc.so', which does not end in "
        "'-cu135' before .so."
    )
    assert texts[3].startswith("ERROR: gpu_tuned_so_has_device_code: cuobjdump could")
    assert texts[4] == (
        "VIOLATION: libd.so cannot be classified, so its name cannot be checked."
    )


def test_verify_axes_missing_stage_or_manifest(stage: _Stage) -> None:
    """Both are refused before any file is looked at."""
    assert SonameGate("").verify_axes("/no/stage", [], ["gb10", "cu135", "-"], "")[
        1
    ] == [
        (False, "ERROR: gpu_tuned_verify_so_axes: no such stage directory: /no/stage")
    ]
    lines = SonameGate("").verify_axes(str(stage.dir), [], ["g", "cu1", "/no/m"], "")[1]
    assert lines[0][1].endswith("no such system manifest: /no/m")


def test_verify_unique_identities_and_closure(stage: _Stage) -> None:
    """Untuned names, a renamed file with the old SONAME, and needed names that are
    missing, marked or assumed present."""
    stage.lib("libplain.so.1", soname="libplain.so.1")
    stage.lib("libr-tuned.so", soname="libr.so", needed=("libgone-tuned.so",))
    stage.lib(
        "libok-tuned.so",
        soname="libok-tuned.so",
        needed=("libr-tuned.so", "libc.so.6", "libweird.so"),
    )
    passed, lines = SonameGate.verify_unique(
        str(stage.dir), stage.files(), "-", ["", r"^libc\.so", "-tuned"]
    )
    assert not passed
    assert [text for _, text in lines] == [
        "VIOLATION: libok-tuned.so needs libweird.so, which is neither in the stage "
        "nor assumed present on the target.",
        "VIOLATION: libplain.so.1 is not tuned, not kept and not a recorded system "
        "library: it would ship under a shared identity (SONAME 'libplain.so.1').",
        "VIOLATION: libr-tuned.so is renamed but its SONAME is 'libr.so'.",
        "VIOLATION: libr-tuned.so needs libgone-tuned.so, which is not in the stage.",
    ]


def test_verify_unique_invalid_pattern_matches_nothing(stage: _Stage) -> None:
    """An invalid keep pattern keeps nothing, silently, as [[ =~ ]] does."""
    stage.lib("libplain.so")
    lines = SonameGate.verify_unique(
        str(stage.dir), stage.files(), "-", ["(", "", "x"]
    )[1]
    assert "SONAME 'none'" in lines[0][1]


def test_default_mark_re_escapes_as_sed_did() -> None:
    """Every ERE special character gets a backslash."""
    assert SonameGate.default_mark_re("-tuned") == "-tuned"
    assert SonameGate.default_mark_re("-a.b+c[1]") == r"-a\.b\+c\[1\]"


@mark.parametrize(
    ("name", "mark", "expected"),
    [
        ("libggml.so.0.23.0", "-tuned", "libggml-tuned.so.0.23.0"),
        ("libx-cu133.so", "-cu133", "libx-cu133.so"),
        ("librmm-tuned.so", "-cu133", "librmm-cu133.so"),
        ("libdev.so", "-gb10-cu133", "libdev-gb10-cu133.so"),
        ("foo", "-cu133", None),
        ("libx.so.a", "-cu133", None),
    ],
)
def test_tuned_name_inserts_or_replaces_the_mark(
    name: str, mark: str, expected: Optional[str]
) -> None:
    """bash's gpu_tuned_tuned_so_name: idempotent, -tuned replaced, not stacked."""
    assert SonameGate.tuned_name(name, mark, "-tuned") == expected


def test_axes_manifest_missing_name_says_each_try(tmp_path: Path) -> None:
    """A malformed, absent name: one tuned_so_name error per mark, then not in."""
    lines, said = SonameGate("").axes_manifest(
        str(tmp_path), ["foo"], ["gb10", "cu133", "-tuned"]
    )
    assert lines is None
    assert [text for _, text in said] == [
        "ERROR: gpu_tuned_tuned_so_name: 'foo' is not a lib*.so[.N...] name."
    ] * 3 + [f"ERROR: gpu_tuned_axes_manifest: 'foo' is not in {tmp_path}."]
