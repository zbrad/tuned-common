"""Find a llama case's GGUF file on this machine, as llama.cpp's llmsrv.sh does.

A case names the file, not where it is, since that differs per machine. find() takes
an absolute (or ~) path as it is; a bare file name is looked for first in the
Hugging Face hub cache when the case gives its repo (<hub>/models--<org>--<name>/
snapshots/<rev>/[<dir>/]<file>, newest snapshot first), then directly in each
search directory, in order. Nothing is downloaded.

The hub cache is HF_HUB_CACHE, else ${HF_HOME:-~/.cache/huggingface}/hub.
"""

from os import environ
from os.path import expanduser
from pathlib import Path
from typing import Optional


class GgufLocator:
    """Looks a GGUF file name up in the hub cache and a list of directories."""

    def __init__(self, dirs: list[Path], hub: Optional[Path] = None) -> None:
        self.dirs = [Path(expanduser(str(d))) for d in dirs]
        self.hub = hub if hub is not None else GgufLocator.default_hub()

    @staticmethod
    def default_hub() -> Path:
        """HF_HUB_CACHE, else ${HF_HOME:-~/.cache/huggingface}/hub."""
        if environ.get("HF_HUB_CACHE"):
            return Path(environ["HF_HUB_CACHE"])
        home = environ.get("HF_HOME") or expanduser("~/.cache/huggingface")
        return Path(home) / "hub"

    def find(
        self, name: str, hf_repo: Optional[str] = None
    ) -> tuple[Optional[Path], list[str]]:
        """The file <name> refers to (None when not found) and every place tried."""
        if name.startswith(("/", "~")):
            path = Path(expanduser(name))
            return (path if path.is_file() else None), [str(path)]
        if "/" in name:
            raise ValueError(f"model {name!r}: give a file name or an absolute path")
        tried: list[str] = []
        if hf_repo:
            org_name = hf_repo.replace("/", "--")
            snapshots = self.hub / f"models--{org_name}" / "snapshots"
            tried.append(f"{snapshots}/*/[*/]{name}")
            revs = sorted(
                (p for p in snapshots.glob("*") if p.is_dir()),
                key=lambda p: p.stat().st_mtime,
                reverse=True,
            )
            for rev in revs:
                for path in (rev / name, *sorted(rev.glob(f"*/{name}"))):
                    if path.is_file():
                        return path, tried
        for d in self.dirs:
            path = d / name
            tried.append(str(path))
            if path.is_file():
                return path, tried
        return None, tried
