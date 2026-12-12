"""Tests for tuned_common.pip_audit_report.PipAuditReport and its shell commands.

Offline: the pip and pip-audit JSON here is written by hand in the shape those tools
print. tests/test_audit_deps.sh and tests/test_audit_venv.sh run the whole audit against
PyPI; on 2026-12-12 the old heredocs and this module gave identical output on 64 inputs,
25 of them real `pip freeze --all` listings from venvs on a GB10 node.
"""

from io import StringIO
from json import dumps
from pathlib import Path

from pytest import mark, raises

from tuned_common.pip_audit_report import PipAuditReport
from tuned_common.shell_commands import ShellCommands


def _item(name: str, version: str, direct: bool = False, url: str = "") -> dict:
    """One entry of pip's install report."""
    return {
        "metadata": {"name": name, "version": version},
        "is_direct": direct,
        "download_info": {"url": url} if url else None,
    }


def test_from_install_report_skips_own_wheel_and_notes_local_ones() -> None:
    """Own wheel dropped (PEP 503 names), direct and file: ones noted, rest listed."""
    report = {
        "install": [
            _item("My_Pkg", "1.0+gb10", direct=True),
            _item("torch", "2.11.0+gb10", direct=True),
            _item("flashinfer", "0.7.6", url="file:///d/flashinfer.whl"),
            _item("Jinja2", "3.1.4", url="https://files/j.whl"),
        ]
    }
    assert PipAuditReport.from_install_report(
        report, "/dist/my.pkg-1.0-py3-none-any.whl"
    ) == (
        ["Jinja2==3.1.4"],
        [
            "not audited (direct URL, not on PyPI): torch==2.11.0+gb10",
            "not audited (local wheel, not on PyPI): flashinfer==0.7.6",
        ],
    )


def test_from_install_report_malformed_is_refused() -> None:
    """Not pip's report: a ValueError, not a KeyError traceback."""
    with raises(ValueError, match="not a pip install report"):
        PipAuditReport.from_install_report({"install": [{}]}, "w-1.whl")


def test_from_freeze_audits_local_versions_and_wheel_files_as_base() -> None:
    """+local versions and wheel URLs are audited as their release, with a note."""
    text = (
        "# comment\n"
        "torch==2.11.0+cpu\n"
        "foo @ file:///x/foo-1.2.3%2Bgb10-cp314-cp314-linux_aarch64.whl#sha256=ab\n"
        "baz @ git+https://github.com/x/baz@main\n"
        "Plain==1.0\n"
    )
    assert PipAuditReport.from_freeze(text) == (
        ["torch==2.11.0", "foo==1.2.3", "Plain==1.0"],
        [
            "audited as torch==2.11.0 (installed torch==2.11.0+cpu, a local version)",
            "audited as foo==1.2.3 (installed from "
            "foo-1.2.3+gb10-cp314-cp314-linux_aarch64.whl)",
            "not audited (not a pinned release or a wheel file): "
            "baz @ git+https://github.com/x/baz@main",
        ],
    )


def test_from_freeze_nothing_pinned_keeps_notes() -> None:
    """No requirements, but the unauditable lines are still reported."""
    assert PipAuditReport.from_freeze("x @ file:///a/b\n") == (
        [],
        ["not audited (not a pinned release or a wheel file): x @ file:///a/b"],
    )


def test_parse_allow_tab_separates_id_and_reason() -> None:
    """A tab works as the separator, as spaces do."""
    text = "GHSA-2\tbuild only\nGHSA-3 \t only in tests\n"
    assert PipAuditReport.parse_allow(text, "a.txt") == {
        "GHSA-2": "build only",
        "GHSA-3": "only in tests",
    }


def test_parse_allow_reads_ids_and_reasons() -> None:
    """Comments and blank lines ignored; the reason is the rest of the line."""
    text = "# header\n\nCVE-1  not reachable  # trailing\n"
    assert PipAuditReport.parse_allow(text, "a.txt") == {"CVE-1": "not reachable"}


@mark.parametrize("line", ["GHSA-2\n", "GHSA-2 \t \n"])
def test_parse_allow_id_without_reason_is_refused(line: str) -> None:
    """A reason is required."""
    with raises(ValueError, match="has no reason"):
        PipAuditReport.parse_allow(line, "a.txt")


_AUDIT = {
    "dependencies": [
        {
            "name": "jinja2",
            "version": "3.1.4",
            "vulns": [
                {"id": "GHSA-1", "aliases": ["CVE-1"], "fix_versions": ["3.1.5"]},
                {"id": "GHSA-1", "aliases": ["CVE-1"], "fix_versions": ["3.1.5"]},
                {"id": "GHSA-2", "fix_versions": ["3.1.5", "3.1.6"]},
            ],
        },
        {"name": "pip", "version": "24", "vulns": [{"id": "PYSEC-9"}]},
        {"name": "torch", "skip_reason": "not on PyPI"},
    ]
}


def test_verdict_fixable_advisory_fails_unfixable_warns() -> None:
    """VIOLATION for a fix not taken, WARNING with no fix, duplicates once."""
    lines, passed = PipAuditReport.verdict(_AUDIT, {})
    assert not passed
    assert lines == [
        "not audited (not on PyPI): torch==?",
        "audited 2 packages: jinja2==3.1.4 pip==24",
        "VIOLATION: jinja2==3.1.4 GHSA-1 fixed in: 3.1.5",
        "VIOLATION: jinja2==3.1.4 GHSA-2 fixed in: 3.1.5, 3.1.6",
        "WARNING: pip==24 PYSEC-9 fixed in: none",
        "RESULT: FAILED",
    ]


def test_verdict_accepted_by_alias_passes() -> None:
    """An advisory accepted by any of its ids passes, its reason printed."""
    lines, passed = PipAuditReport.verdict(
        _AUDIT, {"CVE-1": "not reachable", "GHSA-2": "build only"}
    )
    assert passed
    assert lines[2] == "ACCEPTED: jinja2==3.1.4 GHSA-1 fixed in: 3.1.5 (not reachable)"
    assert lines[-1] == "RESULT: no vulnerable package has a fix available"


def test_verdict_everything_skipped_fails_without_result() -> None:
    """Nothing audited is a failure, never a pass."""
    lines, passed = PipAuditReport.verdict(
        {"dependencies": [{"name": "t", "skip_reason": "s"}]}, {}
    )
    assert not passed
    assert lines[-1].startswith("ERROR: every dependency was skipped")


def _run(*argv: str) -> tuple[int, str, str]:
    """ShellCommands on in-memory streams: (rc, stdout, stderr)."""
    out, err = StringIO(), StringIO()
    rc = ShellCommands(StringIO(""), out, err).run(list(argv))
    return rc, out.getvalue(), err.getvalue()


def test_command_audit_report_reqs_marks_wheel_without_dependencies(
    tmp_path: Path,
) -> None:
    """Only the wheel itself: no output, and <report>.nodeps for the bash caller."""
    report = tmp_path / "report.json"
    report.write_text(dumps({"install": [_item("w", "1")]}))
    assert _run("audit-report-reqs", str(report), "/d/w-1-py3-none-any.whl") == (
        0,
        "",
        "",
    )
    assert (tmp_path / "report.json.nodeps").exists()


def test_command_audit_freeze_reqs_nothing_pinned_is_refused(tmp_path: Path) -> None:
    """Notes, then bash's ERROR line, rc 1, nothing on stdout."""
    freeze = tmp_path / "freeze.txt"
    freeze.write_text("x @ file:///a/b\n")
    assert _run("audit-freeze-reqs", str(freeze)) == (
        1,
        "",
        "not audited (not a pinned release or a wheel file): x @ file:///a/b\n"
        "ERROR: the venv lists no pinned packages; the audit has nothing to check.\n",
    )


def test_command_audit_verdict_prints_report_on_stdout(tmp_path: Path) -> None:
    """Every report line on stdout (one stream keeps the log in order), rc 1."""
    audit = tmp_path / "audit.json"
    audit.write_text(dumps(_AUDIT))
    rc, out, err = _run("audit-verdict", str(audit), str(tmp_path / "no-allow.txt"))
    assert (rc, err) == (1, "")
    assert out.endswith("RESULT: FAILED\n")


def test_command_audit_verdict_bad_allow_file_is_refused(tmp_path: Path) -> None:
    """An id with no reason stops the audit, reported on stdout as before."""
    audit, allow = tmp_path / "audit.json", tmp_path / "allow.txt"
    audit.write_text(dumps(_AUDIT))
    allow.write_text("GHSA-2\n")
    assert _run("audit-verdict", str(audit), str(allow)) == (
        1,
        f"ERROR: {allow}: 'GHSA-2' has no reason.\n",
        "",
    )


def test_command_audit_verdict_unreadable_json_is_refused(tmp_path: Path) -> None:
    """Not JSON: a one-line ERROR under the function's name, not a traceback."""
    audit = tmp_path / "audit.json"
    audit.write_text("{")
    rc, out, err = _run("audit-verdict", str(audit), str(tmp_path / "a.txt"))
    assert (rc, out) == (1, "")
    assert err.startswith("ERROR: _gpu_tuned_pip_audit_verdict: cannot read")
