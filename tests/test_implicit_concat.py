"""No accidental implicit string concatenation in python/, tools/ or tests/.

Python joins adjacent string literals silently, so a missing comma in an argument list
turns ("-1", "--format=%cd") into the single argument "-1--format=%cd". Two checks,
stdlib only (tokenize), so they run on every node without ruff:

- same line: two literals joined on one line, which is ruff's ISC001 rule;
- option piece: a literal joined to a following one that starts with "-", on any line.
  ISC001 misses this case, the usual one in a one-argument-per-line list.

Deliberate concatenation of long messages across lines is still allowed.
"""

import ast
import io
import tokenize
from pathlib import Path
from typing import Iterator, Optional

import pytest

ROOT = Path(__file__).resolve().parent.parent
SCANNED = sorted(
    [
        *(ROOT / "python").rglob("*.py"),
        *(ROOT / "tools").glob("*.py"),
        *(ROOT / "tests").glob("*.py"),
    ]
)
_SKIP = {tokenize.NL, tokenize.COMMENT}


class ImplicitConcat:
    """Finds adjacent string literals in Python source, with tokenize."""

    @staticmethod
    def _starts_string(tok: tokenize.TokenInfo) -> bool:
        return tok.type == tokenize.STRING or tok.type == tokenize.FSTRING_START

    @staticmethod
    def _ends_string(tok: tokenize.TokenInfo) -> bool:
        return tok.type == tokenize.STRING or tok.type == tokenize.FSTRING_END

    @staticmethod
    def _leading_text(tokens: list[tokenize.TokenInfo], i: int) -> str:
        """The literal text at the start of the string piece starting at tokens[i]."""
        tok = tokens[i]
        if tok.type == tokenize.STRING:
            try:
                value = ast.literal_eval(tok.string)
            except (ValueError, SyntaxError):
                return ""
            return value if isinstance(value, str) else ""
        nxt = tokens[i + 1] if i + 1 < len(tokens) else None
        return (
            nxt.string
            if nxt is not None and nxt.type == tokenize.FSTRING_MIDDLE
            else ""
        )

    @classmethod
    def findings(cls, source: str) -> Iterator[tuple[int, str]]:
        """(line, kind) for each suspicious join: kind is 'same line' or 'option piece'."""
        tokens = list(tokenize.generate_tokens(io.StringIO(source).readline))
        prev_end: Optional[tokenize.TokenInfo] = None
        depth = 0  # f-string nesting; literals inside {...} are not checked
        for i, tok in enumerate(tokens):
            if tok.type in _SKIP:
                continue
            if depth == 0 and prev_end is not None and cls._starts_string(tok):
                if prev_end.end[0] == tok.start[0]:
                    yield tok.start[0], "same line"
                elif cls._leading_text(tokens, i).startswith("-"):
                    yield tok.start[0], "option piece"
            if tok.type == tokenize.FSTRING_START:
                depth += 1
            elif tok.type == tokenize.FSTRING_END:
                depth -= 1
            if depth == 0:
                prev_end = tok if cls._ends_string(tok) else None


@pytest.mark.parametrize("path", SCANNED, ids=lambda p: str(p.relative_to(ROOT)))
def test_no_implicit_concat_in_source(path: Path) -> None:
    found = list(ImplicitConcat.findings(path.read_text(encoding="utf-8")))
    assert not found, f"{path.relative_to(ROOT)}: implicit concatenation at {found}"


@pytest.mark.parametrize(
    "source,expected",
    [
        ('x = ("-1" "--format=%cd")\n', [(1, "same line")]),
        (
            'x = [\n    "log",\n    "-1"\n    "--format=%cd",\n]\n',
            [(4, "option piece")],
        ),
        (
            'x = [\n    "log",\n    f"-n{n}"\n    f"--format={f}",\n]\n',
            [(4, "option piece")],
        ),
        ('x = ("a long message "\n     "continues here")\n', []),
        ('x = f"{a}" + "b"\n', []),
        ('x = ["log", "-1", "--format=%cd"]\n', []),
        ('x = f"{d["k"]}"\n', []),
    ],
)
def test_implicit_concat_detects_missing_comma(
    source: str, expected: list[tuple[int, str]]
) -> None:
    assert list(ImplicitConcat.findings(source)) == expected
