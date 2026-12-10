"""Unit tests for tuned_common.git_fields (GitFields) and the CommitInfo record."""

from dataclasses import dataclass

import pytest

from tuned_common.commit_info import CommitInfo
from tuned_common.git_fields import GitFields


@dataclass(frozen=True)
class Plain:
    """A dataclass with no git fields."""

    name: str = ""


def test_git_fields_format_of_joins_codes_with_nul() -> None:
    assert GitFields.format_of(CommitInfo) == "%H%x00%cd%x00%s"


def test_git_fields_parse_round_trips() -> None:
    commit = CommitInfo(sha="a" * 40, committer_date="20261210", subject="fix: a, b")
    text = "\0".join([commit.sha, commit.committer_date, commit.subject])
    assert GitFields.parse(CommitInfo, text) == commit


def test_git_fields_parse_rejects_wrong_field_count() -> None:
    with pytest.raises(ValueError):
        GitFields.parse(CommitInfo, "only-one-field")


def test_git_fields_rejects_record_without_git_fields() -> None:
    with pytest.raises(TypeError):
        GitFields.format_of(Plain)
