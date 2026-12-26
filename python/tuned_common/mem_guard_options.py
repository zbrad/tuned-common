"""The settings of one tuned_common.mem_guard.MemGuard run."""

from argparse import ArgumentParser, Namespace
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

from tuned_common.device_spec import DeviceSpec

GIB_KIB = 1 << 20


@dataclass(frozen=True)
class MemGuardOptions:
    """What a MemGuard enforces: the MemAvailable floor, the sampling, the limits.

    There is no default floor: take the variant's (variant_floor_kib) or give one.
    A 1 s sample is the default interval: 10 s missed a fast allocator's low point
    (a GB10 pressure test on 2026-11-06 read 61.9 GiB while the job itself saw 17.8).
    """

    floor_kib: int
    interval_s: float = 1.0
    timeout_s: Optional[float] = None
    grace_s: float = 10.0
    mem_log: Optional[Path] = None

    def __post_init__(self) -> None:
        if self.floor_kib < 0 or self.interval_s <= 0 or self.grace_s < 0:
            raise ValueError("floor and grace must be >= 0 and the interval > 0")
        if self.timeout_s is not None and self.timeout_s <= 0:
            raise ValueError("timeout must be positive")

    @staticmethod
    def variant_floor_kib(variant: str, data_dir: Optional[Path] = None) -> int:
        """<variant>'s GPU_TUNED_MEM_FLOOR_GIB, in kB.

        Raises:
            ValueError: an unknown variant, or a device file without a valid floor.
        """
        spec = DeviceSpec.load(data_dir or MemGuardOptions.default_data_dir(), variant)
        return spec.mem_floor_gib * GIB_KIB

    @staticmethod
    def default_data_dir() -> Path:
        """tuned/common-data in a consumer, or the tuned-common checkout itself."""
        package_parent = Path(__file__).resolve().parent.parent
        vendored = package_parent.parent / "common-data"
        return vendored if (vendored / "devices").is_dir() else package_parent.parent

    @classmethod
    def from_namespace(cls, ns: Namespace) -> "MemGuardOptions":
        """The options parser() parsed (the command line's "command" is not one).

        Raises:
            ValueError: as variant_floor_kib, or a value __post_init__ refuses.
        """
        if ns.variant is not None:
            floor_kib = cls.variant_floor_kib(ns.variant, ns.data_dir)
        else:
            floor_kib = int(ns.floor_gib * GIB_KIB)
        return cls(floor_kib, ns.interval, ns.timeout, ns.grace, ns.mem_log)

    @staticmethod
    def parser() -> ArgumentParser:
        """The mem_guard.py command line: these options, then -- command..."""
        parser = ArgumentParser(
            prog="mem_guard.py",
            description="Run a command under a wall-clock timeout and a MemAvailable floor.",
        )
        which = parser.add_mutually_exclusive_group(required=True)
        which.add_argument("--variant", default=None)
        which.add_argument("--floor-gib", type=float, default=None)
        parser.add_argument("--data-dir", type=Path, default=None)
        parser.add_argument("--interval", type=float, default=1.0)
        parser.add_argument("--timeout", type=float, default=None)
        parser.add_argument("--grace", type=float, default=10.0)
        parser.add_argument("--log", type=Path, default=None)
        parser.add_argument("--mem-log", type=Path, default=None)
        parser.add_argument("command", nargs="+")
        return parser
