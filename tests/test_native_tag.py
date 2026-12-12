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
        (
            "v1.0.1-dev.12431+20261116.0.gb10.cu134",
            "1.0.1 dev 12431 20261116 0 gb10 cu134",
        ),
        (
            "v1.0.0+20261116.2.rtx50-win.cu134",
            "1.0.0 release - 20261116 2 rtx50-win cu134",
        ),
        ("v1.0.0-20261115.1-gb10-cu134", "1.0.0 release - 20261115 1 gb10 cu134"),
        ("v0.20261011.0-gb10-cu134", "0 release - 20261011 0 gb10 cu134"),
        ("v1.2.3.4-20261115.1-gb10-cu134", "1.2.3.4 release - 20261115 1 gb10 cu134"),
    ],
)
def test_fields_reads_every_dated_form(tag: str, line: str) -> None:
    """The SemVer forms (both channels) and both older dated forms."""
    found = NativeTag.fields(tag)
    assert found is not None and found.line() == line


@mark.parametrize(
    "tag",
    [
        "v0.20261311.0-gb10-cu134",  # month 13
        "v1.0.0-20261115.01-gb10-cu134",  # zero-padded sequence
        "v01.0.0-20261115.1-gb10-cu134",
        "v1.2.3.4.5-20261115.1-gb10-cu134",  # five version parts
        "v1.0.0-20261115.1-GB10-cu134",
        "v3.1-gb10-cu134",  # pre-date form
        "v1.0.0-20261115.1-gb10-cu134\n",
    ],
)
def test_fields_refuses_anything_else(tag: str) -> None:
    """Impossible dates, non-canonical numbers and undated forms are no tag."""
    assert NativeTag.fields(tag) is None


def test_newest_ranks_by_semver_then_date_then_seq() -> None:
    """1.10 above 1.9, release above its dev builds, .10 above .2, not list order."""
    tags = [
        "v1.9.0+20270101.0.gb10.cu134",
        "v1.10.0-dev.5+20260101.0.gb10.cu134",
        "v1.10.0+20260101.2.gb10.cu134",
        "v1.10.0+20260101.10.gb10.cu134",
        "v2.0.0+20270101.0.gb10.cu135",
    ]
    assert NativeTag.newest(tags, "gb10", "cu134") == (
        "v1.10.0+20260101.10.gb10.cu134",
        None,
    )


def test_newest_dev_channel_counts_dev_builds() -> None:
    """With dev, a later dev build of the next version wins; release skips it."""
    tags = [
        "v1.0.0+20261116.0.gb10.cu134",
        "v1.0.1-dev.12431+20261116.0.gb10.cu134",
        "v1.0.1-dev.12500+20261110.0.gb10.cu134",
    ]
    assert NativeTag.newest(tags, "gb10", "cu134", "dev")[0] == (
        "v1.0.1-dev.12500+20261110.0.gb10.cu134"
    )
    assert NativeTag.newest(tags, "gb10", "cu134")[0] == "v1.0.0+20261116.0.gb10.cu134"


def test_newest_falls_back_to_pre_date_tag_with_note() -> None:
    """No dated tag for the pair: the first pre-date one, and a NOTE."""
    tag, note = NativeTag.newest(
        ["v3.1-gb10-cu134-gabc123", "v3.2-gb10-cu134"], "gb10", "cu134"
    )
    assert tag == "v3.1-gb10-cu134-gabc123"
    assert note is not None and note.startswith("NOTE: no date-label gb10-cu134")


def test_newest_dated_dev_only_blocks_pre_date_fallback() -> None:
    """A dated dev tag exists: release finds nothing, and no pre-date fallback."""
    tags = ["v1.0.1-dev.1+20261116.0.gb10.cu134", "v3.1-gb10-cu134"]
    assert NativeTag.newest(tags, "gb10", "cu134") == (None, None)


@mark.parametrize(
    "variant,cuda,channel",
    [("BAD", "cu134", "release"), ("gb10", "134", "release"), ("gb10", "cu1", "x")],
)
def test_newest_bad_arguments_are_refused(
    variant: str, cuda: str, channel: str
) -> None:
    """A bad variant, toolkit tag or channel is a ValueError naming all three."""
    with raises(ValueError, match="need <variant> <cuNNN> \\[release\\|dev\\]"):
        NativeTag.newest([], variant, cuda, channel)


def test_release_tag_problem_dated_and_counter_forms() -> None:
    """A dated tag passes; an undated one fails, or warns when allowed."""
    assert NativeTag.release_tag_problem("v1.0.0-20261115.1-gb10-cu134", False) == (
        True,
        "",
    )
    ok, message = NativeTag.release_tag_problem("v1.2-gb10-cu134", False)
    assert not ok and message.startswith("ERROR: gpu_tuned_check_release_tag: ")
    ok, message = NativeTag.release_tag_problem("v1.2-gb10-cu134", True)
    assert ok and message.startswith("WARNING: gpu_tuned_check_release_tag: ")


def _run(stdin: str, *argv: str) -> tuple[int, str, str]:
    """ShellCommands on in-memory streams: (rc, stdout, stderr)."""
    out, err = StringIO(), StringIO()
    rc = ShellCommands(StringIO(stdin), out, err).run(list(argv))
    return rc, out.getvalue(), err.getvalue()


def test_command_newest_ignores_unterminated_last_line() -> None:
    """As bash's `while read`: a last line without a newline is not read."""
    tags = "v3.1-gb10-cu134\nv1.0.0-20261115.1-gb10-cu134"
    rc, out, err = _run(tags, "newest-release-tag", "gb10", "cu134", "release")
    assert (rc, out) == (0, "v3.1-gb10-cu134\n")
    assert err.startswith("NOTE: ")


def test_command_newest_no_match_is_silent_rc_1() -> None:
    """Nothing for the pair: rc 1, nothing printed."""
    assert _run("", "newest-release-tag", "gb10", "cu134", "release") == (1, "", "")


def test_command_check_release_tag_reads_allow_flag() -> None:
    """The bash wrapper passes GPU_TUNED_ALLOW_COUNTER_LABEL as an argument."""
    assert _run("", "check-release-tag", "v1.2-gb10-cu134", "")[0] == 1
    assert _run("", "check-release-tag", "v1.2-gb10-cu134", "1")[0] == 0
