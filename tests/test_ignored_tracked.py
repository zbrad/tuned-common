"""Tests for tools/ignored_tracked.py (the J6 fixer), on throwaway repos."""

from pathlib import Path
from subprocess import run

from pytest import CaptureFixture, MonkeyPatch, fixture

from ignored_tracked import ignored_tracked

J6 = ("ls-files", "-ci", "--exclude-per-directory=.gitignore")


class Repo:
    """A throwaway repo with tracked files that its own .gitignore rules match."""

    def __init__(self, path: Path) -> None:
        """git init <path> and commit the fixture files."""
        self.path = path
        path.mkdir(parents=True)
        self.git("init", "-q", "-b", "main")
        for rel, text in {
            ".gitignore": "*.log\n",
            "keep.txt": "k",
            "bench/run.log": "log",
            "pkg/qnn/.gitignore": "deps/\n",
            "pkg/qnn/deps/clog/clog.c": "c",
            "pkg/qnn/deps/clog/include/clog.h": "h",
            "rules_advisory/notes.log": "n",
        }.items():
            self.write(rel, text)
        self.git("add", "-f", "-A")
        self.git("commit", "-qm", "init")

    def git(self, *args: str) -> str:
        """Run git in the repo; stdout. Raises on failure."""
        return run(
            ["git", "-C", str(self.path), *args],
            capture_output=True,
            text=True,
            check=True,
        ).stdout

    def write(self, rel: str, text: str) -> None:
        """Write <text> to <rel>, creating parent directories."""
        dest = self.path / rel
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_text(text, encoding="utf-8")

    def tool(self, *args: str) -> int:
        """ignored_tracked.main on this repo; its exit code."""
        return ignored_tracked.main(["--repo", str(self.path), *args])

    def j6(self) -> list[str]:
        """The J6 list."""
        return self.git(*J6).split()


class TestIgnoredTracked:
    """The fixer's plan, its three actions and its refusals."""

    KEEP = ["--keep", "pkg/qnn/deps/clog/clog.c"]
    KEEP += ["--keep", "pkg/qnn/deps/clog/include/clog.h"]

    @fixture(autouse=True)
    def git_env(self, monkeypatch: MonkeyPatch) -> None:
        """A fixed identity and no global config (the machine's hook dispatcher)."""
        for name, value in {
            "GIT_AUTHOR_NAME": "t",
            "GIT_AUTHOR_EMAIL": "t@t",
            "GIT_COMMITTER_NAME": "t",
            "GIT_COMMITTER_EMAIL": "t@t",
            "GIT_CONFIG_GLOBAL": "/dev/null",
            "GIT_CONFIG_NOSYSTEM": "1",
        }.items():
            monkeypatch.setenv(name, value)

    @fixture
    def repo(self, tmp_path: Path) -> Repo:
        """A fresh fixture repo."""
        return Repo(tmp_path / "r")

    def test_dry_run_lists_by_rule_and_changes_nothing(
        self, repo: Repo, capsys: CaptureFixture[str]
    ) -> None:
        head = repo.git("rev-parse", "HEAD")
        assert repo.tool() == 1
        out = capsys.readouterr().out
        assert ".gitignore:1 *.log" in out and "pkg/qnn/.gitignore:1 deps/" in out
        assert "bench/run.log  -> ignored_tracked/bench/run.log" in out
        assert repo.git("rev-parse", "HEAD") == head
        assert repo.git("status", "--porcelain") == ""

    def test_clean_repo_exits_zero(self, tmp_path: Path) -> None:
        repo = Repo(tmp_path / "c")
        for rel in repo.j6():
            repo.git("rm", "-q", "--", rel)
        repo.git("commit", "-qm", "drop")
        assert repo.tool() == 0

    def test_apply_without_breaks_text_refuses(self, repo: Repo) -> None:
        assert repo.tool("--apply", *self.KEEP) == 2
        assert repo.git("status", "--porcelain") == ""

    def test_apply_moves_keeps_and_rehomes_in_one_commit(
        self, repo: Repo, tmp_path: Path
    ) -> None:
        breaks = tmp_path / "breaks.txt"
        breaks.write_text("Nothing reads bench/run.log.\n", encoding="utf-8")
        before = int(repo.git("rev-list", "--count", "HEAD"))
        assert repo.tool("--apply", "--breaks", str(breaks), *self.KEEP) == 0
        assert int(repo.git("rev-list", "--count", "HEAD")) == before + 1
        assert repo.j6() == [] and repo.git("status", "--porcelain") == ""
        assert (repo.path / "ignored_tracked/bench/run.log").read_text() == "log"
        assert not (repo.path / "bench").exists()
        assert (repo.path / "pkg/qnn/deps/clog/clog.c").is_file()
        qnn = (repo.path / "pkg/qnn/.gitignore").read_text().splitlines()
        assert qnn == ["deps/", "!/deps/"]
        assert (repo.path / "rules_advisory/notes.log").is_file()
        assert (
            (repo.path / "rules_advisory/.gitignore").read_text().endswith("!*\n!*/\n")
        )
        message = repo.git("log", "-1", "--format=%B")
        assert "  .gitignore:1 *.log\n    bench/run.log" in message
        assert "What this breaks:\nNothing reads bench/run.log." in message
        assert message.rstrip().endswith("Assisted-by: Claude")

    def test_keep_of_a_file_rule_negates_the_file(self, repo: Repo) -> None:
        assert repo.tool("--apply", "--unreviewed", "--keep", "bench/run.log") == 0
        assert (repo.path / ".gitignore").read_text() == "*.log\n"
        bench = (repo.path / "bench/.gitignore").read_text()
        assert bench.startswith("# Fork-owned") and bench.endswith("\n!/run.log\n")
        assert (repo.path / "bench/run.log").is_file() and repo.j6() == []
        assert "Not reviewed" in repo.git("log", "-1", "--format=%B")

    def test_keep_under_a_reincluded_directory_negates_the_file(
        self, tmp_path: Path
    ) -> None:
        # open-webui backend/.gitignore: the directory is re-included, its contents
        # are not, so the negation must name the file, not the directory.
        repo = Repo(tmp_path / "w")
        repo.write("backend/.gitignore", "!/data\n/data/*\n")
        repo.write("backend/data/readme.txt", "r")
        repo.git("add", "-f", "-A")
        repo.git("commit", "-qm", "data")
        keep = ["--keep", "backend/data/readme.txt", *self.KEEP]
        assert repo.tool("--apply", "--unreviewed", *keep) == 0
        lines = (repo.path / "backend/.gitignore").read_text().splitlines()
        assert lines[-1] == "!/data/readme.txt" and repo.j6() == []

    def test_keep_of_an_unlisted_file_refuses(self, repo: Repo) -> None:
        assert repo.tool("--keep", "keep.txt") == 2

    def test_uncommitted_changes_refuse(self, repo: Repo) -> None:
        repo.write("keep.txt", "edited")
        assert repo.tool("--apply", "--unreviewed", *self.KEEP) == 2
        assert repo.git("status", "--porcelain") == " M keep.txt\n"

    def test_existing_destination_refuses_before_moving(self, repo: Repo) -> None:
        repo.write("ignored_tracked/bench/run.log", "other")
        repo.git("add", "-f", "ignored_tracked/bench/run.log")
        repo.git("commit", "-qm", "dest")
        assert repo.tool("--apply", "--unreviewed", *self.KEEP) == 2
        assert (repo.path / "bench/run.log").is_file()

    def test_wrong_branch_refuses(self, repo: Repo) -> None:
        assert repo.tool("--branch", "tuned-builds") == 2

    def test_second_run_is_a_no_op(self, repo: Repo) -> None:
        assert repo.tool("--apply", "--unreviewed", *self.KEEP) == 0
        head = repo.git("rev-parse", "HEAD")
        assert repo.tool("--apply", "--unreviewed") == 0
        assert repo.git("rev-parse", "HEAD") == head
