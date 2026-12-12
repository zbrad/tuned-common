"""Reading and ranking native release tags, and the release-tag check.

Port of gpu_tuned_native_tag_fields, gpu_tuned_newest_release_tag and
gpu_tuned_check_release_tag from tuned-common.sh (2026-12-12), one grammar for all
three:

    v1.0.1-dev.12431+20261116.0.gb10.cu134  1.0.1 dev 12431 20261116 0 gb10 cu134
    v1.0.0+20261116.2.rtx50-win.cu134       1.0.0 release - 20261116 2 rtx50-win cu134
    v1.0.0-20261115.1-gb10-cu134            1.0.0 release - 20261115 1 gb10 cu134
    v0.20261011.0-gb10-cu134                0 release - 20261011 0 gb10 cu134

The two older forms predate channels and read as release builds; an impossible date
reads as no tag. Ranking is SemVer precedence (each version part a number, a release
above the dev builds of its version, dev builds by upstream build number), then date,
then sequence, never list order; ties keep the first tag listed, as bash did.
"""

from logging import getLogger
from re import escape, fullmatch
from typing import NamedTuple, Optional

from tuned_common.build_target import BuildTarget
from tuned_common.date_label import DateLabel
from tuned_common.release_label import ReleaseLabel

logger = getLogger(__name__)

_SEMVER = (
    r"v((0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*))(-dev\.(0|[1-9][0-9]*))?"
    r"\+(([1-9][0-9]{7})\.(0|[1-9][0-9]*)\.([a-z][a-z0-9]*(-[a-z0-9]+)*)\.(cu[0-9]+))"
)
_V0 = r"v0\.([1-9][0-9]{7})\.(0|[1-9][0-9]*)-([a-z][a-z0-9]*(-[a-z0-9]+)*)-(cu[0-9]+)"
_VERSIONED = (
    r"v((0|[1-9][0-9]*)(\.(0|[1-9][0-9]*)){0,3})-([1-9][0-9]{7})\.(0|[1-9][0-9]*)-"
    r"([a-z][a-z0-9]*(-[a-z0-9]+)*)-(cu[0-9]+)"
)


class _Fields(NamedTuple):
    """The parts of a dated native tag; build is "-" outside the dev channel."""

    version: str
    channel: str
    build: str
    date: str
    seq: str
    variant: str
    cuda: str

    def line(self) -> str:
        """The space-separated line gpu_tuned_native_tag_fields prints."""
        return " ".join(self)


class NativeTag:
    """The native tag grammar: its fields, the newest of a list, the release check."""

    @staticmethod
    def fields(tag: str) -> Optional[_Fields]:
        """The fields of a dated native tag, or None for anything else."""
        found: Optional[_Fields] = None
        semver = fullmatch(_SEMVER, tag)
        if semver is not None:
            dev = semver.group(5) is not None
            found = _Fields(
                semver.group(1),
                "dev" if dev else "release",
                semver.group(6) if dev else "-",
                semver.group(8),
                semver.group(9),
                semver.group(10),
                semver.group(12),
            )
        elif (v0 := fullmatch(_V0, tag)) is not None:
            found = _Fields(
                "0", "release", "-", v0.group(1), v0.group(2), v0.group(3), v0.group(5)
            )
        elif (versioned := fullmatch(_VERSIONED, tag)) is not None:
            found = _Fields(
                versioned.group(1),
                "release",
                "-",
                versioned.group(5),
                versioned.group(6),
                versioned.group(7),
                versioned.group(9),
            )
        if found is None or not DateLabel.valid_date(found.date):
            return None
        return found

    @staticmethod
    def newest(
        tags: list[str], variant: str, cuda: str, channel: str = "release"
    ) -> tuple[Optional[str], Optional[str]]:
        """(the newest tag for <variant> <cuda>, a note to show), (None, None) if none.

        A pre-date tag (v<ver>-<variant>-<cuda>[-g<sha>]) is used only when no dated
        tag for that variant and toolkit exists at all, with a note.

        Raises:
            ValueError: a bad variant, toolkit tag or channel.
        """
        if (
            not BuildTarget.valid_variant(variant)
            or "\n" in variant
            or fullmatch(r"cu[0-9]+", cuda) is None
            or channel not in ("release", "dev")
        ):
            raise ValueError(
                f"need <variant> <cuNNN> [release|dev], got '{variant}' '{cuda}' "
                f"'{channel}'"
            )
        legacy_re = rf"v[0-9].*-{escape(variant)}-{escape(cuda)}(-g[0-9a-f]+)?"
        best: Optional[str] = None
        best_key = ""
        legacy: Optional[str] = None
        dated = False
        for tag in tags:
            found = NativeTag.fields(tag)
            if found is not None:
                if (found.variant, found.cuda) != (variant, cuda):
                    continue
                dated = True
                if channel != "dev" and found.channel != "release":
                    continue
                key = NativeTag._rank(found)
                if best is None or key > best_key:
                    best, best_key = tag, key
            elif legacy is None and fullmatch(legacy_re, tag) is not None:
                legacy = tag
        if best is not None:
            return best, None
        if legacy is not None and not dated:
            note = (
                f"NOTE: no date-label {variant}-{cuda} release exists; using the "
                f"older-form tag {legacy}."
            )
            return legacy, note
        return None, None

    @staticmethod
    def release_tag_problem(tag: str, allow_counter: bool) -> tuple[bool, str]:
        """(acceptable, message): a release tag must carry the date label.

        With <allow_counter> (GPU_TUNED_ALLOW_COUNTER_LABEL=1) a tag without one is
        accepted with a warning; message is "" for a dated tag.
        """
        if ReleaseLabel.date_label(tag) is not None:
            return True, ""
        if allow_counter:
            return True, (
                f"WARNING: gpu_tuned_check_release_tag: '{tag}' carries no date label "
                "(GPU_TUNED_ALLOW_COUNTER_LABEL=1); migrate this repo to "
                "v<upstream-version>-<YYYYMMDD>.<seq>-<variant>-cu<cuda> (native) or "
                "<variant>.cu<cuda>.<YYYYMMDD>[.<seq>] (wheel)."
            )
        return False, (
            f"ERROR: gpu_tuned_check_release_tag: release tag '{tag}' carries no date "
            "label. Native tags are v<upstream-version>-<YYYYMMDD>.<seq>-<variant>-"
            "cu<cuda> or the older v0.<YYYYMMDD>.<seq>-<variant>-cu<cuda> "
            "(gpu_tuned_native_tag); wheel tags end <variant>.cu<cuda>.<YYYYMMDD>"
            "[.<seq>] (docs/ARCHITECTURE.md E2)."
        )

    @staticmethod
    def _rank(found: _Fields) -> str:
        """bash's ranking key: 4 version parts, channel, build, date, sequence."""
        parts = [*found.version.split("."), "0", "0", "0", "0"]
        version_key = "".join(f"{int(p):012d}" for p in parts)[:48]
        release = found.channel == "release"
        build = 0 if release else int(found.build)
        return (
            f"{version_key} {1 if release else 0} {build:012d} {found.date} "
            f"{int(found.seq):012d}"
        )
