"""No bare `import x` in python/, tools/ or tests/: name what is used, with `from`.

The style rule (user, 2026-12-11; global CLAUDE.md and /python-style section 1) covers
the standard library too: `from subprocess import run`, not `import subprocess`. Two
exceptions, each checked here so neither can spread:

- `import tuned_common_path`: a side-effect import (it puts python/ on sys.path) with
  nothing to name.
- `import sys` in a file that reads sys.stdout, sys.stderr or sys.stdin: a from-import
  binds the stream when the module is imported, so pytest's per-test capture (and any
  later redirection) never sees what is printed. Measured 2026-12-17: binding them
  failed 31 tests.
"""

from ast import Attribute, Import, Name, parse, walk
from pathlib import Path

from pytest import mark

ROOT = Path(__file__).resolve().parent.parent
SCANNED = sorted(
    [
        *(ROOT / "python").rglob("*.py"),
        *(ROOT / "tools").glob("*.py"),
        *(ROOT / "tests").glob("*.py"),
    ]
)
SIDE_EFFECT = {"tuned_common_path"}
STREAMS = {"stdout", "stderr", "stdin"}


class BareImports:
    """Finds `import x` statements the style rule does not allow."""

    @staticmethod
    def found(source: str) -> list[str]:
        """Each disallowed import in <source>, as "line N: import x"."""
        tree = parse(source)
        streams = any(
            isinstance(node, Attribute)
            and isinstance(node.value, Name)
            and node.value.id == "sys"
            and node.attr in STREAMS
            for node in walk(tree)
        )
        bad = []
        for node in walk(tree):
            if not isinstance(node, Import):
                continue
            for alias in node.names:
                if alias.name in SIDE_EFFECT or (alias.name == "sys" and streams):
                    continue
                bad.append(f"line {node.lineno}: import {alias.name}")
        return bad


class TestFromImports:
    """The rule holds in every scanned file, and the checker itself works."""

    @mark.parametrize("path", SCANNED, ids=lambda p: str(p.relative_to(ROOT)))
    def test_no_bare_imports_in_file(self, path: Path) -> None:
        assert BareImports.found(path.read_text(encoding="utf-8")) == []

    def test_bare_stdlib_import_is_found(self) -> None:
        assert BareImports.found("import os\nos.getcwd()\n") == ["line 1: import os"]

    def test_sys_for_streams_is_allowed(self) -> None:
        assert BareImports.found("import sys\nprint(1, file=sys.stderr)\n") == []

    def test_sys_without_streams_is_found(self) -> None:
        assert BareImports.found("import sys\nsys.exit(0)\n") == ["line 1: import sys"]

    def test_side_effect_import_is_allowed(self) -> None:
        assert BareImports.found("import tuned_common_path  # noqa: F401\n") == []

    def test_nested_import_is_found(self) -> None:
        src = "def f() -> None:\n    import json\n"
        assert BareImports.found(src) == ["line 2: import json"]
