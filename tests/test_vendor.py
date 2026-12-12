"""Tests for tools/vendor.py on throwaway repos: a bare origin, a tuned-common clone, a consumer.

Covers each case in vendor.py's merge table, the checks before install, the record, the
retirement of the sync-common.sh files, and check. No network, no shell.
"""

import json
import subprocess
from pathlib import Path

import pytest

from vendor import Vendor

SHELL = b"#!/bin/bash\ngpu_tuned_a() {\n    :\n}\n\ngpu_tuned_b() {\n    :\n}\n"
CONF = b'# device\nGPU_A="1"\nGPU_B="2"\n\n# end\nGPU_Z="9"\n'
ENV = b'TOOLKIT_X="13.4"\n'
PY = b'"""Module."""\n\nVALUE = 1\n'


class _Repos:
    """A bare origin, a tuned-common clone that pushes to it, and a consumer repo."""

    def __init__(self, root: Path) -> None:
        """Create the three repos with one tuned-common commit, pushed."""
        self.origin = root / "origin.git"
        self.tc = root / "tc"
        self.app = root / "app"
        self.git(root, "init", "-q", "--bare", "-b", "main", str(self.origin))
        self.git(root, "init", "-q", "-b", "main", str(self.tc))
        self.git(self.tc, "remote", "add", "origin", str(self.origin))
        self.write_tc(
            {
                "tuned-common.sh": SHELL,
                "devices/d1.conf": CONF,
                "toolkits/cu1.env": ENV,
                "python/tuned_common/mod.py": PY,
                "README.md": b"not vendored\n",
            }
        )
        self.git(self.app, "init", "-q", "-b", "main", str(self.app))
        (self.app / "tuned" / "common-data").mkdir(parents=True)
        (self.app / "tuned" / "common-py").mkdir()

    @staticmethod
    def git(cwd: Path, *args: str) -> str:
        """Run git in <cwd> with a fixed identity; its stdout."""
        cwd.mkdir(parents=True, exist_ok=True)
        ident = [
            "-c",
            "user.name=t",
            "-c",
            "user.email=t@e",
            "-c",
            "core.autocrlf=false",
        ]
        done = subprocess.run(
            ["git", *ident, *args], cwd=cwd, capture_output=True, check=True
        )
        return done.stdout.decode().strip()

    def write_tc(self, files: dict[str, bytes | None], push: bool = True) -> str:
        """Commit <files> to tuned-common (None deletes), push unless told not to; the sha."""
        for name, data in files.items():
            path = self.tc / name
            if data is None:
                self.git(self.tc, "rm", "-q", name)
                continue
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(data)
            self.git(self.tc, "add", name)
        self.git(self.tc, "commit", "-q", "-m", "tc")
        if push:
            self.git(self.tc, "push", "-q", "origin", "main")
        return self.git(self.tc, "rev-parse", "HEAD")

    def sync(self, *ref: str) -> int:
        """vendor.py sync on the consumer."""
        return Vendor(self.app, self.tc).sync(*ref)

    def record(self) -> dict:
        """The consumer's tuned/vendor.json."""
        return json.loads((self.app / "tuned" / "vendor.json").read_text())

    def outcome(self, dest: str) -> str:
        """The last run's outcome for <dest>."""
        files = self.record()["last_run"]["files"]
        return next(f["outcome"] for f in files if f["dest"] == dest)

    def vendored(self, rel: str) -> Path:
        """A path under the consumer's tuned/."""
        return self.app / "tuned" / rel


@pytest.fixture
def repos(tmp_path: Path) -> _Repos:
    """Fresh origin, tuned-common and consumer repos."""
    return _Repos(tmp_path)


def test_sync_first_run_adds_every_opted_in_file(repos: _Repos) -> None:
    assert repos.sync() == 0
    assert repos.vendored("common.sh").read_bytes() == SHELL
    assert repos.vendored("common-data/devices/d1.conf").read_bytes() == CONF
    assert repos.vendored("common-data/toolkits/cu1.env").read_bytes() == ENV
    assert repos.vendored("common-py/tuned_common/mod.py").read_bytes() == PY
    assert repos.record()["commit"] == repos.git(repos.tc, "rev-parse", "HEAD")
    assert not repos.vendored("common-data/README.md").exists()


def test_sync_without_opt_in_dirs_still_vendors_common_py(repos: _Repos) -> None:
    (repos.app / "tuned" / "common-data").rmdir()
    (repos.app / "tuned" / "common-py").rmdir()
    assert repos.sync() == 0
    dests = [f["dest"] for f in repos.record()["last_run"]["files"]]
    assert sorted(dests) == ["tuned/common-py/tuned_common/mod.py", "tuned/common.sh"]
    assert repos.vendored("common-py/tuned_common/mod.py").read_bytes() == PY


def test_sync_root_layout_without_common_py_dir_skips_it(repos: _Repos) -> None:
    (repos.app / "tuned" / "common-data").rmdir()
    (repos.app / "tuned" / "common-py").rmdir()
    (repos.app / "tuned").rmdir()
    (repos.app / "tuned-common.sh").write_bytes(b"# old\n")
    assert repos.sync() == 0
    assert not (repos.app / "common-py").exists()


def test_sync_idle_rerun_leaves_record_byte_identical(repos: _Repos) -> None:
    repos.sync()
    repos.sync()
    first = repos.vendored("vendor.json").read_bytes()
    assert repos.sync() == 0
    assert repos.vendored("vendor.json").read_bytes() == first
    assert repos.outcome("tuned/common.sh") == "unchanged"


def test_sync_writes_lf_bytes_exactly(repos: _Repos) -> None:
    repos.sync()
    assert b"\r" not in repos.vendored("common.sh").read_bytes()
    assert b"\r" not in repos.vendored("vendor.json").read_bytes()


def test_sync_upstream_change_fast_forwards(repos: _Repos) -> None:
    repos.sync()
    new = SHELL + b"# more\n"
    sha = repos.write_tc({"tuned-common.sh": new})
    assert repos.sync() == 0
    assert repos.vendored("common.sh").read_bytes() == new
    assert repos.outcome("tuned/common.sh") == "updated"
    assert repos.record()["commit"] == sha


def test_sync_local_edit_with_upstream_unchanged_is_kept(repos: _Repos) -> None:
    repos.sync()
    edited = CONF + b'GPU_LOCAL="1"\n'
    repos.vendored("common-data/devices/d1.conf").write_bytes(edited)
    repos.write_tc({"toolkits/cu1.env": ENV + b'TOOLKIT_Y="1"\n'})
    assert repos.sync() == 0
    assert repos.vendored("common-data/devices/d1.conf").read_bytes() == edited
    assert repos.outcome("tuned/common-data/devices/d1.conf") == "kept"


def test_sync_clean_merge_of_data_file_keeps_local_edits(repos: _Repos) -> None:
    repos.sync()
    repos.vendored("common-data/devices/d1.conf").write_bytes(
        CONF.replace(b'GPU_A="1"', b'GPU_A="local"')
    )
    sha = repos.write_tc({"devices/d1.conf": CONF.replace(b'GPU_Z="9"', b'GPU_Z="up"')})
    assert repos.sync() == 0
    merged = repos.vendored("common-data/devices/d1.conf").read_bytes()
    assert b'GPU_A="local"' in merged and b'GPU_Z="up"' in merged
    assert repos.vendored(f"common-data/devices/d1.conf.local-{sha[:7]}").is_file()
    assert repos.outcome("tuned/common-data/devices/d1.conf") == "merged"


def test_sync_conflict_is_refused_and_commit_stays(repos: _Repos) -> None:
    repos.sync()
    base = repos.record()["commit"]
    local = CONF.replace(b'GPU_A="1"', b'GPU_A="local"')
    repos.vendored("common-data/devices/d1.conf").write_bytes(local)
    sha = repos.write_tc({"devices/d1.conf": CONF.replace(b'GPU_A="1"', b'GPU_A="up"')})
    assert repos.sync() == 1
    assert repos.vendored("common-data/devices/d1.conf").read_bytes() == local
    assert repos.vendored(f"common-data/devices/d1.conf.upstream-{sha[:7]}").is_file()
    assert repos.record()["commit"] == base
    assert repos.record()["last_run"]["result"] == "refused"


def test_sync_clean_merge_of_shell_file_is_refused(repos: _Repos) -> None:
    repos.sync()
    local = SHELL.replace(b"gpu_tuned_a() {\n    :", b"gpu_tuned_a() {\n    true")
    repos.vendored("common.sh").write_bytes(local)
    repos.write_tc(
        {
            "tuned-common.sh": SHELL.replace(
                b"gpu_tuned_b() {\n    :", b"gpu_tuned_b() {\n    false"
            )
        }
    )
    assert repos.sync() == 1
    assert repos.vendored("common.sh").read_bytes() == local
    assert repos.outcome("tuned/common.sh") == "REFUSED"


def test_sync_python_that_does_not_compile_is_refused(repos: _Repos) -> None:
    repos.sync()
    repos.write_tc({"python/tuned_common/mod.py": b"def broken(:\n"})
    assert repos.sync() == 1
    assert repos.vendored("common-py/tuned_common/mod.py").read_bytes() == PY


def test_sync_data_file_with_shell_code_is_refused(repos: _Repos) -> None:
    repos.sync()
    repos.write_tc({"toolkits/cu1.env": b'TOOLKIT_X="$(id)"\n'})
    assert repos.sync() == 1
    assert repos.vendored("common-data/toolkits/cu1.env").read_bytes() == ENV


def test_sync_upstream_drop_removes_unedited_copy(repos: _Repos) -> None:
    repos.sync()
    repos.write_tc({"toolkits/cu2.env": ENV})
    repos.sync()
    repos.write_tc({"toolkits/cu2.env": None})
    assert repos.sync() == 0
    assert not repos.vendored("common-data/toolkits/cu2.env").exists()
    assert repos.outcome("tuned/common-data/toolkits/cu2.env") == "removed"


def test_sync_upstream_drop_keeps_edited_copy(repos: _Repos) -> None:
    repos.sync()
    repos.write_tc({"toolkits/cu2.env": ENV})
    repos.sync()
    repos.vendored("common-data/toolkits/cu2.env").write_bytes(ENV + b'A="1"\n')
    repos.write_tc({"toolkits/cu2.env": None})
    assert repos.sync() == 0
    assert repos.vendored("common-data/toolkits/cu2.env").is_file()
    assert repos.outcome("tuned/common-data/toolkits/cu2.env") == "kept"


def test_sync_local_only_file_and_caches_are_not_pruned(repos: _Repos) -> None:
    repos.sync()
    repos.vendored("common-data/devices/mine.conf").write_bytes(CONF)
    cache = repos.vendored("common-py/tuned_common/__pycache__/mod.cpython-314.pyc")
    cache.parent.mkdir()
    cache.write_bytes(b"\0")
    assert repos.sync() == 0
    assert repos.vendored("common-data/devices/mine.conf").is_file()
    assert repos.outcome("tuned/common-data/devices/mine.conf") == "kept"
    assert cache.is_file()
    dests = [f["dest"] for f in repos.record()["last_run"]["files"]]
    assert not any("__pycache__" in d for d in dests)


def test_sync_without_merge_base_saves_local_copy(repos: _Repos) -> None:
    repos.vendored("common.sh").write_bytes(b"# old\n")
    sha = repos.git(repos.tc, "rev-parse", "HEAD")
    assert repos.sync() == 0
    assert repos.vendored("common.sh").read_bytes() == SHELL
    assert repos.vendored(f"common.sh.local-{sha[:7]}").read_bytes() == b"# old\n"


def test_sync_ref_not_on_origin_aborts(repos: _Repos) -> None:
    repos.sync()
    base = repos.record()["commit"]
    sha = repos.write_tc({"tuned-common.sh": SHELL + b"# local\n"}, push=False)
    assert repos.sync(sha) == 1
    assert repos.record()["commit"] == base
    assert repos.record()["last_run"]["result"] == "aborted"
    assert repos.vendored("common.sh").read_bytes() == SHELL


def test_sync_migrates_from_sync_common_files(repos: _Repos) -> None:
    first = repos.git(repos.tc, "rev-parse", "HEAD")
    repos.vendored("common.sh").write_bytes(SHELL)
    repos.vendored("common.sh.sha").write_text(first + "\n")
    repos.vendored("sync-common.sh").write_bytes(b"#!/bin/bash\n")
    repos.vendored("common.sh.sync-report").write_bytes(b"# report\n")
    repos.write_tc({"tuned-common.sh": SHELL + b"# more\n"})
    assert repos.sync() == 0
    assert repos.outcome("tuned/common.sh") == "updated"
    for name in ("common.sh.sha", "sync-common.sh", "common.sh.sync-report"):
        assert not repos.vendored(name).exists()
        assert repos.outcome(f"tuned/{name}") == "retired"


def test_sync_root_layout_vendors_beside_tuned_common_sh(repos: _Repos) -> None:
    (repos.app / "tuned" / "common-data").rmdir()
    (repos.app / "tuned" / "common-py").rmdir()
    (repos.app / "tuned").rmdir()
    (repos.app / "tuned-common.sh").write_bytes(b"# old\n")
    assert repos.sync() == 0
    assert (repos.app / "tuned-common.sh").read_bytes() == SHELL
    assert (repos.app / "tuned-common.vendor.json").is_file()


def test_check_up_to_date_returns_0(repos: _Repos) -> None:
    repos.sync()
    assert Vendor(repos.app, repos.tc).check() == 0


def test_check_after_upstream_moves_returns_1(repos: _Repos) -> None:
    repos.sync()
    repos.write_tc({"toolkits/cu1.env": ENV + b'B="1"\n'})
    assert Vendor(repos.app, repos.tc).check() == 1


def test_main_repo_without_tuned_or_shell_is_usage_error(tmp_path: Path) -> None:
    assert Vendor.main(["--repo", str(tmp_path), "check"]) == 64


def test_sync_writes_report_matching_record(repos: _Repos) -> None:
    assert repos.sync() == 0
    report = repos.vendored("vendor.md").read_text()
    assert report == Vendor.render_report(repos.record())
    assert repos.record()["commit"] in report
    assert "| added | `tuned/common.sh` |" in report
    assert b"\r" not in repos.vendored("vendor.md").read_bytes()


def test_sync_idle_rerun_leaves_report_byte_identical(repos: _Repos) -> None:
    repos.sync()
    repos.sync()
    first = repos.vendored("vendor.md").read_bytes()
    assert repos.sync() == 0
    assert repos.vendored("vendor.md").read_bytes() == first
    assert "None." in first.decode()
    assert "4 file(s) unchanged." in first.decode()


def test_render_report_lists_only_changed_files_and_escapes_pipes() -> None:
    record = {
        "source": "zbrad/tuned-common",
        "tool": "tools/vendor.py",
        "commit": None,
        "last_run": {
            "target": "b" * 40,
            "base": None,
            "result": "refused",
            "message": "1 file(s) refused",
            "files": [
                {
                    "dest": "tuned/a",
                    "source": "a",
                    "outcome": "unchanged",
                    "sha256": None,
                    "note": "",
                },
                {
                    "dest": "tuned/b",
                    "source": "b",
                    "outcome": "REFUSED",
                    "sha256": None,
                    "note": "x | y",
                },
            ],
        },
    }
    report = Vendor.render_report(record)
    assert "- Synced commit: none" in report
    assert "- Message: 1 file(s) refused" in report
    assert "| REFUSED | `tuned/b` | x \\| y |" in report
    assert "`tuned/a`" not in report
    assert "1 file(s) unchanged." in report


def test_render_rewrites_report_from_record(repos: _Repos) -> None:
    repos.sync()
    report = repos.vendored("vendor.md")
    expected = report.read_bytes()
    report.unlink()
    assert Vendor(repos.app, repos.tc).render() == 0
    assert report.read_bytes() == expected


def test_render_without_record_returns_1(repos: _Repos) -> None:
    assert Vendor(repos.app, repos.tc).render() == 1
    assert not repos.vendored("vendor.md").exists()


def test_check_hand_edited_report_returns_1(repos: _Repos) -> None:
    repos.sync()
    report = repos.vendored("vendor.md")
    report.write_text(report.read_text() + "edited\n")
    assert Vendor(repos.app, repos.tc).check() == 1


def test_check_missing_report_returns_1_until_rendered(repos: _Repos) -> None:
    repos.sync()
    repos.vendored("vendor.md").unlink()
    vendor = Vendor(repos.app, repos.tc)
    assert vendor.check() == 1
    assert Vendor.main(["--repo", str(repos.app), "render"]) == 0
    assert vendor.check() == 0
