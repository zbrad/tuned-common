"""Unit tests for tuned_common.date_label (DateLabel)."""

import pytest
from packaging.version import Version

from tuned_common.date_label import DateLabel


@pytest.mark.parametrize("text", ["20261210", "20261210.1", "20240229.12"])
def test_date_label_parse_round_trips(text: str) -> None:
    assert str(DateLabel.parse(text)) == text


def test_date_label_seq_zero_is_bare_day() -> None:
    assert str(DateLabel("20261210", 0)) == "20261210"


@pytest.mark.parametrize(
    "text", ["20261210.0", "20261210.01", "2026121", "20261310", "20230229", "x.1", ""]
)
def test_date_label_parse_rejects_malformed(text: str) -> None:
    with pytest.raises(ValueError):
        DateLabel.parse(text)


def test_date_label_rejects_negative_seq() -> None:
    with pytest.raises(ValueError):
        DateLabel("20261210", -1)


def test_date_label_orders_by_day_then_seq() -> None:
    labels = [DateLabel("20261210", 2), DateLabel("20261209", 5), DateLabel("20261210")]
    assert [str(x) for x in sorted(labels)] == ["20261209.5", "20261210", "20261210.2"]


@pytest.mark.parametrize("text", ["202612152147", "202612150530", "202602282359"])
def test_date_label_stamp_parse_round_trips(text: str) -> None:
    label = DateLabel.parse(text)
    assert str(label) == text and label.is_stamp and label.seq == 0


@pytest.mark.parametrize(
    "text",
    [
        "202612152400",  # hour 24
        "202612152160",  # minute 60
        "202602301200",  # 30 February
        "002612152147",  # zero-led
        "20261215214",  # 11 digits
        "2026121521470",  # 13 digits
    ],
)
def test_date_label_stamp_parse_rejects_malformed(text: str) -> None:
    with pytest.raises(ValueError):
        DateLabel.parse(text)


def test_date_label_stamp_rejects_sequence() -> None:
    with pytest.raises(ValueError):
        DateLabel("20261215", 1, "2147")


def test_date_label_stamp_outranks_every_older_label() -> None:
    labels = [
        DateLabel.parse("20261216.3"),
        DateLabel.parse("202612150004"),
        DateLabel.parse("20261215.1"),
        DateLabel.parse("202612142359"),
    ]
    assert [str(x) for x in sorted(labels)] == [
        "20261215.1",
        "20261216.3",
        "202612142359",
        "202612150004",
    ]


def test_date_label_order_matches_pep440() -> None:
    """The order DateLabel gives is the order pip gives the wheel versions."""
    texts = ["20261216.3", "202612150004", "20261215.1", "20261215", "202612142359"]
    by_label = sorted(texts, key=DateLabel.parse)
    by_pep440 = sorted(texts, key=lambda t: Version(f"1.0+gb10.cu134.{t}"))
    assert by_label == by_pep440


def test_date_label_stamp_keeps_leading_zero_in_pep440() -> None:
    """Why the stamp is one segment: PEP 440 keeps 202612150530 but drops .0530."""
    assert str(Version("1.0+gb10.cu134.202612150530")).endswith(".202612150530")
    assert str(Version("1.0+gb10.cu134.20261215.0530")).endswith(".20261215.530")
