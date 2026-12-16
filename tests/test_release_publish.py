"""Tests for ReleasePublish, ReleaseRepo and WheelLabel: the publish path.

gh is never run: a GhCli subclass records the argv of each attached call instead. The
checkout has a local bare origin, so the pushed check fetches nothing from the network.
"""

from pathlib import Path
from subprocess import run as run_process

from pytest import MonkeyPatch, fixture, mark

from conftest import GitFixture
from tuned_common.gh_cli import GhCli
from tuned_common.release_gates import ReleaseGates
from tuned_common.release_publish import ReleasePublish
from tuned_common.release_repo import ReleaseRepo
from tuned_common.wheel_label import WheelLabel

TAG = "v1.0.0-20261115.1-gb10-cu134"


class _RecordingGh(GhCli):
    """Records attached calls and answers with <rc>; runs nothing."""

    def __init__(self, rc: int = 0) -> None:
        """No call yet."""
        self.calls: list[list[str]] = []
        self.rc = rc

    def _run_attached(self, argv: list[str]) -> int:
        """Record <argv>."""
        self.calls.append(argv)
        return self.rc


class _Checkout:
    """A committed checkout pushed to its bare origin, with one asset beside it."""

    def __init__(self, root: Path) -> None:
        """Build it under <root>."""
        self.repo = GitFixture.init(root / "repo")
        GitFixture.init(root / "origin.git", bare=True)
        self.git("remote", "add", "origin", str(root / "origin.git"))
        self.notes = self.repo / "notes.md"
        self.notes.write_text("Notes.\n")
        self.git("add", "-A")
        self.git("-c", "user.name=t", "-c", "user.email=t@e", "commit", "-qm", "r")
        self.git("push", "-q", "origin", "HEAD:refs/heads/main")
        self.head = self.git("rev-parse", "HEAD")
        self.asset = root / "x.tar.gz"
        self.asset.write_bytes(b"bytes")

    def git(self, *args: str) -> str:
        """git in the checkout; stripped stdout."""
        done = run_process(
            ["git", "-C", str(self.repo), *args],
            capture_output=True,
            text=True,
            check=True,
        )
        return done.stdout.strip()


@fixture
def checkout(tmp_path: Path, monkeypatch: MonkeyPatch) -> _Checkout:
    """A clean, pushed checkout as cwd."""
    made = _Checkout(tmp_path)
    monkeypatch.chdir(made.repo)
    return made


def _publisher(gh: GhCli) -> tuple[ReleasePublish, list[tuple[bool, str]]]:
    """A publisher whose lines are collected."""
    said: list[tuple[bool, str]] = []
    publisher = ReleasePublish(gh, lambda out, text: said.append((out, text)), ".")
    return publisher, said


def test_publish_release_builds_bashs_argv(checkout: _Checkout) -> None:
    """The gh argv bash built: --repo x, the HEAD target, notes from a file."""
    gh = _RecordingGh()
    publisher, said = _publisher(gh)
    release = ["zbrad/x", TAG, "X 1.0", f"@{checkout.notes}"]
    assert publisher.publish_release(release, [f"{checkout.asset}#x"], True, "")
    assert gh.calls == [
        [
            "release", "create", TAG, "--repo", "zbrad/x", "--title", "X 1.0",
            "--target", checkout.head, "--prerelease",
            "--notes-file", str(checkout.notes), f"{checkout.asset}#x",
        ]
    ]  # fmt: skip
    assert said[0][1].startswith("OK: clean tracked tree at ")
    assert said[1][1].startswith("OK: HEAD ")
    assert said[-1] == (
        True,
        f"OK: published pre-release zbrad/x@{TAG} -- "
        f"https://github.com/zbrad/x/releases/tag/{TAG}",
    )


def test_publish_release_refuses_before_gh(checkout: _Checkout) -> None:
    """A dirty tree, an undated tag, a bad wheel name, no assets: gh never runs."""
    gh = _RecordingGh()
    publisher, said = _publisher(gh)
    release = ["zbrad/x", TAG, "t", "notes"]
    assert not publisher.publish_release(release, [], False, "abc")
    assert said[-1][1].startswith("ERROR: gpu_tuned_publish_release: no assets")
    assert not publisher.publish_release(
        release, ["/d/x-1.0-py3-none-any.whl"], False, ""
    )
    assert "has no local version label" in said[-1][1]
    bad_tag = ["zbrad/x", "v1.0-gb10-cu134", "t", "notes"]
    assert not publisher.publish_release(bad_tag, [str(checkout.asset)], False, "")
    assert said[-1][1].startswith("ERROR: gpu_tuned_check_release_tag: ")
    checkout.notes.write_text("changed\n")
    assert not publisher.publish_release(release, [str(checkout.asset)], False, "")
    assert said[-1][1] == "  Commit or stash these, rebuild, then publish."
    assert gh.calls == []


def test_publish_release_gh_failure_is_reported(checkout: _Checkout) -> None:
    """gh's own rc fails the publish, and no OK line is printed."""
    gh = _RecordingGh(rc=1)
    publisher, said = _publisher(gh)
    release = ["zbrad/x", TAG, "t", "inline notes"]
    assert not publisher.publish_release(release, [str(checkout.asset)], False, "abc")
    assert gh.calls[0][-3:] == ["--notes", "inline notes", str(checkout.asset)]
    assert gh.calls[0][7:9] == ["--target", "abc"]
    assert not said[-1][1].startswith("OK: published")


def test_publish_ready_publishes_marker_then_retires_it(checkout: _Checkout) -> None:
    """A marker from ReleaseGates.ready publishes once; then it is .published."""
    marker = checkout.repo.parent / "READY"
    release = ["zbrad/x", TAG, "X 1.0", str(checkout.notes)]
    assert (
        ReleaseGates.ready(str(marker), release, [f"{checkout.asset}#x"], True) is None
    )
    gh = _RecordingGh()
    publisher, said = _publisher(gh)
    assert publisher.publish_ready(str(marker), "")
    assert said[0] == (
        True,
        f"Publishing zbrad/x@{TAG} (1 assets, HEAD {checkout.head[:9]})...",
    )
    assert "--prerelease" in gh.calls[0]
    assert not marker.exists() and Path(f"{marker}.published").exists()
    assert not publisher.publish_ready(str(marker), "")
    assert said[-1][1].startswith(f"ERROR: no ready-marker at {marker}")


@mark.parametrize("what", ["head", "notes", "asset"])
def test_publish_ready_refuses_what_changed(checkout: _Checkout, what: str) -> None:
    """HEAD, the notes or an asset changed since release.sh: nothing published."""
    marker = checkout.repo.parent / "READY"
    release = ["zbrad/x", TAG, "t", str(checkout.notes)]
    assert (
        ReleaseGates.ready(str(marker), release, [str(checkout.asset)], False) is None
    )
    if what == "head":
        checkout.git("-c", "user.name=t", "-c", "user.email=t@e", "commit",
                     "--allow-empty", "-qm", "later")  # fmt: skip
    elif what == "notes":
        checkout.notes.write_text("edited\n")
    else:
        checkout.asset.write_bytes(b"other")
    gh = _RecordingGh()
    publisher, said = _publisher(gh)
    assert not publisher.publish_ready(str(marker), "")
    assert said[-1][1].endswith("run tuned/release.sh again.")
    assert gh.calls == [] and marker.exists()


def test_publish_ready_incomplete_marker_is_refused(checkout: _Checkout) -> None:
    """A marker without its asset sha256 (or an unterminated last line) is refused."""
    marker = checkout.repo.parent / "READY"
    marker.write_text(f"repo=zbrad/x\ntag={TAG}\nhead={checkout.head}\nasset=/x")
    publisher, said = _publisher(_RecordingGh())
    assert not publisher.publish_ready(str(marker), "")
    assert said[-1][1] == f"ERROR: {marker} is incomplete; run tuned/release.sh again."


def test_pushed_unpushed_head_is_refused(checkout: _Checkout) -> None:
    """A commit not on any origin branch."""
    checkout.git("-c", "user.name=t", "-c", "user.email=t@e", "commit",
                 "--allow-empty", "-qm", "local")  # fmt: skip
    passed, lines = ReleaseRepo.pushed()
    assert not passed
    assert lines[0][1].endswith("is not on any origin branch; push it first (a "
                                "release tags the commit it names).")  # fmt: skip


def test_tag_free_new_tag_passes(checkout: _Checkout) -> None:
    """A tag origin does not have."""
    passed, lines = ReleaseRepo.tag_free(TAG)
    assert passed
    assert lines == [(True, f"OK: tag {TAG} is not on origin yet")]


def test_tag_free_tag_on_origin_is_refused(checkout: _Checkout) -> None:
    """The exact name already on origin: a same-minute build of one toolkit."""
    checkout.git("tag", TAG)
    checkout.git("push", "-q", "origin", TAG)
    passed, lines = ReleaseRepo.tag_free(TAG)
    assert not passed
    assert f"tag {TAG} is already on origin" in lines[0][1]


def test_tag_free_local_only_tag_passes(checkout: _Checkout) -> None:
    """Only origin's tags count: a local tag is what gh is about to push."""
    checkout.git("tag", TAG)
    assert ReleaseRepo.tag_free(TAG)[0]


def test_tag_free_unreadable_origin_fails_closed(checkout: _Checkout) -> None:
    """An origin that cannot be read never shows a tag free."""
    checkout.git("remote", "set-url", "origin", str(checkout.repo / "nowhere.git"))
    passed, lines = ReleaseRepo.tag_free(TAG)
    assert not passed
    assert "cannot read origin's tags" in lines[0][1]


def test_publish_release_tag_on_origin_never_reaches_gh(checkout: _Checkout) -> None:
    """publish_release stops at a taken tag, before gh runs."""
    checkout.git("tag", TAG)
    checkout.git("push", "-q", "origin", TAG)
    gh = _RecordingGh()
    publisher, said = _publisher(gh)
    release = ["zbrad/x", TAG, "X 1.0", "n"]
    assert not publisher.publish_release(release, [str(checkout.asset)], False, "")
    assert gh.calls == []
    assert "already on origin" in said[-1][1]


def test_clean_tree_outside_a_checkout_names_pwd(
    tmp_path: Path, monkeypatch: MonkeyPatch
) -> None:
    """Not a checkout: the message names the directory as the shell does."""
    monkeypatch.chdir(tmp_path)
    passed, lines = ReleaseRepo.clean_tree("/logical/path")
    assert not passed
    assert lines[0][1].startswith(
        "ERROR: gpu_tuned_require_clean_tree: /logical/path is"
    )


@mark.parametrize(
    "path,ok,start",
    [
        (
            "/d/torch-2.15.0+gb10.cu134.20261112.0-cp314-cp314-linux_aarch64.whl",
            True,
            "",
        ),
        ("/d/fa-2.8+gb10.cu134.20261131-py3-none-any.whl", False, "ERROR: "),
        ("/d/fa-2.8+cu134-py3-none-any.whl", False, "ERROR: "),
        ("/d/fa-2.8+gb10.cu134.tuning.3-py3-none-any.whl", False, "ERROR: "),
        ("/d/not-a-wheel.tar.gz", False, "ERROR: "),
    ],
)
def test_wheel_label_problem(path: str, ok: bool, start: str) -> None:
    """Dated labels pass; a bad date, no variant, a counter and a non-wheel fail."""
    passed, message = WheelLabel.problem(path)
    assert passed == ok and message.startswith(start)


def test_wheel_label_counter_is_refused() -> None:
    """The retired tuning.N counter is refused; there is no allow flag (2026-12-12)."""
    passed, message = WheelLabel.problem("/d/fa-2.8+gb10.cu134.tuning.3-x-y.whl")
    assert not passed
    assert message.startswith("ERROR: gpu_tuned_check_wheel_label: ")
    assert "tuning.3" in message
