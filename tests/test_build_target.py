"""Unit tests for tuned_common.build_target (BuildTarget)."""

from pytest import mark, raises

from tuned_common.build_target import BuildTarget


@mark.parametrize("variant", ["gb10", "rtx50-win", "n1x-win"])
def test_build_target_accepts_shipped_variants(variant: str) -> None:
    assert BuildTarget(variant, "cu134").variant == variant


@mark.parametrize(
    "variant,cuda_tag",
    [("Rtx50", "cu134"), ("rtx50--win", "cu134"), ("-win", "cu134"), ("gb10", "134")],
)
def test_build_target_rejects_malformed(variant: str, cuda_tag: str) -> None:
    with raises(ValueError):
        BuildTarget(variant, cuda_tag)
