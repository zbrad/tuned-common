"""Tests for tuned_common.jit_cache_gate.JitCacheGate.

cuobjdump and ldd are fakes on PATH. A module's first word picks what cuobjdump says:
dev (sm_121a cubin, no PTX), sm120 (another arch), ptx (embeds PTX), ptxfail
(--list-ptx fails), host (no device code), anything else (cannot classify). ldd prints
the file LDD_OUT names, if any. tests/test_common.sh holds the bash specification.
"""

from os import environ
from pathlib import Path
from sys import executable

from pytest import MonkeyPatch, fixture

from tuned_common.jit_cache_gate import JitCacheGate

_CUOBJDUMP = """
from pathlib import Path
from sys import argv, exit, stderr
option, path = argv[1], argv[2]
kind = Path(path).read_text().split()[0]
elf = {"dev": "sm_121a", "ptx": "sm_121a", "ptxfail": "sm_121a", "sm120": "sm_120a"}
if kind == "host":
    print(f"cuobjdump info    : File '{path}' does not contain device code")
    exit(255)
if kind not in elf:
    print(f"cuobjdump fatal   : Invalid fatbin header in '{path}'", file=stderr)
    exit(1)
if option == "--list-elf":
    print(f"ELF file    1: k.1.{elf[kind]}.cubin")
elif kind == "ptx":
    print("PTX file    1: k.1.sm_121a.ptx")
elif kind == "ptxfail":
    print("cuobjdump fatal   : boom", file=stderr)
    exit(1)
else:
    print(f"cuobjdump info    : No PTX file found to extract from '{path}'.")
"""

_LDD = """
from os import environ
from pathlib import Path
out = environ.get("LDD_OUT")
print(Path(out).read_text(), end="") if out else None
"""


class _Site:
    """A site directory of fake modules, with a fake CUDA_HOME beside it."""

    def __init__(self, root: Path) -> None:
        """An empty site under <root>."""
        self.root = root
        self.dir = root / "site"
        self.dir.mkdir()
        self.cuda = root / "cuda"

    def module(self, name: str, kind: str) -> None:
        """Add <name> (a path under the site) whose cuobjdump answer is <kind>."""
        path = self.dir / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(f"{kind}\n")

    def check(self, *dirs: str, lib_dir: str = "lib") -> tuple[int, list[str]]:
        """rc and "<o|e> <text>" lines for the gate over <dirs> (under the site)."""
        gate = JitCacheGate(str(self.cuda), lib_dir)
        paths = [str(self.dir / name) for name in dirs]
        rc, lines = gate.check("12.1a", str(self.dir), paths)
        return rc, [f"{'o' if out else 'e'} {text}" for out, text in lines]


@fixture
def site(tmp_path: Path, monkeypatch: MonkeyPatch) -> _Site:
    """A site, with fake cuobjdump (also as $CUDA_HOME/bin's) and ldd on PATH."""
    made = _Site(tmp_path)
    bin_dir = made.cuda / "bin"
    bin_dir.mkdir(parents=True)
    for tool, body in (("cuobjdump", _CUOBJDUMP), ("ldd", _LDD)):
        script = bin_dir / tool
        script.write_text(f"#!{executable}\n{body}")
        script.chmod(0o755)
    monkeypatch.setenv("PATH", f"{bin_dir}:{environ['PATH']}")
    monkeypatch.delenv("LDD_OUT", raising=False)
    return made


def test_check_passes_device_and_host_modules(site: _Site) -> None:
    """Single-arch modules with no PTX pass; host-only ones are counted."""
    site.module("a/libd1.so", "dev")
    site.module("b/libd2.so", "dev")
    site.module("b/libh.so", "host")
    rc, lines = site.check("a", "b", "missing")
    assert rc == 0
    assert lines == [
        "o   checked 3 jit-cache shared objects (1 host-only; the rest single-arch "
        "12.1a, no PTX)",
        f"o   ok:   toolkit libraries resolve under {site.cuda}",
    ]


def test_check_fails_each_bad_module_in_order(site: _Site) -> None:
    """Another arch, PTX and a failing --list-ptx: one FAIL line each, sort order."""
    site.module("c/libarch.so", "sm120")
    site.module("c/libptx.so", "ptx")
    site.module("c/libpf.so", "ptxfail")
    rc, lines = site.check("c")
    assert rc == 1
    fails = [line for line in lines if line.startswith("o   FAIL")]
    assert fails == [
        "o   FAIL: c/libarch.so is not exactly 12.1a",
        "o   FAIL: cuobjdump --list-ptx failed on c/libpf.so: cuobjdump fatal   : boom",
        "o   FAIL: c/libptx.so embeds PTX",
    ]
    arch_error = next(i for i, line in enumerate(lines) if "not built for" in line)
    assert lines[arch_error + 1] == "o   FAIL: c/libarch.so is not exactly 12.1a"


def test_check_unclassifiable_module_fails_closed(site: _Site) -> None:
    """cuobjdump cannot tell: a FAIL, not a host-only module (the bash loop's)."""
    site.module("d/libdev.so", "dev")
    site.module("d/libjunk.so", "junk")
    rc, lines = site.check("d")
    assert rc == 1
    assert "o   FAIL: cannot tell whether d/libjunk.so has device code" in lines
    assert any("(0 host-only;" in line for line in lines)


def test_check_no_modules_or_no_device_module_fails(site: _Site) -> None:
    """Nothing found, or only host-only modules: the toolkit line fails too."""
    rc, lines = site.check("missing")
    assert rc == 1
    assert lines[0] == "o   FAIL: no shared objects in the installed jit-cache"
    assert lines[-1].startswith("o   FAIL: toolkit libraries do not resolve")
    site.module("e/libh.so", "host")
    rc, lines = site.check("e")
    assert rc == 1 and lines[-1].startswith("o   FAIL: toolkit libraries")


def test_check_toolkit_libs_from_another_tree_or_no_toolkit(
    site: _Site, monkeypatch: MonkeyPatch
) -> None:
    """ldd resolving libcudart elsewhere, or no toolkit loaded, fails the toolkit."""
    site.module("a/libd.so", "dev")
    other = site.root / "other" / "libcudart.so.13"
    other.parent.mkdir()
    other.touch()
    listing = site.root / "ldd.out"
    listing.write_text(f"\tlibcudart.so.13 => {other} (0x1)\n")
    monkeypatch.setenv("LDD_OUT", str(listing))
    rc, lines = site.check("a")
    assert rc == 1
    assert f"e ERROR: libd.so: libcudart.so.13 resolves to {other}, not under" in (
        lines[-2]
    )
    rc, lines = site.check("a", lib_dir="")
    assert rc == 1 and "no toolkit loaded" in lines[-2]
