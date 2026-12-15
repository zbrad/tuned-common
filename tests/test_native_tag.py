"""Tests for tuned_common.native_tag.NativeTag and its shell commands.

tests/test_common.sh holds the bash specification. On 2026-12-12 the old bash functions
and this module were compared on the zbrad repos' git tags and GitHub release tags.
"""

from io import StringIO

from pytest import mark, raises

from tuned_common.native_tag import NativeTag
from tuned_common.shell_commands import ShellCommands


@mark.parametrize(
    "tag,line",
    [
        ("v1.0.0-20261115.1-gb10-cu134", "1.0.0 20261115 1 gb10 cu134"),
        ("v0.20261011.0-gb10-cu134", "0 20261011 0 gb10 cu134"),
        ("v1.2.3.4-20261115.1-gb10-cu134", "1.2.3.4 20261115 1 gb10 cu134"),
        ("v1.0.0-20261114.0-rtx50-win-cu134", "1.0.0 20261114 0 rtx50-win cu134"),
        ("v26.12.0-202612152147-gb10-cu134", "26.12.0 202612152147 0 gb10 cu134"),
        ("v1.1.1-202612150530-rtx50-win-cu134", "1.1.1 202612150530 0 rtx50-win cu134"),
    ],
)
def test_fields_reads_every_dated_form(tag: str, line: str) -> None:
    """Both dated forms: the upstream-version one and the older v0. one."""
    found = NativeTag.fields(tag)
    assert found is not None and found.line() == line


@mark.parametrize(
    "tag",
    [
        "v0.20261311.0-gb10-cu134",  # month 13
        "v1.0.0-20261115.01-gb10-cu134",  # zero-padded sequence
        "v26.12.0-202612152400-gb10-cu134",  # stamp with hour 24
        "v26.12.0-202612152160-gb10-cu134",  # stamp with minute 60
        "v26.12.0-202602301200-gb10-cu134",  # stamp on 30 February
        "v26.12.0-2026121521470-gb10-cu134",  # 13 digits
        "v01.0.0-20261115.1-gb10-cu134",
        "v1.2.3.4.5-20261115.1-gb10-cu134",  # five version parts
        "v1.0.0-20261115.1-GB10-cu134",
        "v3.1-gb10-cu134",  # pre-date form
        "v1.0.0-20261115.1-gb10-cu134\n",
        "v1.0.1-dev.12431+20261116.0.gb10.cu134",  # SemVer, dropped 2026-12-12
        "v1.0.0+20261116.2.rtx50-win.cu134",
    ],
)
def test_fields_refuses_anything_else(tag: str) -> None:
    """Impossible dates, non-canonical numbers and undated forms are no tag."""
    assert NativeTag.fields(tag) is None


def test_newest_ranks_by_version_then_date_then_seq() -> None:
    """1.10 above 1.9, any version above v0., .10 above .2, not list order."""
    tags = [
        "v1.9.0-20270101.0-gb10-cu134",
        "v0.20280101.0-gb10-cu134",
        "v1.10.0-20260101.2-gb10-cu134",
        "v1.10.0-20260101.10-gb10-cu134",
        "v2.0.0-20270101.0-gb10-cu135",
    ]
    assert NativeTag.newest(tags, "gb10", "cu134") == (
        "v1.10.0-20260101.10-gb10-cu134",
        None,
    )


def test_newest_v0_only_ranks_by_date_then_seq() -> None:
    """The older form alone (cuvs, faiss, raft today): newest date, then sequence."""
    tags = [
        "v0.20261019.0-gb10-cu134",
        "v0.20261028.0-gb10-cu134",
        "v0.20261015.0-gb10-cu133",
    ]
    assert NativeTag.newest(tags, "gb10", "cu134") == (
        "v0.20261028.0-gb10-cu134",
        None,
    )


def test_newest_falls_back_to_pre_date_tag_with_note() -> None:
    """No dated tag for the pair: the first pre-date one, and a NOTE."""
    tag, note = NativeTag.newest(
        ["v3.1-gb10-cu134-gabc123", "v3.2-gb10-cu134"], "gb10", "cu134"
    )
    assert tag == "v3.1-gb10-cu134-gabc123"
    assert note is not None and note.startswith("NOTE: no date-label gb10-cu134")


def test_newest_semver_tag_is_not_a_dated_tag() -> None:
    """A SemVer tag (dropped 2026-12-12) is ignored: the pre-date fallback is used."""
    tags = ["v1.0.1-dev.1+20261116.0.gb10.cu134", "v3.1-gb10-cu134"]
    tag, note = NativeTag.newest(tags, "gb10", "cu134")
    assert tag == "v3.1-gb10-cu134" and note is not None


@mark.parametrize("variant,cuda", [("BAD", "cu134"), ("gb10", "134"), ("gb10", "cu")])
def test_newest_bad_arguments_are_refused(variant: str, cuda: str) -> None:
    """A bad variant or toolkit tag is a ValueError naming both."""
    with raises(ValueError, match="need <variant> <cuNNN>, got"):
        NativeTag.newest([], variant, cuda)


def test_release_tag_problem_dated_passes_undated_fails() -> None:
    """A dated tag passes; an undated one fails (no allow flag since 2026-12-12)."""
    assert NativeTag.release_tag_problem("v1.0.0-20261115.1-gb10-cu134") == (True, "")
    ok, message = NativeTag.release_tag_problem("v1.2-gb10-cu134")
    assert not ok and message.startswith("ERROR: gpu_tuned_check_release_tag: ")


def _run(stdin: str, *argv: str) -> tuple[int, str, str]:
    """ShellCommands on in-memory streams: (rc, stdout, stderr)."""
    out, err = StringIO(), StringIO()
    rc = ShellCommands(StringIO(stdin), out, err).run(list(argv))
    return rc, out.getvalue(), err.getvalue()


def test_command_newest_ignores_unterminated_last_line() -> None:
    """As bash's `while read`: a last line without a newline is not read."""
    tags = "v3.1-gb10-cu134\nv1.0.0-20261115.1-gb10-cu134"
    rc, out, err = _run(tags, "newest-release-tag", "gb10", "cu134")
    assert (rc, out) == (0, "v3.1-gb10-cu134\n")
    assert err.startswith("NOTE: ")


def test_command_newest_no_match_is_silent_rc_1() -> None:
    """Nothing for the pair: rc 1, nothing printed."""
    assert _run("", "newest-release-tag", "gb10", "cu134") == (1, "", "")


def test_command_newest_channel_argument_is_a_usage_error() -> None:
    """The release|dev argument went with the SemVer form (2026-12-12)."""
    assert _run("", "newest-release-tag", "gb10", "cu134", "release")[0] == 64


def test_command_check_release_tag_refuses_undated_tag() -> None:
    """An undated tag is refused, and a second argument is a usage error."""
    assert _run("", "check-release-tag", "v1.2-gb10-cu134")[0] == 1
    assert _run("", "check-release-tag", "v1.0.0-20261115.1-gb10-cu134")[0] == 0
    assert _run("", "check-release-tag", "v1.2-gb10-cu134", "1")[0] == 64


def test_newest_stamp_outranks_same_day_sequence() -> None:
    tags = [
        "v26.12.0-20261215.1-gb10-cu134",
        "v26.12.0-202612150004-gb10-cu134",
        "v26.12.0-20261215.0-gb10-cu134",
    ]
    assert NativeTag.newest(tags, "gb10", "cu134") == (
        "v26.12.0-202612150004-gb10-cu134",
        None,
    )


def test_newest_stamp_outranks_later_day_sequence() -> None:
    """Every stamp ranks above every older label, as PEP 440 orders the wheels."""
    tags = ["v26.12.0-20261216.3-gb10-cu134", "v26.12.0-202612142359-gb10-cu134"]
    assert NativeTag.newest(tags, "gb10", "cu134")[0] == (
        "v26.12.0-202612142359-gb10-cu134"
    )


def test_newest_later_stamp_wins_and_version_comes_first() -> None:
    tags = [
        "v26.12.0-202612160001-gb10-cu134",
        "v26.12.0-202612152359-gb10-cu134",
        "v26.10.0-202612170000-gb10-cu134",
        "v26.12.0-202612170000-gb10-cu133",
    ]
    assert NativeTag.newest(tags, "gb10", "cu134")[0] == (
        "v26.12.0-202612160001-gb10-cu134"
    )


def test_release_tag_problem_stamp_passes() -> None:
    assert NativeTag.release_tag_problem("v26.12.0-202612152147-gb10-cu134") == (
        True,
        "",
    )
