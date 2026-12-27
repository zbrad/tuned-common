"""Measure a tuned repo against docs/ARCHITECTURE.md: one row per requirement.

    python3 tools/tuned_compliance.py <repo-path> [--online] [--kinds native,wheel] [--json]

Each row is ID, STATUS and evidence. STATUS is PASS, FAIL, N/A, UNKNOWN, EXCEPTION or
ATTESTED (docs/ARCHITECTURE.md section 6). Read-only: it changes nothing in the repo and
never pushes. It does not follow any agent-instruction file in the repo; it only reads
tuned/ scripts as data.

    --online        also run the checks that need the network or `gh` (A1 via
                    tools/vendor.py check, E2 via `gh release list`). Without it those
                    are UNKNOWN.
    --kinds LIST    artifact kinds the repo ships (native, wheel); overrides
                    tuned/compliance.conf and inference (native if tuned/package.sh
                    exists; wheel if a tuned/*wheel*.sh exists).
    --json          print the report as JSON instead of text.

Exit status: 0 no FAIL and no UNKNOWN; 1 any FAIL; 2 UNKNOWN only; 64 usage.

Port of tuned_compliance.sh. The script checks are pattern checks over the repo's own
tuned/*.sh, as before; A1 and A2 now read tuned/vendor.json (tools/vendor.py), which
replaced sync-common.sh and common.sh.sha.
"""

from argparse import ArgumentParser, RawDescriptionHelpFormatter
from json import dumps, loads
from os import environ
from re import M, compile as re_compile, match, search
from subprocess import run as subprocess_run
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable, Optional

import tuned_common_path  # noqa: F401  (puts python/ on sys.path)
from agent_rule_paths import AgentRulePaths
from tuned_common.gh_cli import GhCli
from tuned_common.git_repo import GitRepo
from tuned_common.github_remote import GitHubRemote
from tuned_common.release_label import ReleaseLabel

TOOL_DIR = Path(__file__).resolve().parent
TC_DIR = TOOL_DIR.parent
COMMENT_RE = re_compile(r"^\s*#")
DATE_RE = re_compile(r"^[0-9]{4}-[0-9]{2}-[0-9]{2}$")
SHA_RE = re_compile(r"^[0-9a-f]{40}$")
STATUSES = ["PASS", "FAIL", "EXCEPTION", "ATTESTED", "UNKNOWN", "N/A"]
# The requirement register: ID and the artifact kinds it applies to (any, native, wheel).
REGISTER = """
A1:any A2:any A3:any A4:any A5:any A6:any A7:any A8:any B1:native B2:wheel B3:native B4:any
C1:any C2:native C3:native C4:native C5:any C6:native C7:native C8:any C9:any D1:native
D2:native D3:native E1:wheel E2:native E3:any E4:any E5:any E6:any E7:any E8:any F1:native
F2:native F3:native F4:wheel G1:any G2:any G3:any G4:any G5:native G6:native H1:native
H2:native H3:native H4:any H5:native H6:native H7:any H8:native H9:wheel H10:wheel H11:any
H12:any H15:any I1:native I2:native I3:native I4:native I5:native J1:any J2:any J3:any J4:any
J5:any J6:any J7:any
"""
# Patterns, translated from the bash tool's grep -E ([[:space:]] is \s).
A4_RE = (
    r"^\s*(export\s+)?(CUDA_[A-Z_]*|TOOLKIT_[A-Z_]*|GPU_TUNED_(DEVICE|TOOLKIT)[A-Z_]*)="
)
A7_RE = r"^\s*(function\s+)?gpu_tuned_[A-Za-z0-9_]+\s*(\(\))?\s*\{"
B3_PKG_RE = r"gh release|git tag|git push|gpu_tuned_publish_release|[\"']release[\"'], *[\"']create|ReleasePublish"
B3_REL_RE = (
    r"^\s*((bash|source|exec)\s+)?\S*(package|build|full_test|pre_package_test|post_package_test)\.sh(\s|$)"
    r"|^\s*(cmake\s+--build|ctest)(\s|$)"
)
B4_RE = (
    r"/usr/local/cuda([^-0-9]|$)|/usr/local/cuda-(\*|\[)|gpu_tuned_installed_cuda_toolkits"
    r"|command\s+-v\s+nvcc|which\s+nvcc|\$\{(FAISS_)?CUDA_(TAG|VER|HOME):?[-=][^}$]"
)
C5_RE = r"\$\(nproc|\$\{?NPROC|nproc\)"
PIP_RE = r"pip3?\s+(install|wheel)|-m\s+pip\s+(install|wheel)"
VENV_USE_RE = r"venv\s+|-m\s+venv|bin/activate|pip3?\s+(install|wheel)"
VENV_MAKE_RE = r"-m\s+venv|uv\s+venv|virtualenv|gpu_tuned_setup_build_venv"
I5_RE = r"gpu_tuned_publish_release|gpu_tuned_publish_ready|gh\s+release\s+create|git\s+(tag|push)"
LOCK_LINE_RE = re_compile(r"^[A-Za-z0-9_.-]+==\S+$")
# Notes of a date-label tag, its leading "v" dropped: <ver>-<YYYYMMDDhhmm> (2026-12-15),
# <ver>-<YYYYMMDD>.<seq> (2026-12-12) and 0.<YYYYMMDD>.<seq> (2026-10-15).
_NOTES_TAG = r"(0\.[0-9]{8}\.[0-9]+|[0-9]+(\.[0-9]+){0,3}-([0-9]{12}|[0-9]{8}\.[0-9]+))"
NOTES_RE = re_compile(
    rf"RELEASE_NOTES_{_NOTES_TAG}-[a-z0-9]+(-[a-z0-9]+)*-cu[0-9]+\.md$"
)
HOSTNAME_RE = r"zspark-[0-9]+|zbrad-(duo|ven[0-9]*)"


class _Usage(Exception):
    """Bad arguments or a path that is not a tuned repo (exit 64)."""


class TunedCompliance:
    """One compliance run over one repo."""

    def __init__(
        self,
        repo: Path,
        online: bool = False,
        kinds: Optional[str] = None,
        tc_dir: Path = TC_DIR,
        reference: Optional[str] = None,
    ) -> None:
        """Read the repo's layout and compliance.conf; nothing is checked yet.

        Args:
            repo: the tuned repo (a git checkout with a tuned/ directory).
            online: run the checks that need the network or gh.
            kinds: comma- or space-separated artifact kinds, overriding the conf.
            tc_dir: the tuned-common checkout the vendored files are compared with.
            reference: the tuned-common ref to compare with; default origin/main as last
                fetched (GPU_TUNED_COMPLIANCE_REF overrides), else HEAD.
        """
        repo = Path(repo)
        if not (repo / ".git").exists():
            raise _Usage(f"{repo} is not a git checkout")
        self.repo = repo.resolve()
        self.t = self.repo / "tuned"
        if not self.t.is_dir():
            raise _Usage(f"{self.repo} has no tuned/ directory")
        self.git = GitRepo(self.repo)
        self.online = online
        self.tc = GitRepo(tc_dir)
        ref = reference or environ.get("GPU_TUNED_COMPLIANCE_REF", "origin/main")
        if self.tc.output("rev-parse", "-q", "--verify", f"{ref}^{{commit}}") is None:
            ref = "HEAD"
        self.tc_ref = ref
        self.tc_ref_sha = self.tc.output("rev-parse", f"{ref}^{{commit}}") or ""
        self.own = self._own_scripts()
        self.exceptions: dict[str, str] = {}
        self.attested: dict[str, tuple[str, str]] = {}
        self.declared_na: dict[str, str] = {}
        self.conf_errors: list[str] = []
        conf_kinds = self._read_conf()
        if kinds:
            conf_kinds = kinds.replace(",", " ")
        if not conf_kinds.strip():
            found = []
            if (self.t / "package.sh").is_file():
                found.append("native")
            if self._glob("*wheel*.sh"):
                found.append("wheel")
            conf_kinds = " ".join(found)
        self.kinds = conf_kinds.split()
        self.rows: list[tuple[str, str, str]] = []

    # ---- reading the repo -------------------------------------------------------------

    def _glob(self, pattern: str) -> list[Path]:
        """Files in tuned/ (not below) matching <pattern>, sorted."""
        return sorted(p for p in self.t.glob(pattern) if p.is_file())

    def _package_files(self) -> list[Path]:
        """tuned/package.sh and, when the shell script launches one, tuned/package.py."""
        return [self.t / "package.sh", self.t / "package.py"]

    def _own_scripts(self) -> list[Path]:
        """The repo's own tuned/**/*.sh: not the vendored copies, data or build trees."""
        own = []
        for path in self.t.rglob("*.sh"):
            rel = path.relative_to(self.t)
            if not path.is_file() or path.name in ("common.sh", "sync-common.sh"):
                continue
            if (
                rel.parts[0] in ("common-data", "devices", "build")
                and len(rel.parts) > 1
            ):
                continue
            if rel.parts[0].startswith("_"):
                continue
            own.append(path)
        return sorted(own, key=lambda p: p.as_posix())

    def _rel(self, path: Path) -> str:
        """<path> relative to the repo, with "/"."""
        return path.relative_to(self.repo).as_posix()

    def nc_grep(self, pattern: str, *files: Path) -> list[str]:
        """Non-comment lines matching <pattern> in the files that exist, as file:line:text."""
        regex = re_compile(pattern)
        hits = []
        for path in files:
            if not path.is_file():
                continue
            text = path.read_text(encoding="utf-8", errors="replace")
            for number, line in enumerate(text.splitlines(), start=1):
                if regex.search(line) and not COMMENT_RE.match(line):
                    hits.append(f"{self._rel(path)}:{number}:{line}")
        return hits

    @staticmethod
    def drop(hits: list[str], pattern: str) -> list[str]:
        """<hits> without those matching <pattern> (grep -vE)."""
        regex = re_compile(pattern)
        return [h for h in hits if not regex.search(h)]

    @staticmethod
    def first(hits: list[str], n: int = 3) -> str:
        """The first <n> hits joined with ";"."""
        return ";".join(hits[:n])

    @staticmethod
    def function_body(path: Path, name: str) -> str:
        """The text from `<name>()` at a line start to the first `}` line (awk range)."""
        lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
        body, inside = [], False
        for line in lines:
            if not inside and line.startswith(f"{name}()"):
                inside = True
            if inside:
                body.append(line)
                if line.startswith("}"):
                    break
        return "\n".join(body)

    def _read_conf(self) -> str:
        """Read tuned/compliance.conf; return its kinds (or "")."""
        conf = self.t / "compliance.conf"
        kinds = ""
        if not conf.is_file():
            return kinds
        for line in conf.read_text(encoding="utf-8").splitlines():
            if not line.strip() or match(r"^\s*#", line):
                continue
            key, _, body = line.partition(":")
            fields = [f.strip() for f in body.split("|")] + ["", "", "", ""]
            a, b, c, d = fields[:4]
            if key == "kinds":
                kinds = body
            elif key in ("exception", "na"):
                if not a or not b or not DATE_RE.match(c):
                    self.conf_errors.append(
                        f"{key}: needs 'ID | reason | YYYY-MM-DD' (got: {line})"
                    )
                elif key == "exception":
                    self.exceptions[a] = f"{b} ({c})"
                else:
                    self.declared_na[a] = f"{b} ({c})"
            elif key == "attest":
                if not a or not b or not DATE_RE.match(c) or not d:
                    self.conf_errors.append(
                        f"attest: needs 'ID | note | YYYY-MM-DD | commit' (got: {line})"
                    )
                else:
                    self.attested[a] = (f"{b} ({c})", d)
            else:
                self.conf_errors.append(f"unknown record '{key}'")
        return kinds

    def attest_valid(self, commit: str) -> bool:
        """The attested commit is an ancestor of HEAD and tuned/ code is unchanged since."""
        if self.git.output("cat-file", "-e", f"{commit}^{{commit}}") is None:
            return False
        if self.git.raw("merge-base", "--is-ancestor", commit, "HEAD").returncode != 0:
            return False
        excluded = [":!tuned/releases", ":!tuned/docs", ":!tuned/compliance.conf"]
        diff = self.git.raw("diff", "--quiet", commit, "HEAD", "--", "tuned", *excluded)
        return diff.returncode == 0

    def tracked(self, rel: str) -> bool:
        """<rel> is tracked in the repo."""
        return self.git.raw("ls-files", "--error-unmatch", rel).returncode == 0

    def tc_blob(self, rev: str, path: str) -> Optional[bytes]:
        """tuned-common's <path> at <rev>, or None."""
        result = self.tc.raw("cat-file", "blob", f"{rev}:{path}")
        return result.stdout if result.returncode == 0 else None

    def tc_paths(self, rev: str, pattern: str) -> list[str]:
        """tuned-common file paths at <rev> matching <pattern>."""
        listing = self.tc.output("ls-tree", "-r", "--name-only", rev) or ""
        return sorted(p for p in listing.splitlines() if match(pattern, p))

    # ---- the checks: each returns (STATUS, evidence) ----------------------------------

    def chk_A1(self) -> tuple[str, str]:
        """common.sh is tuned-common's at the recorded commit, and that is the reference."""
        missing = [
            f for f in ("common.sh", "vendor.json") if not self.tracked(f"tuned/{f}")
        ]
        if missing:
            return (
                "FAIL",
                "not tracked: " + " ".join(missing) + " (run tools/vendor.py sync)",
            )
        record = loads((self.t / "vendor.json").read_text(encoding="utf-8"))
        sha = record.get("commit") or ""
        if not SHA_RE.match(sha):
            return "FAIL", "vendor.json records no synced commit"
        if self.tc.output("cat-file", "-e", f"{sha}^{{commit}}") is None:
            return (
                "UNKNOWN",
                f"vendor.json {sha[:9]} is not in the local tuned-common clone (fetch it)",
            )
        local = (self.t / "common.sh").read_bytes()
        if self.tc_blob(sha, "tuned-common.sh") != local:
            return (
                "FAIL",
                f"common.sh differs from tuned-common at its own recorded {sha[:9]} (edited in place)",
            )
        ref, ref_sha = self.tc_ref, self.tc_ref_sha
        if self.tc_blob(ref_sha, "tuned-common.sh") != local:
            behind = self.tc.output(
                "rev-list", "--count", f"{sha}..{ref_sha}", "--", "tuned-common.sh"
            )
            return (
                "FAIL",
                f"common.sh is {sha[:9]}; tuned-common {ref} ({ref_sha[:9]}) changed "
                f"tuned-common.sh in {behind} commits since",
            )
        if not self.online:
            return (
                "PASS",
                f"common.sh = tuned-common {ref} ({ref_sha[:9]}, as last fetched); "
                "vendor.py check not run (offline)",
            )
        check = subprocess_run(
            [
                sys.executable,
                str(TOOL_DIR / "vendor.py"),
                "--repo",
                str(self.repo),
                "check",
            ],
            capture_output=True,
            check=False,
        )
        if check.returncode != 0:
            return "FAIL", "vendor.py check exits non-zero"
        return (
            "PASS",
            f"common.sh = tuned-common {ref} ({ref_sha[:9]}); vendor.py check ok",
        )

    def chk_A2(self) -> tuple[str, str]:
        """common-data (and common-py, if present) match tuned-common's reference."""
        bad = []
        if self.tracked("tuned/sync-common.sh"):
            bad.append("sync-common.sh-retired")
        data = self.t / "common-data"
        if not data.is_dir():
            extra = f"; {' '.join(bad)}" if bad else ""
            return "FAIL", f"tuned/common-data/ missing{extra}"
        rev = self.tc_ref_sha
        for path in self.tc_paths(rev, r"^(toolkits/[^/]+\.env|devices/[^/]+\.conf)$"):
            local = data / path
            if not local.is_file() or local.read_bytes() != self.tc_blob(rev, path):
                bad.append(path)
        py = self.t / "common-py"
        if py.is_dir():
            for path in self.tc_paths(rev, r"^python/tuned_common/[^/]+\.py$"):
                local = py / path.removeprefix("python/")
                if not local.is_file() or local.read_bytes() != self.tc_blob(rev, path):
                    bad.append(f"common-py/{path.removeprefix('python/')}")
        if bad:
            return "FAIL", "missing or different: " + " ".join(bad)
        what = "common-data toolkits/devices" + (
            " and common-py" if py.is_dir() else ""
        )
        return "PASS", f"{what} match tuned-common {self.tc_ref} ({rev[:9]})"

    def chk_A3(self) -> tuple[str, str]:
        """env.sh loads and verifies the toolkit and the repo env; repo.env exists."""
        env = self.t / "env.sh"
        if not env.is_file():
            return "FAIL", "tuned/env.sh missing"
        miss = []
        if not self.nc_grep("gpu_tuned_select_toolkit", env):
            for fn in ("gpu_tuned_load_toolkit", "gpu_tuned_verify_toolkit"):
                if not self.nc_grep(fn, env):
                    miss.append(fn)
        if not self.nc_grep("gpu_tuned_load_repo_env", env):
            miss.append("gpu_tuned_load_repo_env")
        if not (self.t / "repo.env").is_file():
            miss.append("repo.env")
        if miss:
            return "FAIL", "env.sh/repo.env lacks: " + " ".join(miss)
        return "PASS", "env.sh calls the three loaders; repo.env present"

    def chk_A4(self) -> tuple[str, str]:
        """repo.env sets no device, toolkit or CUDA_* key."""
        env = self.t / "repo.env"
        if not env.is_file():
            return "UNKNOWN", "no tuned/repo.env"
        regex = re_compile(A4_RE)
        lines = env.read_text(encoding="utf-8").splitlines()
        hits = [
            f"tuned/repo.env:{n}:{l}" for n, l in enumerate(lines, 1) if regex.search(l)
        ]
        if hits:
            return "FAIL", self.first(hits)
        return "PASS", "repo.env sets no device/toolkit/CUDA_* key"

    def chk_A5(self) -> tuple[str, str]:
        """GPU_TUNED_NO_ERR_TRAP is not set in the repo's scripts."""
        hits = self.nc_grep(
            "GPU_TUNED_NO_ERR_TRAP", *self.own, self.t / "env.sh", self.t / "repo.env"
        )
        if hits:
            return "FAIL", self.first(hits)
        return "PASS", "GPU_TUNED_NO_ERR_TRAP not set in the repo's scripts"

    def chk_A6(self) -> tuple[str, str]:
        """Every vendored toolkit defines TOOLKIT_NCCL_VERSION."""
        toolkits = sorted((self.t / "common-data" / "toolkits").glob("*.env"))
        if not toolkits:
            return "UNKNOWN", "no vendored toolkits (see A2)"
        bad = []
        for path in toolkits:
            if "-cu" in path.name:
                continue  # a <variant>-<id>.env override, not a toolkit
            text = path.read_text(encoding="utf-8")
            if not search(r"^TOOLKIT_NCCL_VERSION=", text, M):
                bad.append(path.name)
        if bad:
            return "FAIL", "missing TOOLKIT_NCCL_VERSION: " + " ".join(bad)
        return "PASS", "every vendored toolkit defines TOOLKIT_NCCL_VERSION"

    def chk_A7(self) -> tuple[str, str]:
        """No gpu_tuned_* function is defined outside the vendored common.sh."""
        hits = sorted(set(self.nc_grep(A7_RE, *self.own, self.t / "env.sh")))
        if hits:
            return "FAIL", self.first(hits)
        return "PASS", "no gpu_tuned_* function defined outside the vendored common.sh"

    def chk_A8(self) -> tuple[str, str]:
        """env.sh verifies the toolkit, and the vendored verify runs the PATH gate."""
        env, common = self.t / "env.sh", self.t / "common.sh"
        if not env.is_file() or not common.is_file():
            return "UNKNOWN", "no tuned/env.sh or tuned/common.sh"
        if not self.nc_grep("gpu_tuned_select_toolkit|gpu_tuned_verify_toolkit", env):
            return (
                "FAIL",
                "env.sh neither selects nor verifies the toolkit, so the PATH gate never runs",
            )
        if "gpu_tuned_check_toolkit_path" in self.function_body(
            common, "gpu_tuned_verify_toolkit"
        ):
            return (
                "PASS",
                "env.sh verifies the toolkit and the vendored gpu_tuned_verify_toolkit runs the PATH gate",
            )
        return (
            "FAIL",
            "the vendored common.sh's gpu_tuned_verify_toolkit does not call gpu_tuned_check_toolkit_path (sync tuned-common)",
        )

    def chk_B1(self) -> tuple[str, str]:
        """The six entry points exist. The two test stages go by their stage names
        (pre_package_test, post_package_test; user, 2026-12-20) or, until a repo is
        renamed, by the old ones (full_test, smoke_test)."""
        stages = [
            ("build",),
            ("pre_package_test", "full_test"),
            ("package",),
            ("post_package_test", "smoke_test"),
            ("release",),
            ("publish",),
        ]
        miss = [
            " or ".join(f"{n}.sh" for n in names)
            for names in stages
            if not any((self.t / f"{n}.sh").is_file() for n in names)
        ]
        if miss:
            return "FAIL", "missing: " + "; ".join(miss)
        old = [n for n in ("full_test", "smoke_test") if (self.t / f"{n}.sh").is_file()]
        note = (
            f"; old stage names to rename: {' '.join(f'{n}.sh' for n in old)}"
            if old
            else ""
        )
        return (
            "PASS",
            f"the six entry points exist (no-default-toolkit behaviour is B4/A3){note}",
        )

    def chk_B2(self) -> tuple[str, str]:
        """A wheel script exists."""
        wheels = self._glob("*wheel*.sh")
        if not wheels:
            return "FAIL", "no tuned/*wheel*.sh"
        names = " ".join(f"./{p.name}" for p in wheels)
        return (
            "PASS",
            f"wheel script(s): {names} (test/release stage order is read by a person)",
        )

    def chk_B3(self) -> tuple[str, str]:
        """package.sh does not publish; release.sh does not build, test or package."""
        package, release = self.t / "package.sh", self.t / "release.sh"
        if not package.is_file() or not release.is_file():
            return "UNKNOWN", "package.sh or release.sh missing (see B1)"
        p = self.drop(
            self.nc_grep(B3_PKG_RE, *self._package_files()),
            r"echo|die |printf|>&2|refus|grep ",
        )
        r = self.nc_grep(B3_REL_RE, release)
        if p or r:
            return (
                "FAIL",
                f"package.sh publishes: {self.first(p, 2)}; release.sh builds/packages: {self.first(r, 2)}",
            )
        return (
            "PASS",
            "package.sh does not tag/publish; release.sh does not build/test/package (pattern check; stage order still read by a person)",
        )

    def chk_B4(self) -> tuple[str, str]:
        """No toolkit chosen by guessing or by a literal default."""
        hits = self.drop(
            self.nc_grep(B4_RE, *self.own, self.t / "env.sh"), r"echo|printf|>&2"
        )
        if hits:
            return "FAIL", self.first(sorted(set(hits)))
        return "PASS", "no toolkit guessed or defaulted outside the toolkit data"

    def chk_C5(self) -> tuple[str, str]:
        """No bare nproc default."""
        hits = self.drop(self.nc_grep(C5_RE, *self.own), "gpu_tuned_jobs")
        if hits:
            return "FAIL", f"{len(hits)} bare nproc use(s): {self.first(hits)}"
        return "PASS", "no bare nproc default"

    def py_build_scripts(self) -> list[Path]:
        """build.sh, wheel.sh and *wheel*.sh that build Python packages (C8, C9, H11).

        Libraries (*common*) and validation scripts (*validate*) are not build scripts,
        and a script that only activates build.sh's venv relies on build.sh's setup.
        """
        found = {p for p in (self.t / "build.sh", self.t / "wheel.sh") if p.is_file()}
        found.update(self._glob("*wheel*.sh"))
        scripts = []
        for path in sorted(found, key=lambda p: p.as_posix()):
            if "common" in path.name or "validate" in path.name:
                continue
            if (
                path.name != "build.sh"
                and self.nc_grep("bin/activate", path)
                and not self.nc_grep(VENV_MAKE_RE, path)
            ):
                continue
            scripts.append(path)
        return scripts

    def _py_build_check(
        self, uses: str, needs: str
    ) -> tuple[int, list[str], list[str]]:
        """Of the Python build scripts using <uses>: how many, which call <needs>, which not."""
        good, bad = [], []
        for path in self.py_build_scripts():
            if not self.nc_grep(uses, path):
                continue
            (good if self.nc_grep(needs, path) else bad).append(path.name)
        return len(good) + len(bad), good, bad

    def chk_C8(self) -> tuple[str, str]:
        """A build script that pip-installs calls gpu_tuned_install_setuptools."""
        if not (self.t / "build.sh").is_file():
            return "UNKNOWN", "no tuned/build.sh"
        n, good, bad = self._py_build_check(PIP_RE, "gpu_tuned_install_setuptools")
        if n == 0:
            return (
                "PASS",
                "no build script installs Python packages, so there is no build setuptools",
            )
        if bad:
            return (
                "FAIL",
                "pip install without gpu_tuned_install_setuptools (the build venv keeps upstream's capped setuptools) in: "
                + " ".join(bad),
            )
        return "PASS", "gpu_tuned_install_setuptools in: " + " ".join(good)

    def chk_C9(self) -> tuple[str, str]:
        """A build script that uses a venv sets it up with gpu_tuned_setup_build_venv."""
        if not (self.t / "build.sh").is_file():
            return "UNKNOWN", "no tuned/build.sh"
        n, good, bad = self._py_build_check(VENV_USE_RE, "gpu_tuned_setup_build_venv")
        if n == 0:
            return "PASS", "no build script uses a Python venv"
        if bad:
            return (
                "FAIL",
                "makes or uses a Python venv without gpu_tuned_setup_build_venv in: "
                + " ".join(bad),
            )
        return "PASS", "gpu_tuned_setup_build_venv in: " + " ".join(good)

    def chk_H15(self) -> tuple[str, str]:
        """A build script that uses a venv checks it holds zbrad's builds only."""
        if not (self.t / "build.sh").is_file():
            return "UNKNOWN", "no tuned/build.sh"
        n, good, bad = self._py_build_check(VENV_USE_RE, "gpu_tuned_check_zbrad_builds")
        if n == 0:
            return "PASS", "no build script uses a Python venv"
        if bad:
            return (
                "FAIL",
                "uses a Python venv without gpu_tuned_check_zbrad_builds (a non-zbrad "
                "build of a zbrad-published package could be built or tested against) "
                "in: " + " ".join(bad),
            )
        return "PASS", "gpu_tuned_check_zbrad_builds in: " + " ".join(good)

    @staticmethod
    def release_tag_ok(tag: str) -> bool:
        """gpu_tuned_check_release_tag: the tag carries a date label."""
        return ReleaseLabel.date_label(tag) is not None

    def chk_E2(self) -> tuple[str, str]:
        """The newest release is a date label."""
        if not self.online:
            return "UNKNOWN", "needs gh (rerun with --online)"
        url = self.git.output("remote", "get-url", "origin") or ""
        remote = GitHubRemote.parse(url)
        if remote is None:
            return "UNKNOWN", f"origin is not a github.com repo: {url or '(none)'}"
        slug = remote.slug
        listing = GhCli().output(
            "release", "list", repo=slug, limit=200, json="tagName", jq=".[].tagName"
        )
        if listing is None:
            return "UNKNOWN", f"gh release list failed for {slug}"
        tags = listing.split()
        if not tags:
            return "UNKNOWN", f"no releases on {slug}"
        bad = " ".join(t for t in tags if not self.release_tag_ok(t))
        if not self.release_tag_ok(tags[0]):
            return (
                "FAIL",
                f"newest release {tags[0]} has no date label (older-form tags: {bad})",
            )
        return (
            "PASS",
            f"newest release {tags[0]} is a date label ({len(tags)} releases; older-form kept per E7: {bad or 'none'})",
        )

    def chk_E6(self) -> tuple[str, str]:
        """A commit count is information only."""
        hits = self.nc_grep(r"rev-list\s+--count", *self.own)
        if hits:
            return (
                "UNKNOWN",
                f"commit count used, a person must confirm it is information only: {self.first(hits)}",
            )
        return "PASS", "no commit count in the repo's scripts"

    def chk_G5(self) -> tuple[str, str]:
        """The post-package test (post_package_test.sh, or smoke_test.sh before the
        rename) proves the package's libraries are what run."""
        found = [
            self.t / n
            for n in ("post_package_test.sh", "smoke_test.sh")
            if (self.t / n).is_file()
        ]
        if not found:
            return "UNKNOWN", "no post_package_test.sh or smoke_test.sh (see B1)"
        smoke = found[0]
        if self.nc_grep("gpu_tuned_verify_resolves_in", smoke):
            return "PASS", f"{smoke.name} calls gpu_tuned_verify_resolves_in"
        return (
            "UNKNOWN",
            "no gpu_tuned_verify_resolves_in call (a Python repo may prove it by mapped libraries; a person reads it)",
        )

    def chk_H1(self) -> tuple[str, str]:
        """package.sh writes package-info.txt and a .sha256."""
        package = self.t / "package.sh"
        if not package.is_file():
            return "UNKNOWN", "no package.sh"
        miss = []
        files = self._package_files()
        if not self.nc_grep(r"package-info\.txt", *files):
            miss.append("package-info.txt")
        if not self.nc_grep(
            r"\.sha256|gpu_tuned_write_sha256_sidecar|Sha256Sidecar", *files
        ):
            miss.append("sha256-sidecar")
        if miss:
            return "FAIL", "package.sh (or package.py) does not mention: " + " ".join(
                miss
            )
        return (
            "PASS",
            "package.sh writes package-info.txt and a .sha256 (the checks themselves are read by a person)",
        )

    def chk_H7(self) -> tuple[str, str]:
        """A JSON build-info stamp, not free text."""
        pattern = "gpu_tuned_embed_build_info_json|gpu_tuned_stamp_lib_json|gpu_tuned_write_build_info_json|LibStamp"
        hits = self.nc_grep(pattern, *self.own, self.t / "package.py")
        if hits:
            return "PASS", self.first(hits, 2)
        return (
            "FAIL",
            "no gpu_tuned_stamp_lib_json / gpu_tuned_embed_build_info_json call (free-text stamp)",
        )

    def _wheel_call(self, fn: str, missing: str) -> tuple[str, str]:
        """PASS if package.sh(/.py) or a *wheel*.sh calls <fn>, else FAIL with <missing>."""
        hits = self.nc_grep(fn, *self._package_files(), *self._glob("*wheel*.sh"))
        if hits:
            return "PASS", self.first(hits, 2)
        return "FAIL", missing

    def chk_H9(self) -> tuple[str, str]:
        """The dependency audit runs."""
        return self._wheel_call(
            "gpu_tuned_audit_deps|DependencyAudit",
            "no gpu_tuned_audit_deps call in package.sh or the wheel script (no dependency audit)",
        )

    def chk_H10(self) -> tuple[str, str]:
        """The shipping venv's setuptools is checked."""
        return self._wheel_call(
            "gpu_tuned_check_venv_setuptools",
            "no gpu_tuned_check_venv_setuptools call in package.sh or the wheel script (a wheel can ship from a build venv with an old setuptools)",
        )

    def chk_H11(self) -> tuple[str, str]:
        """The vendored install_setuptools runs the venv tool-resolution check."""
        common = self.t / "common.sh"
        if not common.is_file():
            return "UNKNOWN", "no tuned/common.sh"
        if not self.py_build_scripts():
            return "PASS", "no build script makes a Python build venv"
        if "gpu_tuned_check_venv_resolution" in self.function_body(
            common, "gpu_tuned_install_setuptools"
        ):
            return (
                "PASS",
                "the vendored gpu_tuned_install_setuptools runs the venv tool-resolution check",
            )
        return (
            "FAIL",
            "the vendored common.sh's gpu_tuned_install_setuptools does not call gpu_tuned_check_venv_resolution (sync tuned-common)",
        )

    def chk_H12(self) -> tuple[str, str]:
        """Build requirements are locked and installed through the lock."""
        reqs = self._glob("requirements-build*.txt")
        if not reqs:
            return "PASS", "no tuned/requirements-build*.txt, so nothing to lock"
        bad = []
        for req in reqs:
            lock = req.with_suffix(".lock")
            if not lock.is_file():
                bad.append(f"{req.name}:no-lock")
                continue
            lines = lock.read_text(encoding="utf-8").splitlines()
            wrong = [
                l
                for l in lines
                if not match(r"^\s*(#|$)", l) and not LOCK_LINE_RE.match(l)
            ]
            if wrong:
                bad.append(f"{lock.name}:{len(wrong)}-line(s)-not-name==version")
        if bad:
            return "FAIL", "lock problem: " + " ".join(bad)
        if self.nc_grep("gpu_tuned_pip_install_requirements", *self.own):
            return (
                "PASS",
                f"{len(reqs)} requirements file(s) locked and installed through gpu_tuned_pip_install_requirements",
            )
        return (
            "FAIL",
            "the requirements are locked but no script installs them through gpu_tuned_pip_install_requirements",
        )

    def chk_I1(self) -> tuple[str, str]:
        """release.sh runs the gates."""
        release = self.t / "release.sh"
        if not release.is_file():
            return "UNKNOWN", "no release.sh"
        if self.nc_grep("gpu_tuned_release_gates", release):
            return (
                "PASS",
                "release.sh runs gpu_tuned_release_gates (smoke log, package-info, DRAFT and the other common gates)",
            )
        miss = [k for k in ("package-info", "DRAFT") if not self.nc_grep(k, release)]
        # The post-package log, by the stage name or, until a repo is renamed, the old one.
        if not any(
            self.nc_grep(k, release)
            for k in ("POST_PACKAGE_TEST_RESULTS", "SMOKE_RESULTS")
        ):
            miss.insert(0, "POST_PACKAGE_TEST_RESULTS")
        if miss:
            return "FAIL", "release.sh does not mention: " + " ".join(miss)
        return (
            "PASS",
            "release.sh mentions the smoke log, package-info and the DRAFT gate (dry run is NYI here)",
        )

    def chk_I2(self) -> tuple[str, str]:
        """Date-label release notes are tracked, none DRAFT."""
        listing = self.git.output("ls-files", "tuned/releases/RELEASE_NOTES_*.md") or ""
        notes = [n for n in listing.splitlines() if NOTES_RE.search(n)]
        if not notes:
            return "FAIL", "no tracked date-label RELEASE_NOTES_<tag>.md"
        bad = [
            n.rsplit("/", 1)[-1]
            for n in notes
            if "DRAFT" in (self.repo / n).read_text(encoding="utf-8", errors="replace")
        ]
        if bad:
            return "FAIL", "tracked notes still DRAFT: " + " ".join(bad)
        return "PASS", f"{len(notes)} tracked date-label notes, none DRAFT"

    def chk_I5(self) -> tuple[str, str]:
        """release.sh cannot publish; publish.sh publishes only from the marker."""
        release, publish = self.t / "release.sh", self.t / "publish.sh"
        if not release.is_file() or not publish.is_file():
            return (
                "FAIL",
                "release.sh and publish.sh are both required (release gates, publish publishes)",
            )
        r = self.drop(
            self.nc_grep(I5_RE, release), r"echo|printf|>&2|^[^:]*:[0-9]+:\s*#"
        )
        if r:
            return "FAIL", f"release.sh publishes or tags: {self.first(r, 2)}"
        if not self.nc_grep("gpu_tuned_publish_ready", publish):
            return "FAIL", "publish.sh does not call gpu_tuned_publish_ready"
        return (
            "PASS",
            "release.sh cannot publish; publish.sh publishes only from the ready-marker (gpu_tuned_publish_ready)",
        )

    def chk_J1(self) -> tuple[str, str]:
        """No Co-Authored-By trailer in recent tuned/ commits."""
        log = self.git.output("log", "-60", "--format=%B", "--", "tuned") or ""
        n = sum(1 for l in log.splitlines() if match(r"(?i)^co-authored-by:", l))
        if n:
            return (
                "FAIL",
                f"{n} Co-Authored-By trailer(s) in the last 60 tuned/ commits",
            )
        return "PASS", "no Co-Authored-By in the last 60 commits touching tuned/"

    def chk_J3(self) -> tuple[str, str]:
        """No real hostnames in tuned/ or docs/."""
        hits = (
            self.git.output("grep", "-nE", HOSTNAME_RE, "--", "tuned", "docs") or ""
        ).splitlines()
        if hits:
            return "FAIL", f"{len(hits)} hit(s): {self.first(hits, 2)}"
        return "PASS", "no real hostnames in tuned/ or docs/"

    def from_upstream(self) -> bool:
        """A fork (`upstream` remote) or a repo carrying the .upstream marker."""
        return self.git.is_fork() or AgentRulePaths.has_upstream_marker(self.repo)

    def chk_J5(self) -> tuple[str, str]:
        """A fork tracks no agent rule file at a default-loaded path."""
        if not self.from_upstream():
            return "N/A", "no upstream remote or .upstream marker: not a fork"
        rules = AgentRulePaths.load()
        files = [
            f
            for f in (self.git.output("ls-files") or "").splitlines()
            if rules.is_loadable(f)
        ]
        if files:
            return "FAIL", f"{len(files)} tracked at default paths: {self.first(files)}"
        return "PASS", "no agent rule file at a default-loaded path"

    def chk_J7(self) -> tuple[str, str]:
        """A fork tracks no upstream automation outside the quarantine homes."""
        if not self.from_upstream():
            return "N/A", "no upstream remote or .upstream marker: not a fork"
        rules = AgentRulePaths.load()
        files = [
            f
            for f in (self.git.output("ls-files") or "").splitlines()
            if rules.is_automation(f)
        ]
        if files:
            return "FAIL", (
                f"{len(files)} upstream automation file(s) outside advisory_github/ "
                "(dotfiles quarantine_instructions.py --apply): " + self.first(files)
            )
        return "PASS", "no upstream automation outside the quarantine homes"

    def chk_J6(self) -> tuple[str, str]:
        """No tracked file matches one of the repo's own .gitignore rules."""
        out = (
            self.git.output("ls-files", "-ci", "--exclude-per-directory=.gitignore")
            or ""
        )
        files = out.splitlines()
        if files:
            return "FAIL", (
                f"{len(files)} tracked file(s) match a repo .gitignore rule (move to "
                "ignored_tracked/, or un-ignore with a negation): " + self.first(files)
            )
        return "PASS", "no tracked file matches one of the repo's own .gitignore rules"

    # ---- the run ----------------------------------------------------------------------

    def applies(self, need: str) -> bool:
        """The requirement applies to the kinds this repo ships."""
        return bool(self.kinds) if need == "any" else need in self.kinds

    def run(self) -> list[tuple[str, str, str]]:
        """Every row of the register, with exceptions and attestations applied."""
        for entry in REGISTER.split():
            rid, need = entry.split(":")
            if rid in self.declared_na:
                self.rows.append((rid, "N/A", f"declared: {self.declared_na[rid]}"))
                continue
            if not self.applies(need):
                kinds = " ".join(self.kinds) or "none"
                self.rows.append(
                    (rid, "N/A", f"repo ships kinds: {kinds}; {rid} applies to {need}")
                )
                continue
            check: Optional[Callable[[], tuple[str, str]]] = getattr(
                self, f"chk_{rid}", None
            )
            if check is None:
                status, evidence = (
                    "UNKNOWN",
                    "no mechanical check; a person reads it and attests (compliance.conf)",
                )
            else:
                status, evidence = check()
            if status in ("FAIL", "UNKNOWN") and rid in self.exceptions:
                status, evidence = (
                    "EXCEPTION",
                    f"{self.exceptions[rid]} -- was: {evidence}",
                )
            elif status == "UNKNOWN" and rid in self.attested:
                note, commit = self.attested[rid]
                if self.attest_valid(commit):
                    status, evidence = "ATTESTED", f"{note}, commit {commit[:9]}"
                else:
                    evidence = f"attestation commit {commit[:9]} is stale or not an ancestor; tuned/ changed since -- read it again"
            self.rows.append((rid, status, evidence))
        for error in self.conf_errors:
            self.rows.append(("CONF", "FAIL", f"compliance.conf: {error}"))
        return self.rows

    def counts(self) -> dict[str, int]:
        """Rows per status."""
        return {s: sum(1 for r in self.rows if r[1] == s) for s in STATUSES}

    def exit_status(self) -> int:
        """1 if any FAIL, 2 if any UNKNOWN, else 0."""
        counts = self.counts()
        return 1 if counts["FAIL"] else 2 if counts["UNKNOWN"] else 0

    def report(self) -> dict[str, object]:
        """The run as a JSON-ready dict."""
        dirty = self.git.raw("diff", "--quiet", "HEAD", "--", "tuned").returncode != 0
        return {
            "repo": self.git.output("remote", "get-url", "origin") or str(self.repo),
            "date": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
            "repo_commit": (self.git.output("rev-parse", "HEAD") or "")[:12],
            "tuned_uncommitted": dirty,
            "tool_commit": (self.tc.output("rev-parse", "HEAD") or "")[:12],
            "reference": {"ref": self.tc_ref, "commit": self.tc_ref_sha[:12]},
            "kinds": self.kinds,
            "mode": "online" if self.online else "offline",
            "rows": [{"id": i, "status": s, "evidence": e} for i, s, e in self.rows],
            "counts": self.counts(),
        }

    def text(self) -> str:
        """The run as the bash tool printed it."""
        r = self.report()
        dirty = " (tuned/ has uncommitted changes)" if r["tuned_uncommitted"] else ""
        lines = [
            f"tuned compliance: {r['repo']}",
            f"  date          {r['date']}",
            f"  repo commit   {r['repo_commit']}{dirty}",
            f"  tuned-common  {r['tool_commit']} tool, {self.tc_ref} {self.tc_ref_sha[:12]} reference",
            f"  kinds         {' '.join(self.kinds) or 'none'}   mode: {r['mode']}",
            "",
        ]
        lines += [f"{i:<5} {s:<9} {e}" for i, s, e in self.rows]
        c = self.counts()
        lines += [
            "",
            f"PASS {c['PASS']}  FAIL {c['FAIL']}  EXCEPTION {c['EXCEPTION']}  "
            f"ATTESTED {c['ATTESTED']}  UNKNOWN {c['UNKNOWN']}  N/A {c['N/A']}",
        ]
        return "\n".join(lines)

    @staticmethod
    def main(argv: Optional[list[str]] = None) -> int:
        """The command line; returns the exit status."""
        parser = ArgumentParser(
            description=__doc__.split("\n\n")[0],
            formatter_class=RawDescriptionHelpFormatter,
            epilog=__doc__.split("\n\n", 1)[1],
        )
        parser.add_argument("repo", type=Path)
        parser.add_argument("--online", action="store_true")
        parser.add_argument("--kinds")
        parser.add_argument("--json", action="store_true")
        try:
            args = parser.parse_args(argv)
        except SystemExit as stop:
            return 0 if stop.code == 0 else 64
        try:
            run = TunedCompliance(args.repo, online=args.online, kinds=args.kinds)
        except _Usage as usage:
            print(f"ERROR: {usage}", file=sys.stderr)
            return 64
        run.run()
        print(dumps(run.report(), indent=2) if args.json else run.text())
        return run.exit_status()


if __name__ == "__main__":
    sys.exit(TunedCompliance.main())
