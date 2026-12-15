"""Tests for wheel_version_audit.WheelVersionAudit."""

from pathlib import Path

import pytest
from packaging.version import Version
from wheel_version_audit import (
    COUNTER,
    DATED,
    LEGACY_V,
    NO_LOCAL,
    OTHER,
    PLATFORM_ONLY,
    PRE_MARKER,
    WheelVersionAudit,
)

TAIL = "-py3-none-any.whl"


def _audit(*rows: tuple[str, str, str]) -> WheelVersionAudit:
    """Build an audit from (tag, published, filename) rows in one repo."""
    records = [WheelVersionAudit.parse_wheel("o/r", t, d, f) for t, d, f in rows]
    return WheelVersionAudit([r for r in records if r is not None])


@pytest.mark.parametrize(
    ("local", "expected"),
    [
        ("gb10.cu134.20261010", DATED),
        ("gb10.cu134.20261010.1", DATED),
        ("gb10.cu134.202612150530", DATED),
        ("g44a0a3c96.rtx50.win.cu134.202612152147", DATED),
        ("gb10.cu134.202612152400", PRE_MARKER),  # hour 24: not a stamp, refused
        ("g44a0a3c96.gb10.cu134.20261010", DATED),
        ("gb10.cu134.20261010.0", DATED),
        # A hyphenated variant (rtx50-win) is spelled with a dot in a local label:
        # PEP 440 would make that substitution itself. docs/VERSIONING.md.
        ("rtx50.win.cu134.20261105.0", DATED),
        ("n1x.win.cu134.20261105", DATED),
        ("gb10.cu134.20261010.01", PRE_MARKER),
        ("gb10.cu134.20260230", PRE_MARKER),
        ("gb10.cu134.02061010", PRE_MARKER),
        ("gb10.cu134.tuning.149", COUNTER),
        ("g44a0a3c96.gb10.cu134.tuning.539", COUNTER),
        ("gb10.cu134.tuning.0", COUNTER),
        ("gb10.cu134.tuning.v149", LEGACY_V),
        ("g44a0a3c96.gb10.cu134.tuning.v539", LEGACY_V),
        ("gb10.cu133", PRE_MARKER),
        ("git283e075.gb10.cu133", PRE_MARKER),
        # Every shipped variant (devices/*.conf) is recognised, not a fixed list.
        ("n1x.win.cu134", PRE_MARKER),
        ("rtx40.win.cu134.20261310", PRE_MARKER),
        ("rtx40win.cu134", OTHER),
        ("cu133", PLATFORM_ONLY),
        ("", NO_LOCAL),
        ("vendor.build7", OTHER),
    ],
)
def test_classify_known_schemes(local: str, expected: str) -> None:
    assert WheelVersionAudit.classify(local) == expected


def test_classify_zero_padded_counter_is_not_counter_class() -> None:
    assert WheelVersionAudit.classify("gb10.cu134.tuning.007") != COUNTER


def test_parse_wheel_returns_none_for_non_wheel_name() -> None:
    assert WheelVersionAudit.parse_wheel("o/r", "v1", "", "not-a-wheel.txt") is None


def test_wheel_findings_flags_unnormalized_filename_version() -> None:
    audit = _audit(("v1", "", "pkg-1.0+GB10" + TAIL))
    findings = WheelVersionAudit.wheel_findings(audit.records[0])
    assert any("not the normalized form" in f for f in findings)


def test_wheel_findings_flags_dashed_tag_against_dotted_wheel() -> None:
    audit = _audit(
        ("v1.0+gb10.cu134.tuning-v3", "", "pkg-1.0+gb10.cu134.tuning.v3" + TAIL)
    )
    findings = WheelVersionAudit.wheel_findings(audit.records[0])
    assert any("disagrees with wheel version" in f for f in findings)


def test_wheel_findings_clean_when_tag_matches_wheel() -> None:
    audit = _audit(
        ("v1.0+gb10.cu134.tuning.3", "", "pkg-1.0+gb10.cu134.tuning.3" + TAIL)
    )
    assert WheelVersionAudit.wheel_findings(audit.records[0]) == []


def test_ordering_findings_reports_newer_release_with_lower_version() -> None:
    audit = _audit(
        ("v8", "2026-08-07T00:00:00Z", "pkg-8.4.dev7+gb10" + TAIL),
        ("v0", "2026-09-18T00:00:00Z", "pkg-0.29.1rc1+gb10" + TAIL),
    )
    assert len(audit.ordering_findings()) == 1


def test_ordering_findings_accepts_legacy_to_numeric_counter_upgrade() -> None:
    audit = _audit(
        ("a", "2026-09-01T00:00:00Z", "pkg-1.0+gb10.cu134.tuning.v539" + TAIL),
        ("b", "2026-09-20T00:00:00Z", "pkg-1.0+gb10.cu134.tuning.540" + TAIL),
    )
    assert audit.ordering_findings() == []


def test_duplicate_findings_reports_same_wheel_in_two_releases() -> None:
    audit = _audit(
        ("v1", "2026-07-06T00:00:00Z", "pkg-1.0+gb10" + TAIL),
        ("v2", "2026-08-07T00:00:00Z", "pkg-1.0+gb10" + TAIL),
    )
    assert len(audit.duplicate_findings()) == 1


def test_tsv_round_trip_preserves_records(tmp_path: Path) -> None:
    audit = _audit(("v1", "2026-09-18T00:00:00Z", "pkg-1.0+gb10.cu134.tuning.3" + TAIL))
    path = tmp_path / "wheels.tsv"
    path.write_text(audit.to_tsv())
    loaded = WheelVersionAudit.from_tsv(path)
    assert [r.filename for r in loaded.records] == [r.filename for r in audit.records]


def test_main_files_mode_fails_for_legacy_v_wheel(tmp_path: Path) -> None:
    wheel = tmp_path / ("pkg-1.0+gb10.cu134.tuning.v3" + TAIL)
    wheel.write_text("")
    assert WheelVersionAudit.main(["--files", str(wheel)]) == 1


def test_main_files_mode_fails_for_counter_wheel(tmp_path: Path) -> None:
    """The retired tuning.N counter no longer passes the gate (2026-12-12)."""
    wheel = tmp_path / ("pkg-1.0+gb10.cu134.tuning.3" + TAIL)
    wheel.write_text("")
    assert WheelVersionAudit.main(["--files", str(wheel)]) == 1


def test_main_files_mode_passes_for_dated_wheel(tmp_path: Path) -> None:
    wheel = tmp_path / ("pkg-1.0+gb10.cu134.20261010" + TAIL)
    wheel.write_text("")
    assert WheelVersionAudit.main(["--files", str(wheel)]) == 0


@pytest.mark.parametrize(
    "label", ["gb10.cu134.20261010", "gb10.cu134.20261010.1", "gb10.cu134.20261010.12"]
)
def test_dated_label_is_already_in_normalized_form(label: str) -> None:
    """A wheel filename carries the normalized version, so the label must be it."""
    version = f"0.7.0+{label}"
    assert str(Version(version)) == version


def test_dated_labels_sort_above_every_older_scheme_and_in_build_order() -> None:
    """The date form must outrank the counter forms already published."""
    base = "0.7.0+gb10.cu134."
    ascending = [
        "tuning.v149",
        "tuning.v34",
        "tuning.35",
        "tuning.62",
        "20261010",
        "20261010.1",
        "20261010.2",
        "20261010.10",
        "20261011",
    ]
    versions = [Version(base + label) for label in ascending]
    assert versions == sorted(versions)
    assert Version("0.7.0+gb10") < Version(base + "20261010")
    assert Version(base + "20261010.2") < Version(base + "20261010.10")


# What gpu_tuned_check_wheel_label (tuned-common.sh) accepts, without running bash:
# read from its regex ^([a-z][a-z0-9]*\.)*[a-z][a-z0-9]*\.cu[0-9]+\.([1-9][0-9]{7})(\.(0|[1-9][0-9]*))?$
# plus gpu_tuned_valid_date (2026-12-09; the counter allow flag was removed 2026-12-12). If
# that function changes, update this table from bash on a Linux node.
SHELL_ACCEPTS = [
    ("gb10.cu134.20261011", True),
    ("gb10.cu134.20261011.2", True),
    ("g97106f879.gb10.cu133.20261011", True),
    ("gb10.cu134.20260230", False),
    ("gb10.cu134.20261011.0", True),
    ("gb10.cu134.02061011", False),
    ("gb10.cu134.tuning.62", False),
    ("gb10.cu134.tuning.v34", False),
    ("cu133", False),
    ("gb10", False),
    ("gb10.cu134.2026101", False),
]


@pytest.mark.parametrize("local,accepted", SHELL_ACCEPTS)
def test_shell_wheel_label_check_agrees_with_audit_dated_class(
    local: str, accepted: bool
) -> None:
    """gpu_tuned_check_wheel_label (bash) accepts exactly what DATED accepts."""
    assert (WheelVersionAudit.classify(local) == DATED) == accepted
