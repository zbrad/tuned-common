"""Unit tests for tuned_common.cli_options (CliOptions)."""

from tuned_common.cli_options import CliOptions


def test_cli_options_to_args_spells_long_options() -> None:
    args = CliOptions.to_args(
        {"max_count": 1, "format": "%cd", "tags": True, "no_walk": False}
    )
    assert args == ["--max-count=1", "--format=%cd", "--tags"]
