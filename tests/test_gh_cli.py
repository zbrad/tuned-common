"""Unit tests for tuned_common.gh_cli (GhCli), with gh replaced (no network)."""

from json import loads
from subprocess import CompletedProcess
from typing import Optional

from tuned_common.gh_cli import GhCli


class RecordingGh(GhCli):
    """GhCli that records each argv and stdin and answers from a fixed reply."""

    def __init__(self, stdout: str = "", returncode: int = 0) -> None:
        self.calls: list[tuple[list[str], Optional[str]]] = []
        self._stdout = stdout
        self._returncode = returncode

    def _run(self, argv: list[str], stdin: Optional[str]) -> CompletedProcess[str]:
        self.calls.append((argv, stdin))
        return CompletedProcess(["gh", *argv], self._returncode, self._stdout, "err")


def test_gh_output_args_then_long_options() -> None:
    gh = RecordingGh("v1\nv2\n")
    assert gh.output("release", "list", repo="zbrad/vllm", limit=200) == "v1\nv2"
    assert gh.calls == [(["release", "list", "--repo=zbrad/vllm", "--limit=200"], None)]


def test_gh_output_none_on_failure() -> None:
    assert RecordingGh("partial", returncode=1).output("auth", "status") is None


def test_gh_api_get_with_jq() -> None:
    gh = RecordingGh("current\n")
    assert gh.api("repos/zbrad/vllm", jq=".default_branch") == "current"
    assert gh.calls == [(["api", "repos/zbrad/vllm", "--jq=.default_branch"], None)]


def test_gh_api_payload_sent_on_stdin() -> None:
    gh = RecordingGh("{}")
    body = {"enforce_admins": True, "restrictions": None}
    gh.api("repos/o/r/branches/current/protection", method="PUT", payload=body)
    argv, stdin = gh.calls[0]
    assert argv == [
        "api",
        "repos/o/r/branches/current/protection",
        "--method",
        "PUT",
        "--input",
        "-",
    ]
    assert stdin is not None and loads(stdin) == body


def test_gh_lines_empty_on_failure_or_no_output() -> None:
    assert RecordingGh("a\nb\n").lines("repo", "list") == ["a", "b"]
    assert RecordingGh("", returncode=0).lines("repo", "list") == []
    assert RecordingGh("x", returncode=1).lines("repo", "list") == []


def test_gh_authenticated_follows_auth_status_exit() -> None:
    assert RecordingGh().authenticated()
    assert not RecordingGh(returncode=1).authenticated()
    gh = RecordingGh()
    gh.authenticated()
    assert gh.calls == [(["auth", "status"], None)]


def test_gh_reply_exit_code_and_both_streams() -> None:
    gh = RecordingGh("out\n", returncode=3)
    assert gh.reply("repo", "sync", "o/r", branch="m") == (3, "out\nerr")
    assert gh.calls == [(["repo", "sync", "o/r", "--branch=m"], None)]
