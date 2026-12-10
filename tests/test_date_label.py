"""Unit tests for tuned_common.date_label (DateLabel)."""

import pytest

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
