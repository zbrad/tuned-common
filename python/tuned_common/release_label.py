"""Release labels and native release tags (docs/VERSIONING.md).

Port of tuned-common.sh: gpu_tuned_valid_variant, gpu_tuned_valid_date,
gpu_tuned_date_label, gpu_tuned_label_seq, gpu_tuned_next_seq, gpu_tuned_native_tag,
gpu_tuned_head_date, gpu_tuned_taken_date_labels and gpu_tuned_allocate_date_label.
The bash comments there are the specification; tests/test_py_parity.py compares the two.
"""

import logging
import os
import re
from datetime import date
from pathlib import Path
from subprocess import run
from typing import Iterable, Optional

logger = logging.getLogger(__name__)

_VARIANT = r"[a-z][a-z0-9]*(?:-[a-z0-9]+)*"
_INT = r"(?:0|[1-9][0-9]*)"
_VARIANT_RE = re.compile(rf"^{_VARIANT}$")
_DATE_RE = re.compile(r"^[1-9][0-9]{7}$")
_SEQ_RE = re.compile(rf"^{_INT}$")
_CUDA_TAG_RE = re.compile(r"^cu[0-9]+$")
_VERSION_RE = re.compile(rf"^{_INT}(?:\.{_INT}){{0,3}}$")
# The four forms gpu_tuned_date_label reads, in the order it tries them.
_WHEEL_RE = re.compile(rf"\.cu[0-9]+\.([1-9][0-9]{{7}})(?:\.({_INT}))?$")
_TAG_V0_RE = re.compile(rf"^v0\.([1-9][0-9]{{7}})\.({_INT})-{_VARIANT}-cu[0-9]+$")
_TAG_VERSION_RE = re.compile(
    rf"^v{_INT}(?:\.{_INT}){{0,3}}-([1-9][0-9]{{7}})\.({_INT})-{_VARIANT}-cu[0-9]+$"
)
_TAG_SEMVER_RE = re.compile(
    rf"^v{_INT}\.{_INT}\.{_INT}(?:-dev\.{_INT})?\+([1-9][0-9]{{7}})\.({_INT})\."
    rf"{_VARIANT}\.cu[0-9]+$"
)


class ReleaseLabel:
    """Date labels (<YYYYMMDD>[.<seq>]) and the native release tags built from them."""

    @staticmethod
    def valid_variant(variant: str) -> bool:
        """Lowercase alphanumeric segments joined by single hyphens (gb10, rtx50-win)."""
        return _VARIANT_RE.match(variant) is not None

    @staticmethod
    def valid_date(text: str) -> bool:
        """An 8-digit real calendar date that does not start with 0."""
        if _DATE_RE.match(text) is None:
            return False
        try:
            date(int(text[:4]), int(text[4:6]), int(text[6:]))
        except ValueError:
            return False
        return True

    @classmethod
    def date_label(cls, version: str) -> str:
        """The "<YYYYMMDD>[.<seq>]" a wheel version or native tag carries, else "".

        Sequence 0 reads as the bare date, as in bash.
        """
        match = _WHEEL_RE.search(version)
        if match is None:
            for pattern in (_TAG_V0_RE, _TAG_VERSION_RE, _TAG_SEMVER_RE):
                match = pattern.match(version)
                if match is not None:
                    break
        if match is None or not cls.valid_date(match.group(1)):
            return ""
        seq = match.group(2)
        return match.group(1) if seq in (None, "0") else f"{match.group(1)}.{seq}"

    @staticmethod
    def label_seq(label: str) -> str:
        """The sequence of a label: the text after the first dot, "0" for a bare date."""
        return label.split(".", 1)[1] if "." in label else "0"

    @classmethod
    def next_seq(cls, day: str, taken: Iterable[str]) -> int:
        """The lowest sequence whose label for <day> is not in <taken>.

        Raises:
            ValueError: <day> is not a valid date.
        """
        if not cls.valid_date(day):
            raise ValueError(f"{day!r} is not a valid YYYYMMDD date")
        used = set(taken)
        seq = 0
        while (day if seq == 0 else f"{day}.{seq}") in used:
            seq += 1
        return seq

    @classmethod
    def native_tag(
        cls, variant: str, cuda_tag: str, label: str, version: Optional[str] = None
    ) -> str:
        """The release tag of a native build, e.g. v1.1.1-20261210.0-rtx50-win-cu134.

        Without <version>, the older v0.<date>.<seq>-<variant>-<cuda> form.

        Raises:
            ValueError: any part is malformed.
        """
        day = label.split(".", 1)[0]
        seq = cls.label_seq(label)
        if (
            not cls.valid_variant(variant)
            or _CUDA_TAG_RE.match(cuda_tag) is None
            or not cls.valid_date(day)
            or _SEQ_RE.match(seq) is None
            or (label != day and (seq == "0" or label != f"{day}.{seq}"))
        ):
            raise ValueError(
                f"need <variant> <cuNNN> <YYYYMMDD[.seq]>, got "
                f"{variant!r} {cuda_tag!r} {label!r}"
            )
        if not version:
            return f"v0.{day}.{seq}-{variant}-{cuda_tag}"
        if _VERSION_RE.match(version) is None or version == "0":
            raise ValueError(
                f"upstream version {version!r} must be 1-4 dot-separated canonical "
                f"integers, and not 0 alone"
            )
        return f"v{version}-{day}.{seq}-{variant}-{cuda_tag}"

    @classmethod
    def head_date(cls, repo: Path) -> str:
        """The UTC committer date of HEAD as YYYYMMDD (not the wall clock).

        Raises:
            ValueError: no readable HEAD date.
        """
        env = dict(os.environ, TZ="UTC")
        result = run(
            [
                "git",
                "-C",
                str(repo),
                "log",
                "-1",
                "--format=%cd",
                "--date=format-local:%Y%m%d",
                "HEAD",
            ],
            capture_output=True,
            text=True,
            env=env,
            check=False,
        )
        day = result.stdout.strip()
        if result.returncode != 0 or not cls.valid_date(day):
            raise ValueError(
                f"cannot read a valid HEAD commit date in {repo} (got {day!r})"
            )
        return day

    @classmethod
    def taken_date_labels(cls, repo: Path, remote: str = "origin") -> set[str]:
        """Every date label carried by a tag in <remote> or locally.

        Raises:
            ValueError: the remote cannot be read (a silent fallback to local tags
                could hand out a published sequence).
        """
        remote_tags = run(
            ["git", "-C", str(repo), "ls-remote", "--tags", remote],
            capture_output=True,
            text=True,
            check=False,
        )
        if remote_tags.returncode != 0:
            raise ValueError(
                f"cannot read tags from remote {remote!r} in {repo}; check the network, "
                f"or choose the sequence with GPU_TUNED_LABEL_SEQ=<n>"
            )
        local_tags = run(
            ["git", "-C", str(repo), "tag", "--list"],
            capture_output=True,
            text=True,
            check=True,
        )
        names = {
            line.split()[1].removeprefix("refs/tags/").removesuffix("^{}")
            for line in remote_tags.stdout.splitlines()
            if len(line.split()) == 2
        }
        names.update(local_tags.stdout.split())
        return {label for label in map(cls.date_label, names) if label}

    @classmethod
    def allocate(cls, repo: Path, remote: str = "origin") -> str:
        """The label for a build of HEAD: its UTC date plus the lowest unused sequence.

        GPU_TUNED_LABEL_SEQ=<n> skips the remote lookup (offline or never-published builds).

        Raises:
            ValueError: bad override, unreadable HEAD date or remote.
        """
        day = cls.head_date(repo)
        override = os.environ.get("GPU_TUNED_LABEL_SEQ", "")
        if override:
            if _SEQ_RE.match(override) is None:
                raise ValueError(
                    f"GPU_TUNED_LABEL_SEQ={override!r} must be a canonical integer"
                )
            seq = int(override)
        else:
            seq = cls.next_seq(day, cls.taken_date_labels(repo, remote))
        label = day if seq == 0 else f"{day}.{seq}"
        logger.info("allocated release label %s", label)
        return label
