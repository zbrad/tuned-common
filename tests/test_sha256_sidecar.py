"""Tests for tuned_common.sha256_sidecar.Sha256Sidecar and WheelLabel.version.

tests/test_common.sh holds the bash specification of both.
"""

from hashlib import sha256
from pathlib import Path

from pytest import MonkeyPatch, mark

from tuned_common.sha256_sidecar import Sha256Sidecar
from tuned_common.wheel_label import WheelLabel


def test_write_sidecar_is_sha256sum_format(tmp_path: Path) -> None:
    """'<digest>  <base name>' and a passing check straight after."""
    artifact = tmp_path / "pkg.tar.gz"
    artifact.write_bytes(b"payload\n")
    assert Sha256Sidecar.write(str(artifact)) is None
    digest = sha256(b"payload\n").hexdigest()
    assert (tmp_path / "pkg.tar.gz.sha256").read_text() == f"{digest}  pkg.tar.gz\n"
    assert Sha256Sidecar.verify(str(artifact)) is None


def test_write_sidecar_bare_name_uses_working_directory(
    tmp_path: Path, monkeypatch: MonkeyPatch
) -> None:
    """A file named without a directory is found and checked from the cwd."""
    monkeypatch.chdir(tmp_path)
    Path("bare.whl").write_text("x\n")
    assert Sha256Sidecar.write("bare.whl") is None


def test_verify_sidecar_failures_name_the_cause(tmp_path: Path) -> None:
    """A changed file, a missing sidecar, and a missing file."""
    artifact = tmp_path / "pkg.tar.gz"
    artifact.write_text("payload\n")
    assert Sha256Sidecar.write(str(artifact)) is None
    artifact.write_text("tamper\n")
    side = f"{artifact}.sha256"
    assert Sha256Sidecar.verify(str(artifact)) == (
        f"ERROR: {side} does not match pkg.tar.gz."
    )
    Path(side).unlink()
    message = Sha256Sidecar.verify(str(artifact))
    assert message is not None and message.startswith(f"ERROR: {side} not found")
    assert Sha256Sidecar.verify("") == (
        "ERROR: gpu_tuned_verify_sha256_sidecar: no such file: <none>"
    )
    assert Sha256Sidecar.write(str(tmp_path / "nothing")) == (
        f"ERROR: gpu_tuned_write_sha256_sidecar: no such file: {tmp_path}/nothing"
    )


def test_write_sidecar_unwritable_directory(tmp_path: Path) -> None:
    """A sidecar that cannot be written is an ERROR naming it."""
    artifact = tmp_path / "ro" / "pkg.whl"
    artifact.parent.mkdir()
    artifact.write_text("x\n")
    artifact.parent.chmod(0o555)
    try:
        message = Sha256Sidecar.write(str(artifact))
    finally:
        artifact.parent.chmod(0o755)
    assert message is not None and f"cannot write {artifact}.sha256" in message


@mark.parametrize(
    "name,prefix,version",
    [
        (
            "/x/flash_attn-2.7.2.post1+cu133-cp312-cp312-linux_aarch64.whl",
            "flash_attn",
            "2.7.2.post1+cu133",
        ),
        (
            "flashinfer_jit_cache_sm121a-0.7.6.post1+gb10.cu134.20261210.0-cp39-abi3-"
            "linux_aarch64.whl",
            "flashinfer_jit_cache_sm121a",
            "0.7.6.post1+gb10.cu134.20261210.0",
        ),
        ("flashXinfer-1.0-py3-none-any.whl", "flash.infer", "1.0"),
    ],
)
def test_wheel_version_reads_the_version_segment(
    name: str, prefix: str, version: str
) -> None:
    """The segment between "<prefix>-" and the next dash."""
    assert WheelLabel.version(name, prefix) == (version, "")


@mark.parametrize(
    "name,prefix",
    [
        ("flashinfer_jit_cache_sm121a-1-py3-none-any.whl", "flashinfer_jit_cache"),
        ("pkg-1.0.whl", "pkg"),
    ],
)
def test_wheel_version_refuses_other_names(name: str, prefix: str) -> None:
    """No match: the bash function's ERROR line."""
    assert WheelLabel.version(name, prefix) == (
        None,
        f"ERROR: gpu_tuned_wheel_version: could not extract a version from '{name}' "
        f"(expected it to start with '{prefix}-').",
    )
