"""Tests for tuned_common.checkout_provenance.CheckoutProvenance.

tests/test_common.sh runs the same cases through the bash functions (slice 8 checks,
recorded against the bash bodies before the port); these cover the class directly.
"""

from pathlib import Path
from subprocess import run

from conftest import GitFixture

from tuned_common.checkout_provenance import CheckoutProvenance


def _git(path: Path, *args: str) -> str:
    """git -C <path> <args>, its stripped stdout."""
    done = run(
        ["git", "-C", str(path), *args], capture_output=True, text=True, check=True
    )
    return done.stdout.strip()


def _fork(tmp_path: Path) -> tuple[Path, str, str]:
    """A fork two commits past an upstream tagged v1.0 (and tuning-9 at its tip)."""
    up = GitFixture.init(tmp_path / "up")
    GitFixture.commit(up, "2026-10-01T00:00:00+00:00")
    _git(up, "tag", "v1.0")
    GitFixture.commit(up, "2026-10-02T00:00:00+00:00")
    _git(up, "tag", "tuning-9")
    fork = GitFixture.init(tmp_path / "fork")
    _git(fork, "remote", "add", "origin", "git@github.com:zbrad/thing.git")
    _git(fork, "remote", "add", "upstream", str(up))
    _git(fork, "fetch", "-q", "upstream", "--tags")
    base = _git(fork, "rev-parse", "FETCH_HEAD")
    _git(fork, "reset", "-q", "--hard", base)
    GitFixture.commit(fork, "2026-10-03T00:00:00+00:00")
    GitFixture.commit(fork, "2026-10-04T00:00:00+00:00")
    branch = _git(up, "symbolic-ref", "--short", "HEAD")
    _git(
        fork,
        "update-ref",
        "refs/remotes/upstream/main",
        f"refs/remotes/upstream/{branch}",
    )
    return fork, _git(fork, "rev-parse", "HEAD"), base


def test_line_names_fork_upstream_base_and_nearest(tmp_path: Path) -> None:
    """The full line, the tuning tag on the base excluded from nearest."""
    fork, sha, base = _fork(tmp_path)
    line = CheckoutProvenance(fork).line("", "", "upstream/main")
    assert line == (
        f"fork https://github.com/zbrad/thing sha {sha}, upstream {tmp_path}/up "
        f"ref upstream/main base {base} nearest v1.0+1"
    )


def test_line_markers_for_undeclared_and_unknown(tmp_path: Path) -> None:
    """No ref is "ref undeclared"; a bad one "base unknown"; a build tag is named."""
    fork, sha, _ = _fork(tmp_path)
    provenance = CheckoutProvenance(fork)
    assert provenance.line("", "", "").endswith(" ref undeclared")
    assert provenance.line("", "", "upstream/nope").endswith(
        " ref upstream/nope base unknown"
    )
    assert f"sha {sha} tag tuning-x," in provenance.line(
        "", "tuning-x", "upstream/main"
    )


def test_line_outside_git_is_unknown(tmp_path: Path) -> None:
    """Not a checkout: the explicit marker, no exception."""
    assert CheckoutProvenance(tmp_path).line("", "", "") == (
        "fork sha unknown, upstream unknown"
    )


def test_fields_in_bash_order(tmp_path: Path) -> None:
    """fork.* then upstream.*, typed as the JSON stamp wants them."""
    fork, sha, base = _fork(tmp_path)
    assert CheckoutProvenance(fork).fields("", "upstream/main") == [
        "fork.url=https://github.com/zbrad/thing",
        f"fork.commit={sha}",
        "fork.dirty:bool=false",
        "fork.commit_count:int=4",
        f"upstream.url={tmp_path}/up",
        "upstream.ref=upstream/main",
        f"upstream.base={base}",
        "upstream.nearest_tag=v1.0+1",
    ]


def test_fields_stop_where_bash_did(tmp_path: Path) -> None:
    """An undeclared ref is null; an unresolvable one has no base; no git, nothing."""
    fork, _, _ = _fork(tmp_path)
    provenance = CheckoutProvenance(fork)
    assert provenance.fields("", "")[-1] == "upstream.ref:null="
    assert provenance.fields("", "upstream/nope")[-1] == "upstream.ref=upstream/nope"
    assert CheckoutProvenance(tmp_path).fields("", "") == []
