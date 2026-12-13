"""Parity: python/tuned_common against tuned-common.sh's recorded answers.

No bash and no WSL: every expected value below is what the bash function answered.
Recorded 2026-12-09 on the rtx50 node: the same 48 cases were run through
windows/tests/parity_case.sh in WSL (ubase) and through tuned_common at 4ecd9f2,
and matched 48/48; the values were then reproduced from 4ecd9f2's Python. An expected
value is the bash function's stdout, "" when it printed nothing, or None when it failed.
To add a case, take its answer from bash on a Linux node and record it here.
"""

from typing import Callable, Optional

import pytest

from tuned_common.build_target import BuildTarget
from tuned_common.date_label import DateLabel
from tuned_common.release_label import ReleaseLabel


class PyAnswer:
    """The Python port's answer in the form bash gives it."""

    @staticmethod
    def of(fn: Callable[[], object]) -> Optional[str]:
        """Text on success ("" for True or no output), None on failure (False or ValueError)."""
        try:
            result = fn()
        except ValueError:
            return None
        if isinstance(result, bool):
            return "" if result else None
        return "" if result is None else str(result)


# gpu_tuned_valid_date
DATES = [
    ("20261010", ""),
    ("20240229", ""),
    ("20230229", None),
    ("20261301", None),
    ("01234567", None),
    ("2026101", None),
    ("25001231", ""),
    ("abcdefgh", None),
]
# gpu_tuned_valid_variant
VARIANTS = [
    ("gb10", ""),
    ("rtx50-win", ""),
    ("n1x-win", ""),
    ("rtx50-", None),
    ("-win", None),
    ("Rtx50", None),
    ("a--b", None),
    ("r", ""),
]
# gpu_tuned_date_label
VERSIONS = [
    ("2.15.0+gb10.cu134.20261010.1", "20261010.1"),
    ("2.15.0+gb10.cu134.20261010.0", "20261010"),
    ("2.15.0+gb10.cu134.20261010", "20261010"),
    ("0.7.0+gb10.cu134.tuning.35", ""),
    ("1.0+gb10.cu134.20261310", ""),
    ("1.0+gb10.cu134.20261010.01", ""),
    ("v0.20261016.0-gb10-cu133", "20261016"),
    ("v0.20261105.3-n1x-win-cu134", "20261105.3"),
    ("v0.20261016.00-gb10-cu133", ""),
    ("v1.1.1-20261210.1-gb10-cu135", "20261210.1"),
    ("v1.1.1-20261210.0-rtx40-cu135", "20261210"),
    ("v1.0.0-20261114.0-rtx50-cu134", "20261114"),
    # The SemVer form was dropped 2026-12-12: its tags carry no date label.
    ("v1.0.1-dev.12431+20261116.0.gb10.cu134", ""),
    ("v1.0.0+20261116.2.rtx50-win.cu134", ""),
    ("v26.12-gb10-cu134-g9d97792e", ""),
    ("b7000", ""),
    ("", ""),
]
# gpu_tuned_native_tag <variant> <cuda-tag> <label> [<upstream-version>]
TAGS = [
    ("rtx50-win", "cu134", "20261210", "1.1.1", "v1.1.1-20261210.0-rtx50-win-cu134"),
    ("rtx50-win", "cu134", "20261210.3", "1.1.1", "v1.1.1-20261210.3-rtx50-win-cu134"),
    ("gb10", "cu135", "20261210.1", "", "v0.20261210.1-gb10-cu135"),
    ("gb10", "cu135", "20261210.0", "1.1.1", None),
    ("gb10", "cu135", "20261210", "0", None),
    ("gb10", "cu135", "20261210", "1.2.3.4.5", None),
    ("Rtx50", "cu134", "20261210", "1.1.1", None),
    ("rtx50", "134", "20261210", "1.1.1", None),
    ("rtx50--win", "cu134", "20261210", "1.1.1", None),
]
# gpu_tuned_next_seq <date> (taken labels on stdin)
SEQS = [
    ("20261210", [], "0"),
    ("20261210", ["20261210"], "1"),
    ("20261210", ["20261210", "20261210.2"], "1"),
    ("20261210", ["20261209", "20261210.1"], "0"),
    ("20261310", [], None),
]


@pytest.mark.parametrize("day,bash", DATES)
def test_parity_valid_date(day: str, bash: Optional[str]) -> None:
    assert PyAnswer.of(lambda: DateLabel.valid_date(day)) == bash


@pytest.mark.parametrize("variant,bash", VARIANTS)
def test_parity_valid_variant(variant: str, bash: Optional[str]) -> None:
    assert PyAnswer.of(lambda: BuildTarget.valid_variant(variant)) == bash


@pytest.mark.parametrize("version,bash", VERSIONS)
def test_parity_date_label(version: str, bash: Optional[str]) -> None:
    assert PyAnswer.of(lambda: ReleaseLabel.date_label(version)) == bash


@pytest.mark.parametrize("variant,cuda,label,version,bash", TAGS)
def test_parity_native_tag(
    variant: str, cuda: str, label: str, version: str, bash: Optional[str]
) -> None:
    assert (
        PyAnswer.of(
            lambda: ReleaseLabel.native_tag(
                BuildTarget(variant, cuda), DateLabel.parse(label), version or None
            )
        )
        == bash
    )


@pytest.mark.parametrize("day,taken,bash", SEQS)
def test_parity_next_seq(day: str, taken: list[str], bash: Optional[str]) -> None:
    assert (
        PyAnswer.of(lambda: ReleaseLabel.next_seq(day, map(DateLabel.parse, taken)))
        == bash
    )
