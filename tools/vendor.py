"""Vendor tuned-common into a consumer repo, and check that the vendored copy is current.

    python3 tools/vendor.py --repo <consumer> check
    python3 tools/vendor.py --repo <consumer> sync [<ref>]
    python3 tools/vendor.py --repo <consumer> render

Run from a tuned-common checkout; nothing is copied into the consumer except the files
it vendors. Replaces sync-common.sh, which every consumer carried a copy of and which
fetched from GitHub with curl and jq. This reads the local checkout's commits instead
(after `git fetch origin`), so a sync needs only git and Python, on Linux and Windows.

What is vendored, for a consumer with a tuned/ directory (a repo without one keeps
tuned-common.sh at its root, and the same names sit beside it):

    tuned-common.sh               -> tuned/common.sh                       always
    devices/*.conf, toolkits/*.env,
    constraints/*.txt             -> tuned/common-data/<same path>          if that dir exists
    python/tuned_common/*.py      -> tuned/common-py/tuned_common/<name>    always (tuned/ layout)

A consumer opts in to common-data by creating it; common-py is always vendored into a
tuned/ directory, since the shell library is moving onto that package (2026-12-11). A
root-layout repo opts in to common-py the same way, by creating the directory.

The record is tuned/vendor.json: the tuned-common commit last synced (the merge base
for the next sync) and what the last run did to each file. It has no timestamp, so a
sync that changes nothing leaves it byte-identical; commit it with the sync. Beside it, tuned/vendor.md is the same record for
people: written from vendor.json on every sync (render rewrites it without syncing), never
edited by hand, and check fails if it does not match vendor.json.

A sync is a merge, not an overwrite. For each file, with base = its content at the
recorded commit:

    local == upstream             -> unchanged
    local == base                 -> updated to upstream
    base == upstream              -> kept (local edits; upstream did not move)
    all three differ              -> git merge-file: a clean merge is applied, a conflict
                                     is refused and upstream's version saved beside it
    no base for the file          -> updated; the local copy is saved beside it first
    upstream dropped the file     -> removed only if the local copy equals the base

Before a file is installed it is checked: Python must compile, a .conf/.env must read as
plain KEY="value" lines. A merged shell file is refused, because checking it needs bash;
merge it by hand (a locally edited common.sh fails compliance A1 anyway). Any refusal
leaves the recorded commit where it was, so the next run still has the right base.

On the first successful sync the sync-common.sh files are retired: sync-common.sh,
common.sh.sha (read once, as the merge base) and common.sh.sync-report are removed.

Exit status: 0 ok (check: up to date), 1 stale, refused or aborted, 64 usage.
"""

from argparse import ArgumentParser
from hashlib import sha256 as hashlib_sha256
from json import dumps, loads
from logging import WARNING, basicConfig, getLogger
from re import Pattern, compile as re_compile
import sys
from tempfile import TemporaryDirectory
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Optional

import tuned_common_path  # noqa: F401  (puts python/ on sys.path)
from tuned_common.env_file import EnvFile
from tuned_common.git_repo import GitRepo

logger = getLogger(__name__)

SOURCE_DIR = Path(__file__).resolve().parent.parent
SOURCE_NAME = "zbrad/tuned-common"
DEFAULT_REF = "origin/main"
SHELL_SOURCE = "tuned-common.sh"
DATA_RE = re_compile(
    r"^(devices/[^/]+\.conf|toolkits/[^/]+\.env|constraints/[^/]+\.txt)$"
)
PY_RE = re_compile(r"^python/tuned_common/[^/]+\.py$")
SHA_RE = re_compile(r"^[0-9a-f]{40}$")
# Never vendored, so never pruned: backups this tool writes, and Python's caches.
SKIP_RE = re_compile(r"\.(local|upstream)-[0-9a-f]+$|\.pyc$")


class _Abort(Exception):
    """The run cannot go on; the record is written with what was done so far."""


@dataclass
class _Entry:
    """What one run did to one vendored file."""

    dest: str
    source: Optional[str]
    outcome: str
    sha256: Optional[str]
    note: str = ""


@dataclass
class _Unit:
    """A vendored directory: source paths matching <pattern>, minus <prefix>, under <dest>."""

    dest: Path
    prefix: str
    pattern: Pattern[str]
    always: bool = False

    def wanted(self) -> bool:
        """Whether to vendor this unit: always, or because the consumer created <dest>."""
        return self.always or self.dest.is_dir()


class _Layout:
    """Where the vendored files and the record live in one consumer repo."""

    def __init__(self, repo: Path) -> None:
        """Find the layout: tuned/ if the repo has one, else a root tuned-common.sh."""
        self.repo = repo
        if (repo / "tuned").is_dir():
            base = repo / "tuned"
            self.shell = base / "common.sh"
            self.record = base / "vendor.json"
            self.report = base / "vendor.md"
            legacy = ["sync-common.sh", "common.sh.sha", "common.sh.sync-report"]
        elif (repo / SHELL_SOURCE).is_file():
            base = repo
            self.shell = base / SHELL_SOURCE
            self.record = base / "tuned-common.vendor.json"
            self.report = base / "tuned-common.vendor.md"
            legacy = [
                "tuned-common-sync.sh",
                "tuned-common.sh.sha",
                "tuned-common.sh.sync-report",
            ]
        else:
            raise _Abort(f"{repo} has neither a tuned/ directory nor a {SHELL_SOURCE}")
        self.legacy = [base / name for name in legacy]
        self.legacy_sha = self.legacy[1]
        self.units = [
            _Unit(base / "common-data", "", DATA_RE),
            _Unit(base / "common-py", "python/", PY_RE, always=base != repo),
        ]

    def rel(self, path: Path) -> str:
        """<path> relative to the repo, with "/" separators."""
        return path.relative_to(self.repo).as_posix()


class _Source:
    """Reads tuned-common files at chosen commits, as bytes."""

    def __init__(self, repo: GitRepo) -> None:
        """Wrap the tuned-common checkout."""
        self.git = repo
        self._trees: dict[str, frozenset[str]] = {}

    def fetch(self) -> bool:
        """git fetch origin; False if it failed (offline, no remote)."""
        result = self.git.raw("fetch", "-q", "origin")
        if result.returncode != 0:
            logger.warning(
                "git fetch origin failed: %s", result.stderr.decode().strip()
            )
        return result.returncode == 0

    def resolve(self, ref: str) -> str:
        """The full sha of <ref>; aborts if it names no commit here."""
        result = self.git.raw("rev-parse", "-q", "--verify", f"{ref}^{{commit}}")
        sha = result.stdout.decode().strip()
        if result.returncode != 0 or not SHA_RE.match(sha):
            raise _Abort(f"'{ref}' is not a commit in {self.git.path} (fetch it?)")
        return sha

    def require_on_origin(self, sha: str) -> None:
        """Abort unless an origin branch contains <sha>: other nodes need the base too."""
        result = self.git.raw("branch", "-r", "--contains", sha)
        names = [n.strip() for n in result.stdout.decode().splitlines()]
        if result.returncode != 0 or not any(n.startswith("origin/") for n in names):
            raise _Abort(
                f"{sha[:9]} is on no origin branch; push it first, or a later sync on "
                "another node cannot find its merge base"
            )

    def paths(self, sha: str) -> frozenset[str]:
        """Every file path in commit <sha>."""
        if sha not in self._trees:
            result = self.git.raw("ls-tree", "-r", "--name-only", "-z", sha)
            if result.returncode != 0:
                raise _Abort(f"cannot list commit {sha[:9]}: {result.stderr.decode()}")
            names = result.stdout.decode().split("\0")
            self._trees[sha] = frozenset(n for n in names if n)
        return self._trees[sha]

    def blob(self, sha: str, path: str) -> Optional[bytes]:
        """<path>'s content at <sha>; None only when the commit does not have it."""
        if path not in self.paths(sha):
            return None
        result = self.git.raw("cat-file", "blob", f"{sha}:{path}")
        if result.returncode != 0:
            raise _Abort(f"cannot read {sha[:9]}:{path}: {result.stderr.decode()}")
        return result.stdout

    def merge(
        self, local: bytes, base: bytes, new: bytes, labels: list[str]
    ) -> Optional[bytes]:
        """git merge-file of the three; None if it conflicts."""
        with TemporaryDirectory() as tmp:
            files = []
            for name, data in (("local", local), ("base", base), ("new", new)):
                path = Path(tmp) / name
                path.write_bytes(data)
                files.append(str(path))
            args = ["merge-file", "-p", "-q"]
            for label in labels:
                args += ["-L", label]
            result = self.git.raw(*args, *files)
        if result.returncode == 0:
            return result.stdout
        if 0 < result.returncode < 128:
            return None
        raise _Abort(f"git merge-file failed: {result.stderr.decode()}")


class Vendor:
    """Checks or syncs one consumer's vendored copy of tuned-common."""

    def __init__(self, consumer: Path, source: Path = SOURCE_DIR) -> None:
        """Address the consumer repo and the tuned-common checkout to read from."""
        self.layout = _Layout(Path(consumer).resolve())
        self.source = _Source(GitRepo(source))
        self.entries: list[_Entry] = []
        self.refused = 0

    def recorded_commit(self) -> Optional[str]:
        """The commit last synced: vendor.json's, else a legacy common.sh.sha's."""
        if self.layout.record.is_file():
            commit = loads(self.layout.record.read_text(encoding="utf-8"))["commit"]
        elif self.layout.legacy_sha.is_file():
            commit = self.layout.legacy_sha.read_text(encoding="utf-8").strip()
        else:
            return None
        if commit is not None and not SHA_RE.match(commit):
            raise _Abort(f"recorded commit {commit!r} is not a full sha")
        return commit

    def check(self) -> int:
        """0 if the recorded commit is origin/main's and the report matches, else 1."""
        if not self.source.fetch():
            raise _Abort("git fetch origin failed, so origin/main is unknown")
        latest = self.source.resolve(DEFAULT_REF)
        have = self.recorded_commit()
        tool = Path(__file__).name
        if have != latest:
            print(f"STALE: {self.layout.repo} is at {have}, {DEFAULT_REF} is {latest}")
            print(f"       run: {tool} --repo {self.layout.repo} sync")
            return 1
        report = self.layout.report
        expected = self.render_report(self._read_record())
        if not report.is_file() or report.read_text(encoding="utf-8") != expected:
            state = "does not match" if report.is_file() else "is missing; it renders"
            print(
                f"STALE: {self.layout.rel(report)} {state} {self.layout.rel(self.layout.record)}"
            )
            print(f"       run: {tool} --repo {self.layout.repo} render")
            return 1
        print(f"OK: {self.layout.repo} is vendored at {latest}")
        return 0

    def render(self) -> int:
        """Rewrite the report from the record, without syncing; 0, or 1 if there is no record."""
        if not self.layout.record.is_file():
            print(f"ERROR: no {self.layout.rel(self.layout.record)}; run sync first")
            return 1
        self._write_report(self._read_record())
        print(f"report: {self.layout.rel(self.layout.report)}")
        return 0

    def _read_record(self) -> dict:
        """The record, as written by _write_record."""
        return loads(self.layout.record.read_text(encoding="utf-8"))

    def _write_report(self, record: dict) -> None:
        """Write the report for <record>, LF line endings."""
        self.layout.report.write_bytes(self.render_report(record).encode("utf-8"))

    @staticmethod
    def render_report(record: dict) -> str:
        """The Markdown report for <record>: a function of the record alone, no timestamp."""
        run = record["last_run"]
        changed = [f for f in run["files"] if f["outcome"] != "unchanged"]
        unchanged = len(run["files"]) - len(changed)

        def sha(value: Optional[str]) -> str:
            return f"`{value}`" if value else "none"

        def cell(value: str) -> str:
            return value.replace("|", "\\|")

        lines = [
            f"# Vendored {record['source']}",
            "",
            f"Generated by {record['tool']} (in {record['source']}) from vendor.json; "
            "do not edit.",
            "Rewrite it with `vendor.py --repo <repo> render`.",
            "",
            f"- Synced commit: {sha(record['commit'])}",
            f"- Last run: {run['result']}, base {sha(run['base'])}, "
            f"target {sha(run['target'])}",
        ]
        if run["message"]:
            lines.append(f"- Message: {run['message']}")
        lines += ["", "## Files the last run changed", ""]
        if changed:
            lines += ["| Outcome | File | Note |", "| --- | --- | --- |"]
            lines += [
                f"| {f['outcome']} | `{f['dest']}` | {cell(f['note'])} |"
                for f in changed
            ]
        else:
            lines.append("None.")
        lines += ["", f"{unchanged} file(s) unchanged.", ""]
        return "\n".join(lines)

    def sync(self, ref: str = DEFAULT_REF) -> int:
        """Bring every vendored file to <ref> by merging; 0 if all resolved, else 1."""
        self.source.fetch()
        base = self.recorded_commit()
        target: Optional[str] = None
        message = ""
        try:
            target = self.source.resolve(ref)
            self.source.require_on_origin(target)
            if base is not None:
                self.source.resolve(base)
            self._vendor_one(SHELL_SOURCE, self.layout.shell, target, base)
            for unit in self.layout.units:
                if unit.wanted():
                    self._sync_unit(unit, target, base)
        except _Abort as abort:
            message = str(abort)
        if message:
            result = "aborted"
        elif self.refused:
            result = "refused"
            message = (
                f"{self.refused} file(s) refused; the recorded commit is unchanged"
            )
        else:
            result = "ok"
            self._retire_legacy()
        self._write_record(
            target if result == "ok" else base, target, base, result, message
        )
        for entry in sorted(self.entries, key=lambda e: e.dest):
            note = f"  -- {entry.note}" if entry.note else ""
            print(f"{entry.outcome:<10} {entry.dest}{note}")
        print(f"{result}: {message or f'vendored at {target}'}")
        print(f"record: {self.layout.rel(self.layout.record)}")
        print(f"report: {self.layout.rel(self.layout.report)}")
        return 0 if result == "ok" else 1

    def _sync_unit(self, unit: _Unit, target: str, base: Optional[str]) -> None:
        """Vendor every source file of <unit>, then prune what upstream dropped."""
        listed = sorted(p for p in self.source.paths(target) if unit.pattern.match(p))
        if not listed:
            raise _Abort(
                f"no {unit.pattern.pattern} files at {target[:9]}; refusing to read that "
                "as 'upstream dropped them all'"
            )
        wanted = {unit.dest / p.removeprefix(unit.prefix) for p in listed}
        for path in listed:
            self._vendor_one(
                path, unit.dest / path.removeprefix(unit.prefix), target, base
            )
        for dest in sorted(unit.dest.rglob("*")):
            if (
                dest.is_file()
                and dest not in wanted
                and "__pycache__" not in dest.parts
                and not SKIP_RE.search(dest.name)
            ):
                source = unit.prefix + dest.relative_to(unit.dest).as_posix()
                self._prune_or_keep(source, dest, base)

    def _add(
        self, dest: Path, source: Optional[str], outcome: str, note: str = ""
    ) -> None:
        """Record what happened to <dest>, with its content hash afterwards."""
        digest = (
            hashlib_sha256(dest.read_bytes()).hexdigest() if dest.is_file() else None
        )
        self.entries.append(
            _Entry(self.layout.rel(dest), source, outcome, digest, note)
        )

    def _refuse(self, dest: Path, source: str, note: str) -> None:
        """Record a refusal; the file is left exactly as it was."""
        self.refused += 1
        self._add(dest, source, "REFUSED", note)

    @staticmethod
    def gate(path: str, content: bytes) -> Optional[str]:
        """Why <content> must not be installed as <path>, or None if it may."""
        if path.endswith(".py"):
            try:
                compile(content, path, "exec")
            except SyntaxError as error:
                return f"does not compile: {error}"
        elif path.endswith((".conf", ".env")):
            try:
                EnvFile.parse(content.decode("utf-8"), path)
            except (UnicodeDecodeError, ValueError) as error:
                return f"not a plain data file: {error}"
        return None

    def _install(self, dest: Path, source: str, content: bytes) -> bool:
        """Write <content> to <dest> if it passes the gate; False if refused."""
        reason = self.gate(source, content)
        if reason is not None:
            self._refuse(dest, source, f"{reason}; left exactly as it was")
            return False
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(content)
        return True

    def _vendor_one(
        self, source: str, dest: Path, target: str, base: Optional[str]
    ) -> None:
        """Bring <dest> to <source> at <target> by merging, never by overwriting."""
        new = self.source.blob(target, source)
        if new is None:
            raise _Abort(f"{source} is not in {target[:9]}")
        short = target[:7]
        if not dest.is_file():
            if self._install(dest, source, new):
                self._add(dest, source, "added")
            return
        local = dest.read_bytes()
        if local == new:
            self._add(dest, source, "unchanged")
            return
        old = self.source.blob(base, source) if base is not None else None
        if old is None:
            backup = dest.with_name(f"{dest.name}.local-{short}")
            if self.gate(source, new) is None:
                backup.write_bytes(local)
            if self._install(dest, source, new):
                self._add(
                    dest,
                    source,
                    "updated",
                    "no merge base, so local edits could not be told apart; "
                    f"previous content saved as {backup.name}",
                )
            return
        if local == old:
            if self._install(dest, source, new):
                self._add(dest, source, "updated")
            return
        if old == new:
            self._add(
                dest,
                source,
                "kept",
                f"local edits; upstream unchanged since {base[:7]}",
            )
            return
        labels = ["local", f"base {base[:7]}", f"upstream {short}"]
        merged = self.source.merge(local, old, new, labels)
        if merged is None:
            dest.with_name(f"{dest.name}.upstream-{short}").write_bytes(new)
            self._refuse(
                dest,
                source,
                f"CONFLICT; left as it was, upstream saved as {dest.name}.upstream-{short}",
            )
            return
        if source.endswith(".sh"):
            self._refuse(
                dest,
                source,
                "local edits merge cleanly, but a merged shell file cannot be checked "
                "without bash; merge it by hand or drop the local edits",
            )
            return
        if self.gate(source, merged) is None:
            dest.with_name(f"{dest.name}.local-{short}").write_bytes(local)
        if self._install(dest, source, merged):
            self._add(
                dest,
                source,
                "merged",
                f"local edits kept; saved as {dest.name}.local-{short}",
            )

    def _prune_or_keep(self, source: str, dest: Path, base: Optional[str]) -> None:
        """Upstream no longer ships <source>: remove <dest> only if it is unedited."""
        old = self.source.blob(base, source) if base is not None else None
        if base is None:
            self._add(
                dest, source, "kept", "not upstream; no merge base, so not removed"
            )
        elif old is None:
            self._add(
                dest, source, "kept", f"not upstream, nor at {base[:7]}: a local file"
            )
        elif dest.read_bytes() == old:
            dest.unlink()
            self._add(
                dest, source, "removed", "upstream dropped it; the copy was unedited"
            )
        else:
            self._add(
                dest, source, "kept", "upstream dropped it, but the copy was edited"
            )

    def _retire_legacy(self) -> None:
        """Remove the files sync-common.sh kept, now that vendor.json replaces them."""
        for path in self.layout.legacy:
            if path.is_file():
                path.unlink()
                self._add(path, None, "retired", "sync-common.sh file; see the record")

    def _write_record(
        self,
        commit: Optional[str],
        target: Optional[str],
        base: Optional[str],
        result: str,
        message: str,
    ) -> None:
        """Write the record: deterministic, so an idle sync leaves it byte-identical."""
        record = {
            "source": SOURCE_NAME,
            "tool": "tools/vendor.py",
            "commit": commit,
            "last_run": {
                "target": target,
                "base": base,
                "result": result,
                "message": message,
                "files": [
                    asdict(e) for e in sorted(self.entries, key=lambda e: e.dest)
                ],
            },
        }
        text = dumps(record, indent=2) + "\n"
        self.layout.record.write_bytes(text.encode("utf-8"))
        self._write_report(record)

    @staticmethod
    def main(argv: Optional[list[str]] = None) -> int:
        """The command line; returns the exit status."""
        parser = ArgumentParser(description=__doc__.split("\n\n")[0])
        parser.add_argument(
            "--repo", required=True, type=Path, help="the consumer repo"
        )
        sub = parser.add_subparsers(dest="command", required=True)
        sub.add_parser("check", help="exit 1 if the vendored copy is not origin/main")
        sync = sub.add_parser("sync", help="merge the vendored copy up to <ref>")
        sync.add_argument("ref", nargs="?", default=DEFAULT_REF)
        sub.add_parser("render", help="rewrite vendor.md from vendor.json, no sync")
        try:
            args = parser.parse_args(argv)
        except SystemExit as stop:
            return 0 if stop.code == 0 else 64
        basicConfig(level=WARNING, format="%(levelname)s: %(message)s")
        try:
            vendor = Vendor(args.repo)
            if args.command == "check":
                return vendor.check()
            if args.command == "render":
                return vendor.render()
            return vendor.sync(args.ref)
        except _Abort as abort:
            print(f"ERROR: {abort}", file=sys.stderr)
            return 64 if "neither a tuned/" in str(abort) else 1


if __name__ == "__main__":
    sys.exit(Vendor.main())
