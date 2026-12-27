"""Tests for tools/tuned_compliance.py on throwaway repos (no network, no shell).

Port of tests/test_tuned_compliance.sh, case for case: every mechanical check is shown to
PASS on a good fixture and to FAIL (or go UNKNOWN) on a bad one, as H4 requires. A1 and A2
now read tuned/vendor.json and the retired sync-common.sh; their cases changed with them.
"""

from json import dumps, loads
from re import M, sub as re_sub
from shutil import copy2, copytree, ignore_patterns
from subprocess import run as subprocess_run
from pathlib import Path
from typing import Callable, Optional

from pytest import CaptureFixture, TempPathFactory, fixture as pytest_fixture, mark

from tuned_compliance import NOTES_RE, TunedCompliance

SRC = Path(__file__).resolve().parent.parent
NOTES = "tuned/releases/RELEASE_NOTES_0.20261016.0-gb10-cu133.md"
Mutation = Callable[[Path], None]


class _Fs:
    """Small file and git edits a case applies to its copy of the good repo."""

    @staticmethod
    def git(repo: Path, *args: str) -> str:
        """git in <repo> with a fixed identity; its stdout."""
        ident = [
            "-c",
            "user.name=t",
            "-c",
            "user.email=t@t",
            "-c",
            "core.autocrlf=false",
        ]
        done = subprocess_run(
            ["git", *ident, *args], cwd=repo, capture_output=True, text=True, check=True
        )
        return done.stdout.strip()

    @staticmethod
    def put(repo: Path, rel: str, text: str) -> None:
        """Write <text> to <rel>, making directories."""
        path = repo / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(text.encode())

    @staticmethod
    def add(repo: Path, rel: str, text: str) -> None:
        """Append <text> to <rel>."""
        path = repo / rel
        path.write_bytes(path.read_bytes() + text.encode())

    @staticmethod
    def sub(repo: Path, rel: str, pattern: str, repl: str) -> None:
        """re.sub over <rel>, multiline."""
        path = repo / rel
        text = path.read_bytes().decode()
        path.write_bytes(re_sub(pattern, repl, text, flags=M).encode())

    @staticmethod
    def fn_sub(repo: Path, rel: str, fn: str, pattern: str, repl: str) -> None:
        """re.sub only on the lines of shell function <fn> (sed '/^fn() {/,/^}/ s//')."""
        path = repo / rel
        lines = path.read_bytes().decode().split("\n")
        inside = False
        for i, line in enumerate(lines):
            if line.startswith(f"{fn}() {{"):
                inside = True
            if inside:
                lines[i] = re_sub(pattern, repl, line)
                if line.startswith("}"):
                    inside = False
        path.write_bytes("\n".join(lines).encode())

    @staticmethod
    def rm(repo: Path, rel: str) -> None:
        """Delete <rel> from the case's working tree."""
        (repo / rel).unlink()


F = _Fs


class _Fixture:
    """A private tuned-common copy and a good tuned repo vendored from it."""

    def __init__(self, root: Path) -> None:
        """Build both repos under <root>."""
        self.tc = root / "tc"
        for name in ("toolkits", "devices"):
            copytree(SRC / name, self.tc / name)
        copytree(
            SRC / "python" / "tuned_common",
            self.tc / "python" / "tuned_common",
            ignore=ignore_patterns("__pycache__"),
        )
        copy2(SRC / "tuned-common.sh", self.tc / "tuned-common.sh")
        F.git(self.tc, "init", "-q", "-b", "main")
        F.git(self.tc, "add", "-A")
        F.git(self.tc, "commit", "-qm", "base")
        self.tc_sha = F.git(self.tc, "rev-parse", "HEAD")
        self.good = root / "good"
        g = self.good
        g.mkdir()
        F.git(g, "init", "-q", "-b", "main")
        (g / "tuned").mkdir()
        copy2(self.tc / "tuned-common.sh", g / "tuned" / "common.sh")
        F.put(g, "tuned/vendor.json", dumps({"commit": self.tc_sha}) + "\n")
        for name in ("toolkits", "devices"):
            copytree(self.tc / name, g / "tuned" / "common-data" / name)
        F.put(
            g,
            "tuned/env.sh",
            'source "$(dirname "$0")/common.sh"\ngpu_tuned_load_toolkit\n'
            "gpu_tuned_verify_toolkit\ngpu_tuned_load_repo_env\n",
        )
        F.put(g, "tuned/repo.env", "MY_KEY=1\n")
        F.put(g, "tuned/build.sh", "# build\ngpu_tuned_embed_build_info_json x\n")
        F.put(g, "tuned/full_test.sh", "# full_test\n")
        F.put(g, "tuned/package.sh", "echo package-info.txt\nsha256sum t > t.sha256\n")
        F.put(g, "tuned/smoke_test.sh", "gpu_tuned_verify_resolves_in a b c\n")
        F.put(g, "tuned/publish.sh", 'gpu_tuned_publish_ready "$marker"\n')
        F.put(
            g,
            "tuned/release.sh",
            'echo "run bash tuned/package.sh first" >&2\n'
            "grep SMOKE_RESULTS x; grep package-info y; grep DRAFT z\n",
        )
        F.put(g, NOTES, "notes\n")
        F.git(g, "add", "-A")
        F.git(g, "commit", "-qm", "good")
        self.good_sha = F.git(g, "rev-parse", "HEAD")

    def case(self, where: Path, mutation: Optional[Mutation]) -> Path:
        """A copy of the good repo with <mutation> applied and committed."""
        copytree(self.good, where)
        if mutation is not None:
            mutation(where)
        F.git(where, "add", "-A")
        F.git(where, "commit", "-qm", "case", "--allow-empty")
        return where

    def row(self, repo: Path, rid: str, kinds: Optional[str] = None) -> tuple[str, str]:
        """The status and evidence of row <rid>."""
        run = TunedCompliance(repo, kinds=kinds, tc_dir=self.tc, reference="HEAD")
        return next((s, e) for i, s, e in run.run() if i == rid)


def _rename_stages(d: Path) -> None:
    """The two test stages under their stage names (user, 2026-12-20)."""
    F.rm(d, "tuned/full_test.sh")
    F.put(d, "tuned/pre_package_test.sh", "# pre-package test\n")
    F.rm(d, "tuned/smoke_test.sh")
    F.put(d, "tuned/post_package_test.sh", "gpu_tuned_verify_resolves_in a b c\n")


@pytest_fixture(scope="module")
def fixture(tmp_path_factory: TempPathFactory) -> _Fixture:
    """Built once: the cases copy the good repo."""
    return _Fixture(tmp_path_factory.mktemp("compliance"))


def _commit_with_trailer(d: Path) -> None:
    """A tuned/ commit carrying a Co-Authored-By trailer."""
    F.put(d, "tuned/x.txt", "x\n")
    F.git(d, "add", "-A")
    F.git(d, "commit", "-qm", "m\n\nCo-Authored-By: Someone <s@s>")


def _vendor_common_py(d: Path, tc: Path) -> None:
    """tuned/common-py/tuned_common/ = tuned-common's python/tuned_common/."""
    copytree(tc / "python" / "tuned_common", d / "tuned" / "common-py" / "tuned_common")


UPSTREAM = ["remote", "add", "upstream", "https://github.com/u/r.git"]
# name, row, wanted status, mutation, --kinds
CASES: list[tuple[str, str, str, Optional[Mutation], Optional[str]]] = [
    ("baseline A1 passes", "A1", "PASS", None, None),
    (
        "A1 edited common.sh fails",
        "A1",
        "FAIL",
        lambda d: F.add(d, "tuned/common.sh", "# local edit\n"),
        None,
    ),
    (
        "A1 missing vendor.json fails",
        "A1",
        "FAIL",
        lambda d: F.rm(d, "tuned/vendor.json"),
        None,
    ),
    (
        "A1 vendor.json without a commit fails",
        "A1",
        "FAIL",
        lambda d: F.put(d, "tuned/vendor.json", '{"commit": null}\n'),
        None,
    ),
    ("A2 passes", "A2", "PASS", None, None),
    (
        "A2 a still-tracked sync-common.sh fails",
        "A2",
        "FAIL",
        lambda d: F.put(d, "tuned/sync-common.sh", "#!/bin/bash\n"),
        None,
    ),
    (
        "A2 missing toolkit fails",
        "A2",
        "FAIL",
        lambda d: F.rm(d, "tuned/common-data/toolkits/cu133.env"),
        None,
    ),
    ("A3 passes", "A3", "PASS", None, None),
    (
        "A3 select_toolkit alone satisfies the toolkit calls",
        "A3",
        "PASS",
        lambda d: F.put(
            d,
            "tuned/env.sh",
            'source "$(dirname "$0")/common.sh"\ngpu_tuned_select_toolkit\ngpu_tuned_load_repo_env\n',
        ),
        None,
    ),
    (
        "A3 select_toolkit without repo.env loading fails",
        "A3",
        "FAIL",
        lambda d: F.put(d, "tuned/env.sh", "gpu_tuned_select_toolkit\n"),
        None,
    ),
    ("A3 no repo.env fails", "A3", "FAIL", lambda d: F.rm(d, "tuned/repo.env"), None),
    (
        "A3 loader only in a comment fails",
        "A3",
        "FAIL",
        lambda d: F.sub(
            d, "tuned/env.sh", r"^gpu_tuned_load_toolkit", "# gpu_tuned_load_toolkit"
        ),
        None,
    ),
    ("A4 passes", "A4", "PASS", None, None),
    (
        "A4 repo.env sets CUDA_HOME fails",
        "A4",
        "FAIL",
        lambda d: F.add(d, "tuned/repo.env", "CUDA_HOME=/x\n"),
        None,
    ),
    ("A5 passes", "A5", "PASS", None, None),
    (
        "A5 err trap off fails",
        "A5",
        "FAIL",
        lambda d: F.add(d, "tuned/build.sh", "export GPU_TUNED_NO_ERR_TRAP=1\n"),
        None,
    ),
    ("A6 passes", "A6", "PASS", None, None),
    (
        "A6 toolkit lacks NCCL key fails",
        "A6",
        "FAIL",
        lambda d: F.sub(
            d, "tuned/common-data/toolkits/cu134.env", r"^TOOLKIT_NCCL_VERSION=.*\n", ""
        ),
        None,
    ),
    ("A7 passes", "A7", "PASS", None, None),
    (
        "A7 local gpu_tuned_ function fails",
        "A7",
        "FAIL",
        lambda d: F.add(d, "tuned/env.sh", "gpu_tuned_my_helper() {\n  :\n}\n"),
        None,
    ),
    (
        "A7 repo-prefixed helper passes",
        "A7",
        "PASS",
        lambda d: F.add(d, "tuned/env.sh", "cuvs_my_helper() {\n  :\n}\n"),
        None,
    ),
    ("B1 passes", "B1", "PASS", None, None),
    (
        "B1 missing smoke_test.sh fails",
        "B1",
        "FAIL",
        lambda d: F.rm(d, "tuned/smoke_test.sh"),
        None,
    ),
    (
        "B1 stage names pass (pre_package_test.sh, post_package_test.sh)",
        "B1",
        "PASS",
        lambda d: _rename_stages(d),
        None,
    ),
    (
        "B1 neither test-stage name fails",
        "B1",
        "FAIL",
        lambda d: F.rm(d, "tuned/full_test.sh"),
        None,
    ),
    (
        "B3 release.sh running the post-package test fails",
        "B3",
        "FAIL",
        lambda d: F.add(
            d, "tuned/release.sh", "bash tuned/post_package_test.sh gb10\n"
        ),
        None,
    ),
    (
        "G5 post_package_test.sh proving resolution passes",
        "G5",
        "PASS",
        lambda d: _rename_stages(d),
        None,
    ),
    (
        "B1 missing publish.sh fails",
        "B1",
        "FAIL",
        lambda d: F.rm(d, "tuned/publish.sh"),
        None,
    ),
    ("B3 passes (message naming package.sh is not a call)", "B3", "PASS", None, None),
    (
        "B3 package.sh publishes fails",
        "B3",
        "FAIL",
        lambda d: F.add(d, "tuned/package.sh", "gh release create v1\n"),
        None,
    ),
    (
        "B3 release.sh packages fails",
        "B3",
        "FAIL",
        lambda d: F.add(d, "tuned/release.sh", "  bash tuned/package.sh gb10\n"),
        None,
    ),
    ("B4 passes", "B4", "PASS", None, None),
    (
        "B4 comment mention passes",
        "B4",
        "PASS",
        lambda d: F.add(d, "tuned/build.sh", "# /usr/local/cuda is not used\n"),
        None,
    ),
    (
        "B4 fallback to /usr/local/cuda fails",
        "B4",
        "FAIL",
        lambda d: F.add(d, "tuned/build.sh", "export CUDA_HOME=/usr/local/cuda\n"),
        None,
    ),
    (
        "B4 /usr/local/cuda-* scan fails",
        "B4",
        "FAIL",
        lambda d: F.add(
            d, "tuned/build.sh", "for d in /usr/local/cuda-*; do :; done\n"
        ),
        None,
    ),
    (
        "B4 installed-toolkit helper fails",
        "B4",
        "FAIL",
        lambda d: F.add(
            d, "tuned/build.sh", "v=$(gpu_tuned_installed_cuda_toolkits | tail -1)\n"
        ),
        None,
    ),
    (
        "B4 nvcc on PATH as selector fails",
        "B4",
        "FAIL",
        lambda d: F.add(d, "tuned/build.sh", "command -v nvcc && :\n"),
        None,
    ),
    (
        "B4 literal CUDA_TAG default fails",
        "B4",
        "FAIL",
        lambda d: F.add(d, "tuned/build.sh", 'CUDA_TAG="${CUDA_TAG:-cu132}"\n'),
        None,
    ),
    (
        "B4 literal CUDA_VER default fails",
        "B4",
        "FAIL",
        lambda d: F.add(d, "tuned/build.sh", 'x="${FAISS_CUDA_VER:-13.3}"\n'),
        None,
    ),
    (
        "B4 empty default passes",
        "B4",
        "PASS",
        lambda d: F.add(d, "tuned/build.sh", 'x="${CUDA_HOME:-}"\n'),
        None,
    ),
    (
        "B4 alias to another variable passes",
        "B4",
        "PASS",
        lambda d: F.add(d, "tuned/build.sh", 'x="${FAISS_CUDA_TAG:-${CUDA_TAG:-}}"\n'),
        None,
    ),
    (
        "B4 versioned toolkit path passes",
        "B4",
        "PASS",
        lambda d: F.add(d, "tuned/build.sh", "x=/usr/local/cuda-13.3/bin\n"),
        None,
    ),
    ("C5 passes", "C5", "PASS", None, None),
    (
        "C5 bare nproc fails",
        "C5",
        "FAIL",
        lambda d: F.add(d, "tuned/build.sh", "make -j$(nproc)\n"),
        None,
    ),
    (
        "C5 gpu_tuned_jobs line passes",
        "C5",
        "PASS",
        lambda d: F.add(d, "tuned/build.sh", "j=$(gpu_tuned_jobs) # not nproc\n"),
        None,
    ),
    (
        "E6 commit count is flagged for a person",
        "E6",
        "UNKNOWN",
        lambda d: F.add(d, "tuned/build.sh", "n=$(git rev-list --count HEAD)\n"),
        None,
    ),
    ("G5 passes", "G5", "PASS", None, None),
    (
        "G5 without resolves_in is UNKNOWN",
        "G5",
        "UNKNOWN",
        lambda d: F.put(d, "tuned/smoke_test.sh", "# nothing\n"),
        None,
    ),
    ("H1 passes", "H1", "PASS", None, None),
    (
        "H1 the shared sidecar helper passes",
        "H1",
        "PASS",
        lambda d: F.put(
            d,
            "tuned/package.sh",
            "echo package-info.txt\ngpu_tuned_write_sha256_sidecar x\n",
        ),
        None,
    ),
    (
        "H1 a Python package.py with Sha256Sidecar passes",
        "H1",
        "PASS",
        lambda d: (
            F.put(d, "tuned/package.sh", 'exec python3 tuned/package.py "$@"\n'),
            F.put(
                d,
                "tuned/package.py",
                'INFO = "package-info.txt"\nSha256Sidecar.write(path)\n',
            ),
        ),
        None,
    ),
    (
        "H1 no sha256 sidecar fails",
        "H1",
        "FAIL",
        lambda d: F.put(d, "tuned/package.sh", "echo package-info.txt\n"),
        None,
    ),
    ("H7 passes", "H7", "PASS", None, None),
    (
        "H7 the shared stamp helper passes",
        "H7",
        "PASS",
        lambda d: F.sub(
            d,
            "tuned/build.sh",
            "gpu_tuned_embed_build_info_json",
            "gpu_tuned_stamp_lib_json",
        ),
        None,
    ),
    (
        "H7 the file writer for non-ELF artifacts passes",
        "H7",
        "PASS",
        lambda d: F.sub(
            d,
            "tuned/build.sh",
            "gpu_tuned_embed_build_info_json",
            "gpu_tuned_write_build_info_json",
        ),
        None,
    ),
    (
        "H7 free-text stamp fails",
        "H7",
        "FAIL",
        lambda d: F.sub(
            d, "tuned/build.sh", r"^.*gpu_tuned_embed_build_info_json.*\n", ""
        ),
        None,
    ),
    ("I1 passes", "I1", "PASS", None, None),
    (
        "I1 post-package log by its stage name passes",
        "I1",
        "PASS",
        lambda d: F.sub(
            d, "tuned/release.sh", "SMOKE_RESULTS", "POST_PACKAGE_TEST_RESULTS"
        ),
        None,
    ),
    (
        "I1 release.sh without the post-package log fails",
        "I1",
        "FAIL",
        lambda d: F.sub(d, "tuned/release.sh", "SMOKE_RESULTS", ""),
        None,
    ),
    (
        "I1 release.sh without DRAFT gate fails",
        "I1",
        "FAIL",
        lambda d: F.sub(d, "tuned/release.sh", "DRAFT", ""),
        None,
    ),
    (
        "I1 release.sh using the common gates passes",
        "I1",
        "PASS",
        lambda d: F.put(d, "tuned/release.sh", "gpu_tuned_release_gates tag=x\n"),
        None,
    ),
    ("I5 release and publish split passes", "I5", "PASS", None, None),
    (
        "I5 release.sh publishing fails",
        "I5",
        "FAIL",
        lambda d: F.add(d, "tuned/release.sh", "gpu_tuned_publish_release a b c d e\n"),
        None,
    ),
    (
        "I5 release.sh creating a release fails",
        "I5",
        "FAIL",
        lambda d: F.add(d, "tuned/release.sh", "gh release create v1\n"),
        None,
    ),
    (
        "I5 publish.sh without the marker call fails",
        "I5",
        "FAIL",
        lambda d: F.put(d, "tuned/publish.sh", "echo hi\n"),
        None,
    ),
    (
        "I5 missing publish.sh fails",
        "I5",
        "FAIL",
        lambda d: F.rm(d, "tuned/publish.sh"),
        None,
    ),
    ("I2 passes", "I2", "PASS", None, None),
    ("I2 DRAFT notes fail", "I2", "FAIL", lambda d: F.add(d, NOTES, "DRAFT\n"), None),
    (
        "I2 old-form notes only fail",
        "I2",
        "FAIL",
        lambda d: F.git(
            d, "mv", NOTES, "tuned/releases/RELEASE_NOTES_26.12_gb10_cu133.md"
        ),
        None,
    ),
    ("J1 passes", "J1", "PASS", None, None),
    ("J1 Co-Authored-By trailer fails", "J1", "FAIL", _commit_with_trailer, None),
    ("J3 passes", "J3", "PASS", None, None),
    (
        "J3 real hostname fails",
        "J3",
        "FAIL",
        lambda d: F.put(d, "tuned/note.txt", "ssh zspark-1\n"),
        None,
    ),
    ("J5 not a fork is N/A", "J5", "N/A", lambda d: F.put(d, "CLAUDE.md", "x\n"), None),
    (
        "J5 fork without agent files passes",
        "J5",
        "PASS",
        lambda d: F.git(d, *UPSTREAM),
        None,
    ),
    (
        "J5 fork with CLAUDE.md fails",
        "J5",
        "FAIL",
        lambda d: (F.git(d, *UPSTREAM), F.put(d, "CLAUDE.md", "x\n")) and None,
        None,
    ),
    (
        "J5 fork with nested .claude fails",
        "J5",
        "FAIL",
        lambda d: (
            F.git(d, *UPSTREAM),
            F.put(d, "sub/.claude/settings.json", "x\n"),
            F.git(d, "add", "-f", "sub/.claude/settings.json"),
        )
        and None,
        None,
    ),
    (
        "J5 fork with .agents fails",
        "J5",
        "FAIL",
        lambda d: (
            F.git(d, *UPSTREAM),
            F.put(d, ".agents/skills/a/SKILL.md", "x\n"),
            F.git(d, "add", "-f", ".agents"),
        )
        and None,
        None,
    ),
    (
        "J5 fork with files moved to rules_advisory passes",
        "J5",
        "PASS",
        lambda d: (
            F.git(d, *UPSTREAM),
            F.put(d, "rules_advisory/CLAUDE.md", "x\n"),
            F.put(d, "rules_local/.claude/a.json", "x\n"),
        )
        and None,
        None,
    ),
    (
        "J5 .upstream marker makes it a fork",
        "J5",
        "FAIL",
        lambda d: (F.put(d, ".upstream", "u\n"), F.put(d, "CLAUDE.md", "x\n")) and None,
        None,
    ),
    (
        "J7 not a fork is N/A",
        "J7",
        "N/A",
        lambda d: F.put(d, ".github/w.yml", "x\n"),
        None,
    ),
    (
        "J7 fork without automation passes",
        "J7",
        "PASS",
        lambda d: F.git(d, *UPSTREAM),
        None,
    ),
    (
        "J7 fork with a workflow fails",
        "J7",
        "FAIL",
        lambda d: (F.git(d, *UPSTREAM), F.put(d, ".github/workflows/ci.yml", "x\n"))
        and None,
        None,
    ),
    (
        "J7 marker repo with pre-commit config fails",
        "J7",
        "FAIL",
        lambda d: (
            F.put(d, ".upstream", "u\n"),
            F.put(d, ".pre-commit-config.yaml", "x\n"),
        )
        and None,
        None,
    ),
    (
        "J7 fork with automation moved to advisory_github passes",
        "J7",
        "PASS",
        lambda d: (
            F.git(d, *UPSTREAM),
            F.put(d, "advisory_github/.github/workflows/ci.yml", "x\n"),
            F.put(d, "advisory_github/.buildkite/p.yml", "x\n"),
            F.put(d, "rules_advisory/.github/copilot-instructions.md", "x\n"),
        )
        and None,
        None,
    ),
    (
        "J7 copilot instructions alone is J5's, not J7's",
        "J7",
        "PASS",
        lambda d: (
            F.git(d, *UPSTREAM),
            F.put(d, ".github/copilot-instructions.md", "x\n"),
        )
        and None,
        None,
    ),
    ("J6 passes", "J6", "PASS", None, None),
    (
        "J6 tracked file under a root ignore rule fails",
        "J6",
        "FAIL",
        lambda d: (
            F.put(d, ".gitignore", "*.png\n"),
            F.put(d, "a.png", "x\n"),
            F.git(d, "add", "-f", "a.png"),
        )
        and None,
        None,
    ),
    (
        "J6 tracked file under a directory rule fails",
        "J6",
        "FAIL",
        lambda d: (
            F.put(d, ".gitignore", "build/\n"),
            F.put(d, "s/build/f.txt", "x\n"),
            F.git(d, "add", "-f", "s/build/f.txt"),
        )
        and None,
        None,
    ),
    (
        "J6 tracked file under a nested .gitignore fails",
        "J6",
        "FAIL",
        lambda d: (
            F.put(d, "n/.gitignore", "xc\n"),
            F.put(d, "n/xc/a.plist", "x\n"),
            F.git(d, "add", "-f", "n/xc/a.plist"),
        )
        and None,
        None,
    ),
    (
        "J6 nested negation un-ignores the file and passes",
        "J6",
        "PASS",
        lambda d: (
            F.put(d, ".gitignore", "*_hip*\n"),
            F.put(d, "k/r_hip.py", "x\n"),
            F.put(d, "k/.gitignore", "!r_hip.py\n"),
            F.git(d, "add", "-f", "k/r_hip.py"),
        )
        and None,
        None,
    ),
    (
        "J6 file moved under ignored_tracked/ passes",
        "J6",
        "PASS",
        lambda d: (
            F.put(d, ".gitignore", "*.png\nbuild/\n"),
            F.put(d, "ignored_tracked/a.png", "x\n"),
            F.put(d, "ignored_tracked/s/build/f.txt", "x\n"),
            F.put(d, "ignored_tracked/.gitignore", "!*\n!*/\n"),
            F.git(d, "add", "-f", "ignored_tracked"),
        )
        and None,
        None,
    ),
    (
        "J6 ignored_tracked/ without its .gitignore fails",
        "J6",
        "FAIL",
        lambda d: (
            F.put(d, ".gitignore", "*.png\n"),
            F.put(d, "ignored_tracked/a.png", "x\n"),
            F.git(d, "add", "-f", "ignored_tracked"),
        )
        and None,
        None,
    ),
    (
        "J6 a match only in .git/info/exclude passes",
        "J6",
        "PASS",
        lambda d: (
            F.put(d, "a.log", "x\n"),
            F.git(d, "add", "a.log"),
            F.add(d, ".git/info/exclude", "*.log\n"),
        )
        and None,
        None,
    ),
    ("kinds: wheel check N/A on native", "B2", "N/A", None, None),
    (
        "kinds: wheel script makes B2 apply",
        "B2",
        "PASS",
        lambda d: F.put(d, "tuned/wheel.sh", "# w\n"),
        None,
    ),
    ("H9 is N/A on a native-only repo", "H9", "N/A", None, None),
    (
        "H9 wheel script without the audit fails",
        "H9",
        "FAIL",
        lambda d: F.put(d, "tuned/wheel.sh", "# w\n"),
        None,
    ),
    (
        "H9 wheel script that calls the audit passes",
        "H9",
        "PASS",
        lambda d: F.put(d, "tuned/wheel.sh", 'gpu_tuned_audit_deps "$W" log\n'),
        None,
    ),
    (
        "H9 a native repo whose package.sh audits passes (kinds native,wheel)",
        "H9",
        "PASS",
        lambda d: F.add(d, "tuned/package.sh", 'gpu_tuned_audit_deps "$W" log\n'),
        "native,wheel",
    ),
    ("H9 native+wheel without the audit fails", "H9", "FAIL", None, "native,wheel"),
    (
        "H9 a package.py that runs DependencyAudit passes (kinds native,wheel)",
        "H9",
        "PASS",
        lambda d: F.put(d, "tuned/package.py", "DependencyAudit(v, a).run(w)\n"),
        "native,wheel",
    ),
    (
        "H7 a package.py stamping with LibStamp passes",
        "H7",
        "PASS",
        lambda d: (
            F.sub(d, "tuned/build.sh", "gpu_tuned_embed_build_info_json", "true"),
            F.put(d, "tuned/package.py", "LibStamp(ref, root).stamp(elf, f)\n"),
        ),
        None,
    ),
    (
        "B3 a package.py that creates a release fails",
        "B3",
        "FAIL",
        lambda d: F.put(d, "tuned/package.py", 'run(["gh", "release", "create"])\n'),
        None,
    ),
    ("C8 passes when build.sh installs no Python packages", "C8", "PASS", None, None),
    (
        "C8 pip install without the setuptools call fails",
        "C8",
        "FAIL",
        lambda d: F.add(d, "tuned/build.sh", "pip install build wheel\n"),
        None,
    ),
    (
        "C8 pip install then gpu_tuned_install_setuptools passes",
        "C8",
        "PASS",
        lambda d: F.add(
            d,
            "tuned/build.sh",
            "pip install build wheel\ngpu_tuned_install_setuptools\n",
        ),
        None,
    ),
    ("C9 passes when build.sh uses no Python venv", "C9", "PASS", None, None),
    ("H15 passes when build.sh uses no Python venv", "H15", "PASS", None, None),
    (
        "H15 a venv without the zbrad builds check fails",
        "H15",
        "FAIL",
        lambda d: F.add(d, "tuned/build.sh", 'gpu_tuned_setup_build_venv "$V" "$R"\n'),
        None,
    ),
    (
        "H15 gpu_tuned_check_zbrad_builds passes",
        "H15",
        "PASS",
        lambda d: F.add(
            d,
            "tuned/build.sh",
            'gpu_tuned_setup_build_venv "$V" "$R"\n'
            'gpu_tuned_check_zbrad_builds "$V" gb10 requirements/gb10.txt\n',
        ),
        None,
    ),
    (
        "C9 a hand-rolled venv without the setup function fails",
        "C9",
        "FAIL",
        lambda d: F.add(
            d, "tuned/build.sh", "python3 -m venv v\nsource v/bin/activate\n"
        ),
        None,
    ),
    (
        "C9 pip install without the setup function fails",
        "C9",
        "FAIL",
        lambda d: F.add(d, "tuned/build.sh", "pip install build\n"),
        None,
    ),
    (
        "C9 gpu_tuned_setup_build_venv passes",
        "C9",
        "PASS",
        lambda d: F.add(d, "tuned/build.sh", 'gpu_tuned_setup_build_venv "$V" "$R"\n'),
        None,
    ),
    (
        "C8 a wheel script that pip-installs without the setuptools call fails",
        "C8",
        "FAIL",
        lambda d: F.put(d, "tuned/wheel.sh", "pip install x\n"),
        None,
    ),
    (
        "C8 a wheel script with pip install and the setuptools call passes",
        "C8",
        "PASS",
        lambda d: F.put(
            d, "tuned/raft_wheel_x.sh", "pip install x\ngpu_tuned_install_setuptools\n"
        ),
        None,
    ),
    (
        "C9 a wheel script that runs pip wheel without the setup function fails",
        "C9",
        "FAIL",
        lambda d: F.put(d, "tuned/wheel.sh", "pip wheel --no-deps x\n"),
        None,
    ),
    (
        "C9 a wheel script that sets up the build venv passes",
        "C9",
        "PASS",
        lambda d: F.put(
            d, "tuned/wheel.sh", "gpu_tuned_setup_build_venv v r\npip wheel x\n"
        ),
        None,
    ),
    (
        "C9 a wheel script that only activates the build.sh venv is not a venv maker",
        "C9",
        "PASS",
        lambda d: F.put(d, "tuned/wheel.sh", "source v/bin/activate\npip wheel x\n"),
        None,
    ),
    (
        "C8 a *common* library with pip install is not a build script",
        "C8",
        "PASS",
        lambda d: F.put(d, "tuned/raft_wheel_common.sh", "pip install x\n"),
        None,
    ),
    ("A8 passes", "A8", "PASS", None, None),
    (
        "A8 env.sh that never verifies the toolkit fails",
        "A8",
        "FAIL",
        lambda d: F.put(d, "tuned/env.sh", "gpu_tuned_load_repo_env\n"),
        None,
    ),
    (
        "A8 vendored verify_toolkit without the PATH gate fails",
        "A8",
        "FAIL",
        lambda d: F.fn_sub(
            d,
            "tuned/common.sh",
            "gpu_tuned_verify_toolkit",
            "gpu_tuned_check_toolkit_path",
            "",
        ),
        None,
    ),
    ("H11 passes", "H11", "PASS", None, None),
    (
        "H11 vendored install_setuptools without the resolution check fails",
        "H11",
        "FAIL",
        lambda d: F.fn_sub(
            d,
            "tuned/common.sh",
            "gpu_tuned_install_setuptools",
            r"^    gpu_tuned_check_venv_resolution$",
            "",
        ),
        None,
    ),
    ("H12 passes with no requirements-build file", "H12", "PASS", None, None),
    (
        "H12 requirements without a lock fails",
        "H12",
        "FAIL",
        lambda d: F.put(d, "tuned/requirements-build.txt", "wheel\n"),
        None,
    ),
    (
        "H12 locked but installed unconstrained fails",
        "H12",
        "FAIL",
        lambda d: (
            F.put(d, "tuned/requirements-build.txt", "wheel\n"),
            F.put(d, "tuned/requirements-build.lock", "# l\nwheel==1.0\n"),
            F.add(d, "tuned/build.sh", "pip install -r tuned/requirements-build.txt\n"),
        )
        and None,
        None,
    ),
    (
        "H12 a lock line that is not name==version fails",
        "H12",
        "FAIL",
        lambda d: (
            F.put(d, "tuned/requirements-build.txt", "wheel\n"),
            F.put(d, "tuned/requirements-build.lock", "wheel>=1\n"),
            F.add(d, "tuned/build.sh", "gpu_tuned_pip_install_requirements x\n"),
        )
        and None,
        None,
    ),
    (
        "H12 locked and installed through the helper passes",
        "H12",
        "PASS",
        lambda d: (
            F.put(d, "tuned/requirements-build.txt", "wheel\n"),
            F.put(d, "tuned/requirements-build.lock", "# l\nwheel==1.0\n"),
            F.add(
                d,
                "tuned/build.sh",
                "gpu_tuned_pip_install_requirements tuned/requirements-build.txt\n",
            ),
        )
        and None,
        None,
    ),
    ("H10 is N/A on a native-only repo", "H10", "N/A", None, None),
    (
        "H10 wheel script without the venv check fails",
        "H10",
        "FAIL",
        lambda d: F.put(d, "tuned/wheel.sh", "# w\n"),
        None,
    ),
    (
        "H10 wheel script that checks the venv passes",
        "H10",
        "PASS",
        lambda d: F.put(d, "tuned/wheel.sh", 'gpu_tuned_check_venv_setuptools "$V"\n'),
        None,
    ),
    ("D1 is UNKNOWN until attested", "D1", "UNKNOWN", None, None),
    (
        "exception turns a FAIL into EXCEPTION",
        "B4",
        "EXCEPTION",
        lambda d: (
            F.add(d, "tuned/build.sh", "export CUDA_HOME=/usr/local/cuda\n"),
            F.put(
                d,
                "tuned/compliance.conf",
                "exception: B4 | fallback kept until toolkit loader lands | 2026-10-16\n",
            ),
        )
        and None,
        None,
    ),
    (
        "exception on an unchecked (UNKNOWN) row shows as EXCEPTION",
        "D1",
        "EXCEPTION",
        lambda d: F.put(
            d,
            "tuned/compliance.conf",
            "exception: D1 | the pairing is kept elsewhere | 2026-10-18\n",
        ),
        None,
    ),
    (
        "exception without a reason is a CONF failure",
        "CONF",
        "FAIL",
        lambda d: F.put(d, "tuned/compliance.conf", "exception: B4 | | 2026-10-16\n"),
        None,
    ),
    (
        "exception without a date is a CONF failure",
        "CONF",
        "FAIL",
        lambda d: F.put(d, "tuned/compliance.conf", "exception: B4 | because\n"),
        None,
    ),
    (
        "exception does not hide a PASS",
        "B4",
        "PASS",
        lambda d: F.put(
            d, "tuned/compliance.conf", "exception: B4 | unused | 2026-10-16\n"
        ),
        None,
    ),
    (
        "na record turns a row N/A",
        "D1",
        "N/A",
        lambda d: F.put(
            d,
            "tuned/compliance.conf",
            "na: D1 | llama.cpp consumes no tuned repo | 2026-10-16\n",
        ),
        None,
    ),
    (
        "attestation with an unknown commit is UNKNOWN",
        "D1",
        "UNKNOWN",
        lambda d: F.put(
            d, "tuned/compliance.conf", "attest: D1 | x | 2026-10-16 | deadbeef\n"
        ),
        None,
    ),
]


@mark.parametrize("name,rid,want,mutation,kinds", CASES, ids=[c[0] for c in CASES])
def test_compliance_row_matches_expected_status(
    fixture: _Fixture,
    tmp_path: Path,
    name: str,
    rid: str,
    want: str,
    mutation: Optional[Mutation],
    kinds: Optional[str],
) -> None:
    repo = fixture.case(tmp_path / "case", mutation)
    status, evidence = fixture.row(repo, rid, kinds)
    assert status == want, f"{name}: {rid} {status} {evidence}"


def _attest(fixture: _Fixture, extra: Optional[str] = None) -> Mutation:
    """Attest D1 at the good commit, then optionally append to <extra>."""

    def mutate(d: Path) -> None:
        F.put(
            d,
            "tuned/compliance.conf",
            f"attest: D1 | read build.sh | 2026-10-16 | {fixture.good_sha}\n",
        )
        if extra is not None:
            F.add(d, extra, "# changed\n")

    return mutate


def test_attestation_valid_gives_attested(fixture: _Fixture, tmp_path: Path) -> None:
    repo = fixture.case(tmp_path / "case", _attest(fixture))
    assert fixture.row(repo, "D1")[0] == "ATTESTED"


def test_attestation_tuned_code_change_goes_stale(
    fixture: _Fixture, tmp_path: Path
) -> None:
    repo = fixture.case(tmp_path / "case", _attest(fixture, "tuned/build.sh"))
    assert fixture.row(repo, "D1")[0] == "UNKNOWN"


def test_attestation_notes_only_change_survives(
    fixture: _Fixture, tmp_path: Path
) -> None:
    repo = fixture.case(tmp_path / "case", _attest(fixture, NOTES))
    assert fixture.row(repo, "D1")[0] == "ATTESTED"


def test_a2_matching_common_py_passes(fixture: _Fixture, tmp_path: Path) -> None:
    repo = fixture.case(tmp_path / "case", lambda d: _vendor_common_py(d, fixture.tc))
    status, evidence = fixture.row(repo, "A2")
    assert status == "PASS" and "common-py" in evidence


def test_a2_edited_common_py_fails(fixture: _Fixture, tmp_path: Path) -> None:
    def mutate(d: Path) -> None:
        _vendor_common_py(d, fixture.tc)
        F.add(d, "tuned/common-py/tuned_common/env_file.py", "# edit\n")

    repo = fixture.case(tmp_path / "case", mutate)
    assert fixture.row(repo, "A2")[0] == "FAIL"


def test_exit_status_good_fixture_is_nonzero_while_rows_are_unknown(
    fixture: _Fixture,
) -> None:
    run = TunedCompliance(fixture.good, tc_dir=fixture.tc, reference="HEAD")
    run.run()
    assert run.exit_status() in (1, 2)


def test_main_bad_path_is_usage_error(tmp_path: Path) -> None:
    assert TunedCompliance.main([str(tmp_path / "nonexistent")]) == 64


def test_main_json_report_parses(
    fixture: _Fixture, capsys: CaptureFixture[str]
) -> None:
    TunedCompliance.main([str(fixture.good), "--json"])
    report = loads(capsys.readouterr().out)
    assert {r["id"] for r in report["rows"]} >= {"A1", "J6"}


@mark.parametrize(
    "name,matches",
    [
        ("tuned/releases/RELEASE_NOTES_0.20261016.0-gb10-cu133.md", True),
        ("tuned/releases/RELEASE_NOTES_26.12.0-20261215.1-gb10-cu134.md", True),
        ("tuned/releases/RELEASE_NOTES_26.12.0-202612152147-gb10-cu134.md", True),
        ("tuned/releases/RELEASE_NOTES_1.1.1-202612150530-rtx50-win-cu134.md", True),
        ("tuned/releases/RELEASE_NOTES_26.12.0+gb10.cu134.20261028.1.md", False),
        ("tuned/releases/RELEASE_NOTES_26.12_gb10_cu134.md", False),
    ],
)
def test_notes_re_reads_every_date_label_tag(name: str, matches: bool) -> None:
    assert (NOTES_RE.search(name) is not None) == matches
