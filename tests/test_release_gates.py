"""Tests for tuned_common.release_gates.ReleaseGates.

A release is built in a throwaway checkout with a local bare origin: committed notes, a
package-info.txt, a tarball with its sidecar, and test and smoke logs whose mtimes are
set in the order the scripts make them. tests/test_common.sh holds the bash
specification of the same gates.
"""

from hashlib import sha256
from os import utime
from pathlib import Path
from subprocess import run as run_process

from pytest import MonkeyPatch, fixture, mark, raises

from conftest import GitFixture
from tuned_common.release_gates import ReleaseGates

TAG = "v1.0.0-20261115.1-gb10-cu134"


class _Release:
    """A checkout holding everything one release's gates look at."""

    def __init__(self, root: Path) -> None:
        """Build it under <root> and push HEAD to its bare origin."""
        self.repo = GitFixture.init(root / "repo")
        GitFixture.init(root / "origin.git", bare=True)
        self._git("remote", "add", "origin", str(root / "origin.git"))
        self.notes = self.repo / "tuned/releases/notes.md"
        self.notes.parent.mkdir(parents=True)
        self.notes.write_text("Release notes.\n")
        self._git("add", "-A")
        self._git("-c", "user.name=t", "-c", "user.email=t@e", "commit", "-qm", "r")
        self._git("push", "-q", "origin", "HEAD:refs/heads/main")
        self.packaged = self._git("rev-parse", "HEAD")
        out = root / "out"
        out.mkdir()
        self.built = out / "libx.so"
        self.test_log = out / "test.log"
        self.tarball = out / "x.tar.gz"
        self.smoke_log = out / "smoke.log"
        self.info = out / "package-info.txt"
        self.built.write_bytes(b"\x7fELF")
        self.test_log.write_text("noise\n=== Full test suite summary: passed ===\n")
        self.tarball.write_bytes(b"tarball bytes")
        digest = sha256(b"tarball bytes").hexdigest()
        (out / "x.tar.gz.sha256").write_text(f"{digest}  x.tar.gz\n")
        self.info.write_text(f"variant=gb10\ncuda_tag=cu134\nsha256={digest}\n")
        self.smoke_log.write_text("Smoke test summary: passed\n")
        for when, path in enumerate(
            [self.built, self.test_log, self.tarball, self.smoke_log], start=1
        ):
            utime(path, ns=(when * 10**9, when * 10**9))

    def values(self, **changes: str) -> dict[str, str]:
        """The gate inputs for this release, with <changes> applied."""
        values = {
            "tag": TAG,
            "variant": "gb10",
            "cuda": "cu134",
            "info": str(self.info),
            "built": str(self.built),
            "test_log": str(self.test_log),
            "test_pass": "^=== Full test suite summary: passed ===$",
            "tarball": str(self.tarball),
            "smoke_log": str(self.smoke_log),
            "notes": str(self.notes),
            "packaged": self.packaged,
        }
        values.update(changes)
        return values

    def _git(self, *args: str) -> str:
        """git in the checkout; stripped stdout."""
        done = run_process(
            ["git", "-C", str(self.repo), *args],
            capture_output=True,
            text=True,
            check=True,
        )
        return done.stdout.strip()


@fixture
def release(tmp_path: Path, monkeypatch: MonkeyPatch) -> _Release:
    """A release whose every gate passes, with the checkout as cwd."""
    made = _Release(tmp_path)
    monkeypatch.chdir(made.repo)
    return made


def _failures(release: _Release, **changes: str) -> list[str]:
    """The FAIL lines of the gates for <release> with <changes>."""
    lines = ReleaseGates.run(release.values(**changes))
    return [text for passed, text in lines if not passed]


def test_gates_all_pass_for_a_good_release(release: _Release) -> None:
    """Every gate's ok line, in bash's order."""
    lines = ReleaseGates.run(release.values())
    assert all(passed for passed, _ in lines)
    assert [text for _, text in lines] == [
        "  ok:   tag carries a date label",
        "  ok:   tag is not on origin yet",
        "  ok:   clean tracked tree",
        "  ok:   HEAD is on origin",
        "  ok:   full test suite passed, log newer than the build",
        "  ok:   tarball sha256 matches package-info.txt",
        "  ok:   sha256 sidecar matches the tarball",
        "  ok:   tarball was made after the tests",
        "  ok:   smoke test of this tarball passed",
        "  ok:   package-info.txt is for gb10 cu134",
        f"  ok:   only release notes changed since the packaged commit "
        f"{release.packaged}",
        "  ok:   release notes notes.md committed",
    ]


def test_gates_undated_tag_fails(release: _Release) -> None:
    """A tag without the date label."""
    assert _failures(release, tag="v1.0-gb10-cu134") == [
        "  FAIL: tag v1.0-gb10-cu134 carries no date label"
    ]


def test_gates_tag_already_on_origin_fails(release: _Release) -> None:
    """The exact tag on origin: two packagings in one minute of one toolkit."""
    release._git("tag", TAG)
    release._git("push", "-q", "origin", TAG)
    assert _failures(release) == [
        f"  FAIL: tag {TAG} is already on origin, or origin cannot be read"
    ]


def test_gates_build_newer_than_test_log_fails(release: _Release) -> None:
    """Results that predate the build; one nanosecond is enough."""
    utime(release.built, ns=(2 * 10**9 + 1, 2 * 10**9 + 1))
    expected = "the test results predate the build; re-run tuned/full_test.sh"
    assert _failures(release)[0].endswith(expected)


def test_gates_test_log_without_pass_line_fails(release: _Release) -> None:
    """The pass pattern is matched per line, anchored as grep -E anchors it."""
    release.test_log.write_text("x === Full test suite summary: passed ===\n")
    utime(release.test_log, ns=(2 * 10**9, 2 * 10**9))
    assert "does not show a clean pass" in _failures(release)[0]


def test_gates_tarball_problems_fail(release: _Release) -> None:
    """A changed tarball fails both checksums; then it is also newer than smoke."""
    release.tarball.write_bytes(b"other bytes")
    utime(release.tarball, ns=(3 * 10**9, 3 * 10**9))
    assert _failures(release) == [
        "  FAIL: tarball sha256 does not match package-info.txt",
        "  FAIL: sha256 sidecar missing or not matching the tarball",
    ]
    utime(release.tarball, ns=(5 * 10**9, 5 * 10**9))
    assert _failures(release)[-1] == (
        "  FAIL: the tarball is newer than the smoke log; re-run tuned/smoke_test.sh"
    )


def test_gates_info_for_another_toolkit_fails(release: _Release) -> None:
    """package-info.txt lines must equal the variant and toolkit exactly."""
    assert _failures(release, cuda="cu135") == [
        "  FAIL: package-info.txt is for another toolkit or variant"
    ]


def test_gates_dirty_tree_and_changes_since_packaged_fail(release: _Release) -> None:
    """A tracked change outside tuned/releases/ fails both git gates."""
    (release.repo / "src.c").write_text("int x;\n")
    run_process(["git", "-C", str(release.repo), "add", "src.c"], check=True)
    failures = _failures(release, packaged="HEAD~0")
    assert failures == ["  FAIL: tracked files differ from HEAD (commit or stash)"]
    failures = _failures(release, packaged="no-such-commit")
    assert failures[-1] == (
        "  FAIL: files other than tuned/releases/ changed since the packaged commit "
        "no-such-commit: ? "
    )


def test_gates_draft_or_uncommitted_notes_fail(release: _Release) -> None:
    """The DRAFT banner, then a notes file git does not track."""
    release.notes.write_text("DRAFT — not yet published\n")
    assert _failures(release)[-1].endswith("is still a draft (DRAFT banner present)")
    other = release.repo / "tuned/releases/other.md"
    other.write_text("x\n")
    assert _failures(release, notes=str(other))[-1] == (
        f"  FAIL: {other} is not committed"
    )


def test_gates_missing_inputs_say_unset(release: _Release) -> None:
    """Unset log paths are named <unset>, with the script to run."""
    failures = _failures(release, test_log="", smoke_log="")
    assert failures[0] == (
        "  FAIL: test log not found: <unset> -- run tuned/full_test.sh"
    )
    assert failures[-1] == (
        "  FAIL: smoke log not found: <unset> -- run tuned/smoke_test.sh"
    )


def test_gates_name_the_stage_scripts_a_repo_passes(release: _Release) -> None:
    """A renamed repo passes its script names and its post-package pass phrase."""
    stage = {
        "test_script": "pre_package_test.sh",
        "smoke_script": "post_package_test.sh",
    }
    failures = _failures(release, test_log="", smoke_log="", **stage)
    assert failures[0].endswith("-- run tuned/pre_package_test.sh")
    assert failures[-1].endswith("-- run tuned/post_package_test.sh")
    phrase = "=== Post-package test summary: passed ==="
    assert _failures(release, smoke_pass=phrase)[-1].endswith("does not show a pass")


def test_parse_unknown_key_is_refused() -> None:
    """An unknown key is a KeyError (rc 2 in bash); a bare word is its own key."""
    assert ReleaseGates.parse(["tag=v1", "notes=a=b"])["notes"] == "a=b"
    with raises(KeyError):
        ReleaseGates.parse(["colour=blue"])


@mark.parametrize("prerelease", [False, True])
def test_ready_writes_marker_as_bash_did(release: _Release, prerelease: bool) -> None:
    """The same lines in the same order, asset labels kept, paths made absolute."""
    marker = release.repo / "tuned/build/READY"
    problem = ReleaseGates.ready(
        str(marker),
        ["zbrad/x", TAG, "X 1.0", str(release.notes)],
        [f"{release.tarball}#x.tar.gz", str(release.test_log)],
        prerelease,
    )
    assert problem is None
    lines = marker.read_text().split("\n")
    assert lines[:4] == [
        "repo=zbrad/x",
        f"tag={TAG}",
        "title=X 1.0",
        f"head={release.packaged}",
    ]
    assert lines[4] == f"notes={release.notes}"
    assert (lines[6] == "prerelease=1") == prerelease
    assets = [line for line in lines if line.startswith("asset=")]
    assert assets == [f"asset={release.tarball}#x.tar.gz", f"asset={release.test_log}"]
    assert lines[-1] == ""


def test_ready_missing_asset_leaves_no_marker(release: _Release) -> None:
    """An asset that is not a file: the error, and no marker or temporary file."""
    marker = release.repo / "READY"
    problem = ReleaseGates.ready(
        str(marker), ["zbrad/x", TAG, "t", str(release.notes)], ["/no/such#x"], False
    )
    assert problem == "asset /no/such not found."
    assert list(release.repo.glob("READY*")) == []
