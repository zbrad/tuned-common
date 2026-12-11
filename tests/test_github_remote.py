"""Unit tests for tuned_common.github_remote (GitHubRemote).

The public_url answers are what tuned-common.sh's gpu_tuned_public_repo_url printed for
the same input on a Linux node, 2026-12-11 (bash, tuned-common 368713a).
"""

import pytest

from tuned_common.github_remote import GitHubRemote

BASH_ANSWERS = [
    ("git@github.com:zbrad/vllm.git", "https://github.com/zbrad/vllm"),
    ("https://github.com/zbrad/vllm.git", "https://github.com/zbrad/vllm"),
    ("https://github.com/zbrad/vllm", "https://github.com/zbrad/vllm"),
    ("ssh://git@github.com/zbrad/vllm.git", "https://github.com/zbrad/vllm"),
    ("ssh://git@github.com:22/zbrad/vllm.git", "https://github.com/zbrad/vllm"),
    ("https://user:tok@github.com/zbrad/vllm.git", "https://github.com/zbrad/vllm"),
    ("http://github.com/zbrad/vllm", "http://github.com/zbrad/vllm"),
    ("git@gitlab.com:grp/proj.git", "https://gitlab.com/grp/proj"),
    ("/srv/git/up.git", "/srv/git/up"),
    ("", ""),
    (
        "https://github.com/vllm-project/vllm.git",
        "https://github.com/vllm-project/vllm",
    ),
]


@pytest.mark.parametrize("remote_url,want", BASH_ANSWERS)
def test_public_url_matches_bash(remote_url: str, want: str) -> None:
    assert GitHubRemote.public_url(remote_url) == want


@pytest.mark.parametrize(
    "remote_url",
    [
        "git@github.com:zbrad/vllm.git",
        "ssh://git@github.com:22/zbrad/vllm.git",
        "https://user:tok@github.com/zbrad/vllm.git",
    ],
)
def test_parse_github_forms(remote_url: str) -> None:
    remote = GitHubRemote.parse(remote_url)
    assert remote == GitHubRemote("zbrad", "vllm")
    assert remote is not None and remote.slug == "zbrad/vllm"
    assert remote.url == "https://github.com/zbrad/vllm"


@pytest.mark.parametrize(
    "remote_url",
    [
        "git@gitlab.com:grp/proj.git",
        "/srv/git/up.git",
        "",
        "http://github.com/zbrad/vllm",
        "https://github.com/zbrad",
        "https://github.com/zbrad/vllm/tree/main",
    ],
)
def test_parse_not_github_repo_none(remote_url: str) -> None:
    assert GitHubRemote.parse(remote_url) is None
