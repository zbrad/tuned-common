"""Tests for tuned_common.zbrad_venv_check.ZbradVenvCheck (H15) and its shell command.

The venv is a directory with site-packages and hand-written dist-info folders, which is
all the check reads.
"""

from io import StringIO
from json import dumps
from pathlib import Path

from tuned_common.shell_commands import ShellCommands
from tuned_common.venv_check import ERR, OUT
from tuned_common.zbrad_venv_check import ZbradVenvCheck

_TORCH = "torch @ https://github.com/zbrad/pytorch/releases/download/v2.15.0%2Bgb10.cu134.20261112.0/torch-2.15.0%2Bgb10.cu134.20261112.0-cp314-cp314-linux_aarch64.whl"


class _Venv:
    """A venv as the check sees it: site-packages with one dist-info per package."""

    @staticmethod
    def make(path: Path, installed: dict[str, str], origins: dict[str, str]) -> Path:
        """<path> holding <installed> (name -> version); <origins> name -> URL."""
        site = path / "lib" / "python3.14" / "site-packages"
        site.mkdir(parents=True)
        for name, version in installed.items():
            info = site / f"{name.replace('-', '_')}-{version}.dist-info"
            info.mkdir()
            (info / "METADATA").write_text(
                f"Metadata-Version: 2.1\nName: {name}\nVersion: {version}\n"
            )
            if name in origins:
                (info / "direct_url.json").write_text(dumps({"url": origins[name]}))
        return path


class TestZbradVenvCheck:
    """The table's rules, pins, and what is out of scope."""

    def test_check_zbrad_builds_pass(self, tmp_path: Path) -> None:
        venv = _Venv.make(
            tmp_path,
            {
                "torch": "2.15.0+gb10.cu134.20261112.0",
                "flash_attn": "2.8.4+gb10.cu133",
                "rmm-cu13": "26.10.0+shared.cu134.20261027.0",
                "pyzmq": "27.3.0+ipc.20261110.0",
                "numpy": "2.4.0",
            },
            {},
        )
        rc, lines = ZbradVenvCheck.check(str(venv), "gb10", [])
        assert rc == 0
        assert [stream for stream, _ in lines] == [OUT] * 4
        assert not any("numpy" in text for _, text in lines)

    def test_check_pypi_build_fails(self, tmp_path: Path) -> None:
        venv = _Venv.make(tmp_path, {"pyzmq": "27.3.0", "torch": "2.15.0"}, {})
        rc, lines = ZbradVenvCheck.check(str(venv), "gb10", [])
        assert rc == 1
        assert [stream for stream, _ in lines] == [ERR, ERR]
        assert "'+ipc." in lines[0][1] and "zbrad/pyzmq" in lines[0][1]

    def test_check_other_variant_fails(self, tmp_path: Path) -> None:
        venv = _Venv.make(tmp_path, {"torch": "2.15.0+rtx40.cu134.20261109.0"}, {})
        rc, lines = ZbradVenvCheck.check(str(venv), "gb10", [])
        assert rc == 1
        assert "'+gb10.cu...'" in lines[0][1]

    def test_check_windows_variant_dotted(self, tmp_path: Path) -> None:
        venv = _Venv.make(tmp_path, {"torch": "2.15.0+rtx40.win.cu134.20261115.1"}, {})
        assert ZbradVenvCheck.check(str(venv), "rtx40-win", [])[0] == 0

    def test_check_pin_mismatch_fails(self, tmp_path: Path) -> None:
        venv = _Venv.make(tmp_path / "v", {"torch": "2.15.0+gb10.cu134.20261030.1"}, {})
        pins = tmp_path / "gb10.txt"
        pins.write_text("# comment\n" + _TORCH + " ; platform_machine == 'aarch64'\n")
        rc, lines = ZbradVenvCheck.check(str(venv), "gb10", [str(pins)])
        assert rc == 1
        assert "pinned to zbrad/pytorch 2.15.0+gb10.cu134.20261112.0" in lines[0][1]

    def test_check_pin_match_passes(self, tmp_path: Path) -> None:
        venv = _Venv.make(tmp_path / "v", {"torch": "2.15.0+gb10.cu134.20261112.0"}, {})
        pins = tmp_path / "gb10.txt"
        pins.write_text(_TORCH + "\n")
        assert ZbradVenvCheck.check(str(venv), "gb10", [str(pins)])[0] == 0

    def test_check_unlabelled_needs_zbrad_origin(self, tmp_path: Path) -> None:
        url = "https://github.com/zbrad/faiss/releases/download/x/faiss-1.14.1-py3-none-any.whl"
        good = _Venv.make(tmp_path / "a", {"faiss": "1.14.1"}, {"faiss": url})
        bad = _Venv.make(tmp_path / "b", {"faiss": "1.14.1"}, {})
        assert ZbradVenvCheck.check(str(good), "gb10", [])[0] == 0
        assert ZbradVenvCheck.check(str(bad), "gb10", [])[0] == 1

    def test_check_no_site_packages_fails(self, tmp_path: Path) -> None:
        rc, lines = ZbradVenvCheck.check(str(tmp_path), "gb10", [])
        assert rc == 1 and "no single site-packages" in lines[0][1]

    def test_pins_ignore_other_owners(self, tmp_path: Path) -> None:
        pins = tmp_path / "r.txt"
        pins.write_text(
            "foo @ https://example.com/foo-1.0-py3-none-any.whl\nbar==1.0\n" + _TORCH
        )
        assert ZbradVenvCheck.pins([str(pins)]) == {
            "torch": "2.15.0+gb10.cu134.20261112.0"
        }


class TestCheckZbradVenvCommand:
    """The shell command: the lines on their streams, and rc 1 on a stray build."""

    def test_command_refuses_stray_build(self, tmp_path: Path) -> None:
        venv = _Venv.make(tmp_path, {"pyzmq": "27.3.0"}, {})
        out, err = StringIO(), StringIO()
        rc = ShellCommands(StringIO(""), out, err).run(
            ["check-zbrad-builds", str(venv), "gb10"]
        )
        assert rc == 1
        assert "gpu_tuned_check_zbrad_builds: pyzmq 27.3.0" in err.getvalue()

    def test_command_passes_clean_venv(self, tmp_path: Path) -> None:
        venv = _Venv.make(tmp_path, {"torch": "2.15.0+gb10.cu134.20261112.0"}, {})
        out, err = StringIO(), StringIO()
        rc = ShellCommands(StringIO(""), out, err).run(
            ["check-zbrad-builds", str(venv), "gb10"]
        )
        assert rc == 0
        assert (
            "torch: 2.15.0+gb10.cu134.20261112.0 (zbrad/pytorch, OK)" in out.getvalue()
        )
