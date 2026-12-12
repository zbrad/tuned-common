"""The shared-object name gates: device-code classification, the F1 axis marks, and
the unique-identity gate of a package stage.

Port of gpu_tuned_so_has_device_code, gpu_tuned_so_mark_for, gpu_tuned_verify_so_axes
and gpu_tuned_verify_unique_sonames from tuned-common.sh (2026-12-12,
docs/ARCHITECTURE.md F1), with their messages and order. The same tools run, found on
PATH as bash found them: cuobjdump (${CUDA_HOME}/bin/cuobjdump when CUDA_HOME is set)
and patchelf, whose success on --print-needed is what "is an ELF" means here.

The stage's files come from the caller in the order bash's "${stage}"/* gave them (the
locale's collation), so violations print in the same order. Caller patterns (keep,
assume-present, the mark) are searched unanchored, as [[ =~ ]] does, and an invalid one
matches nothing, as there; they are read as Python regular expressions, which agree
with POSIX ERE on everything the consumers use (^, $, \\., \\+, groups, alternation,
bracket ranges) but not on POSIX classes such as [[:alpha:]].

Lines are (on_stdout, text); a check returns (passed, lines).
"""

from logging import getLogger
from os.path import exists, isdir, isfile, islink
from re import DOTALL, escape, fullmatch, search, sub
from re import error as RegexError
from shutil import which
from subprocess import DEVNULL, PIPE, STDOUT
from subprocess import run as run_process
from typing import Optional
from warnings import catch_warnings, simplefilter

from tuned_common.build_target import BuildTarget

logger = getLogger(__name__)

Lines = list[tuple[bool, str]]

_LIB = r"lib.+\.so(\.[0-9]+)*"


class SonameGate:
    """What a package stage's shared objects are called, checked before it ships."""

    def __init__(self, cuda_home: str) -> None:
        """<cuda_home> is $CUDA_HOME ("" when unset), which picks the cuobjdump."""
        self.cuda_home = cuda_home

    def has_device_code(self, path: str) -> tuple[int, Optional[str]]:
        """(0 device code, 1 none, 2 cannot tell) and the ERROR line for 2."""
        fn = "ERROR: gpu_tuned_so_has_device_code: "
        if not isfile(path):
            return 2, f"{fn}no such file: {path}"
        tool = f"{self.cuda_home}/bin/cuobjdump" if self.cuda_home else "cuobjdump"
        if which(tool) is None:
            return (
                2,
                f"{fn}cuobjdump not found (set CUDA_HOME); cannot classify {path}.",
            )
        out = b"".join(
            SonameGate._merged([tool, listing, path])
            for listing in ("--list-elf", "--list-ptx")
        )
        text = out.decode("utf-8", "surrogateescape").rstrip("\n")
        if search(r"(?m)^(ELF|PTX) file +[0-9]+:", text):
            return 0, None
        if "does not contain device code" in text:
            return 1, None
        return 2, f"{fn}cuobjdump could not classify {path}: {text.split(chr(10))[0]}"

    def mark_for(self, path: str, variant: str, toolkit: str) -> tuple[str, Lines]:
        """The mark <path> must carry ("" when it cannot be told) and the lines said.

        "-<variant>-<toolkit>" with device code or when it NEEDs a library already
        carrying them, else "-<toolkit>".
        """
        if not BuildTarget.valid_variant(variant) or not fullmatch(
            r"cu[0-9]+", toolkit
        ):
            return "", [
                (
                    False,
                    "ERROR: gpu_tuned_so_mark_for: need <elf> <variant> <cuNNN>, got "
                    f"'{variant}' '{toolkit}'.",
                )
            ]
        code, message = self.has_device_code(path)
        if code == 2:
            return "", [(False, message or "")]
        both = f"-{variant}-{toolkit}"
        if code == 0:
            return both, []
        needed = SonameGate._patchelf("--print-needed", path)[1]
        pattern = rf"lib.+{escape(both)}\.so(\.[0-9]+)*"
        if any(fullmatch(pattern, name, DOTALL) for name in needed):
            return both, []
        return f"-{toolkit}", []

    def verify_axes(
        self, stage: str, files: list[str], target: list[str], keep: str
    ) -> tuple[bool, Lines]:
        """The F1 gate over <files> (the stage's entries), <target> = [variant,
        toolkit, system-manifest or "-"]."""
        variant, toolkit, manifest = target
        fn = "ERROR: gpu_tuned_verify_so_axes: "
        if not isdir(stage):
            return False, [(False, f"{fn}no such stage directory: {stage}")]
        system = SonameGate._manifest(manifest)
        if system is None:
            return False, [(False, f"{fn}no such system manifest: {manifest}")]
        lines: Lines = []
        for path in files:
            if not isfile(path) or islink(path):
                continue
            name = SonameGate._basename(path)
            if not fullmatch(_LIB, name, DOTALL):
                continue
            if SonameGate._patchelf("--print-needed", path)[0] != 0:
                continue
            if name in system or (keep and SonameGate._ere(keep, name)):
                continue
            mark, said = self.mark_for(path, variant, toolkit)
            lines += said
            if not mark:
                lines.append(
                    (
                        False,
                        f"VIOLATION: {name} cannot be classified, so its name cannot "
                        "be checked.",
                    )
                )
                continue
            lines += SonameGate._axis_violations(path, name, mark, variant, toolkit)
        return not lines, lines

    @staticmethod
    def verify_unique(
        stage: str, files: list[str], manifest: str, patterns: list[str]
    ) -> tuple[bool, Lines]:
        """The unique-identity gate; <patterns> = [keep, assume-present, mark-regex]."""
        keep, assume, mark = patterns
        fn = "ERROR: gpu_tuned_verify_unique_sonames: "
        if not isdir(stage):
            return False, [(False, f"{fn}no such stage directory: {stage}")]
        system = SonameGate._manifest(manifest)
        if system is None:
            return False, [(False, f"{fn}no such system manifest: {manifest}")]
        marked = rf"({mark})\.so"
        lines: Lines = []
        for path in files:
            if not isfile(path) or islink(path):
                continue
            rc, needed = SonameGate._patchelf("--print-needed", path)
            if rc != 0:
                continue
            name = SonameGate._basename(path)
            if fullmatch(_LIB, name, DOTALL):
                soname = SonameGate._soname(path)
                if name in system or (keep and SonameGate._ere(keep, name)):
                    pass
                elif SonameGate._ere(marked, name):
                    if soname and not SonameGate._ere(marked, soname):
                        lines.append(
                            (
                                False,
                                f"VIOLATION: {name} is renamed but its SONAME is "
                                f"'{soname}'.",
                            )
                        )
                else:
                    lines.append(
                        (
                            False,
                            f"VIOLATION: {name} is not tuned, not kept and not a "
                            "recorded system library: it would ship under a shared "
                            f"identity (SONAME '{soname or 'none'}').",
                        )
                    )
            for dep in needed:
                if not dep or exists(f"{stage}/{dep}"):
                    continue
                if SonameGate._ere(marked, dep):
                    lines.append(
                        (
                            False,
                            f"VIOLATION: {name} needs {dep}, which is not in the "
                            "stage.",
                        )
                    )
                elif not (assume and SonameGate._ere(assume, dep)):
                    lines.append(
                        (
                            False,
                            f"VIOLATION: {name} needs {dep}, which is neither in the "
                            "stage nor assumed present on the target.",
                        )
                    )
        return not lines, lines

    @staticmethod
    def default_mark_re(so_mark: str) -> str:
        """GPU_TUNED_SO_MARK as an ERE, escaped as the bash sed expression did."""
        return sub(r"([][\\.*^$+?(){}|])", r"\\\1", so_mark)

    @staticmethod
    def _axis_violations(
        path: str, name: str, mark: str, variant: str, toolkit: str
    ) -> Lines:
        """What is wrong with <name> and its SONAME for <mark>."""
        lines: Lines = []
        base = fullmatch(r"(lib.+)\.so(\.[0-9]+)*", name, DOTALL)
        stem = base.group(1) if base is not None else ""
        if not stem.endswith(mark):
            why = (
                "no device code: toolkit only"
                if mark == f"-{toolkit}"
                else "it has device code: variant and toolkit"
            )
            lines.append(
                (False, f"VIOLATION: {name} must end in '{mark}' before .so ({why}).")
            )
        elif mark == f"-{toolkit}" and stem.endswith(f"-{variant}-{toolkit}"):
            lines.append(
                (
                    False,
                    f"VIOLATION: {name} has no device code, so it must not carry the "
                    f"variant (expected '{mark}').",
                )
            )
        soname = SonameGate._soname(path)
        if soname and not fullmatch(
            rf"lib.+{escape(mark)}\.so(\.[0-9]+)*", soname, DOTALL
        ):
            lines.append(
                (
                    False,
                    f"VIOLATION: {name} has SONAME '{soname}', which does not end in "
                    f"'{mark}' before .so.",
                )
            )
        return lines

    @staticmethod
    def _ere(pattern: str, text: str) -> bool:
        """[[ <text> =~ <pattern> ]]: an unanchored search; an invalid pattern is no
        match, silently."""
        try:
            with catch_warnings():
                simplefilter("ignore")
                return search(pattern, text) is not None
        except RegexError:
            return False

    @staticmethod
    def _manifest(manifest: str) -> Optional[set[str]]:
        """The recorded system library names ("-": none); None if the file is missing.

        Read as `while IFS= read -r` read it: an unterminated last line is not read.
        """
        if manifest == "-":
            return set()
        if not isfile(manifest):
            return None
        with open(manifest, "rb") as handle:
            lines = handle.read().decode("utf-8", "surrogateescape").split("\n")[:-1]
        return {line for line in lines if line}

    @staticmethod
    def _patchelf(option: str, path: str) -> tuple[int, list[str]]:
        """patchelf <option> <path> 2>/dev/null: its rc and lines as `while read`
        reads them (127 when patchelf is missing, as a shell gives)."""
        try:
            done = run_process(
                ["patchelf", option, path], stdout=PIPE, stderr=DEVNULL, check=False
            )
        except OSError:
            return 127, []
        text = done.stdout.decode("utf-8", "surrogateescape")
        return done.returncode, text.split("\n")[:-1]

    @staticmethod
    def _merged(argv: list[str]) -> bytes:
        """<argv>'s stdout and stderr together (2>&1); b"" if it cannot start."""
        try:
            return run_process(argv, stdout=PIPE, stderr=STDOUT, check=False).stdout
        except OSError:
            return b""

    @staticmethod
    def _soname(path: str) -> str:
        """$(patchelf --print-soname <path> 2>/dev/null || true)."""
        try:
            done = run_process(
                ["patchelf", "--print-soname", path],
                stdout=PIPE,
                stderr=DEVNULL,
                check=False,
            )
        except OSError:
            return ""
        return done.stdout.decode("utf-8", "surrogateescape").rstrip("\n")

    @staticmethod
    def _basename(path: str) -> str:
        """What the basename command prints: trailing slashes dropped first."""
        stripped = path.rstrip("/")
        if not stripped:
            return "/" if path else ""
        return stripped.rsplit("/", 1)[-1]
