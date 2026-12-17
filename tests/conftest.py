"""Pytest configuration: make tools/ and the python/ package importable, and git fixtures."""

from os import environ
from subprocess import run
from sys import path as sys_path
from pathlib import Path
from typing import Callable

from pytest import fixture

sys_path.insert(0, str(Path(__file__).resolve().parent.parent / "tools"))
sys_path.insert(0, str(Path(__file__).resolve().parent.parent / "python"))


class GitFixture:
    """Builds throwaway git repositories with commits at chosen committer dates."""

    @staticmethod
    def init(path: Path, bare: bool = False) -> Path:
        """git init <path> (bare when asked) and return it."""
        run(["git", "init", "-q", *(["--bare"] if bare else []), str(path)], check=True)
        return path

    @staticmethod
    def commit(path: Path, when: str) -> None:
        """An empty commit dated <when> (ISO 8601 with offset) for author and committer."""
        env = {**environ, "GIT_COMMITTER_DATE": when, "GIT_AUTHOR_DATE": when}
        run(
            [
                "git",
                "-C",
                str(path),
                "-c",
                "user.name=t",
                "-c",
                "user.email=t@e",
                "commit",
                "-q",
                "--allow-empty",
                "-m",
                "x",
            ],
            check=True,
            env=env,
        )


@fixture
def git_commit_at(tmp_path: Path) -> Callable[[str], Path]:
    """Makes tmp_path/repo with one commit dated <when> and returns its path."""

    def make(when: str) -> Path:
        repo = GitFixture.init(tmp_path / "repo")
        GitFixture.commit(repo, when)
        return repo

    return make
