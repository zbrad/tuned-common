"""One models-suite case: a model, how to serve it, and the prompts it must answer.

Each repo keeps its own cases, one TOML file each (tuned/model_suite/<name>.toml);
the backend is the repo's (vllm or llama), given to the runner, not the file:

    tier = "small"                  # small | medium | large (required)
    model = "nvidia/NVIDIA-Nemotron-3-Nano-4B-BF16"
    # vllm: model is a Hugging Face id. llama: a GGUF file name (or an absolute
    # path), found by GgufLocator: in the hub cache of hf_repo if given, then the
    # runner's --model-path directories. Nothing is downloaded.
    hf_repo = "unsloth/NVIDIA-Nemotron-3-Nano-4B-GGUF"   # llama only, optional
    args = ["--max-model-len", "2048"]   # appended to the backend's serve command
    timeout_s = 3600                # the whole case, load included (default 3600)

    [env]                           # optional, added to the server's environment
    NAME = "value"

    [[prompts]]                     # one or more; see ModelSuitePrompt
    kind = "completion"
    text = "The capital of France is"
    expect = ["Paris"]

The name is the file's stem.
"""

from dataclasses import dataclass, field
from pathlib import Path
from tomllib import TOMLDecodeError, load
from typing import Any, Optional

from tuned_common.model_suite_prompt import ModelSuitePrompt

TIERS = ("small", "medium", "large")
KEYS = {"tier", "model", "hf_repo", "args", "timeout_s", "env", "prompts"}


@dataclass(frozen=True)
class ModelSuiteCase:
    """A model the suite serves and the prompts it must answer."""

    name: str
    tier: str
    model: str
    prompts: tuple[ModelSuitePrompt, ...]
    args: tuple[str, ...] = ()
    hf_repo: Optional[str] = None
    timeout_s: float = 3600.0
    env: dict[str, str] = field(default_factory=dict)

    def __post_init__(self) -> None:
        if self.tier not in TIERS:
            raise ValueError(f"{self.name}: tier {self.tier!r} is not one of {TIERS}")
        if not self.model:
            raise ValueError(f"{self.name}: no model")
        if not self.prompts:
            raise ValueError(f"{self.name}: no [[prompts]]")
        if self.timeout_s <= 0:
            raise ValueError(f"{self.name}: timeout_s must be > 0")

    @classmethod
    def load(cls, path: Path) -> "ModelSuiteCase":
        """The case in TOML file <path>; ValueError naming the file when it is wrong."""
        try:
            with open(path, "rb") as f:
                data: dict[str, Any] = load(f)
        except TOMLDecodeError as e:
            raise ValueError(f"{path}: {e}") from e
        unknown = set(data) - KEYS
        if unknown:
            raise ValueError(f"{path}: unknown keys {sorted(unknown)}")
        try:
            prompts = tuple(
                ModelSuitePrompt.from_table(t) for t in data.get("prompts", [])
            )
            return cls(
                name=path.stem,
                tier=data.get("tier", ""),
                model=data.get("model", ""),
                prompts=prompts,
                args=tuple(str(a) for a in data.get("args", [])),
                hf_repo=data.get("hf_repo"),
                timeout_s=float(data.get("timeout_s", 3600)),
                env={k: str(v) for k, v in data.get("env", {}).items()},
            )
        except (ValueError, TypeError) as e:
            raise ValueError(f"{path}: {e}") from e

    @classmethod
    def load_dir(cls, directory: Path) -> list["ModelSuiteCase"]:
        """Every *.toml case in <directory>, smallest tier first, then by name."""
        files = sorted(directory.glob("*.toml"))
        if not files:
            raise ValueError(f"no *.toml cases in {directory}")
        cases = [cls.load(f) for f in files]
        return sorted(cases, key=lambda c: (TIERS.index(c.tier), c.name))

    def within(self, tier: str) -> bool:
        """True when this case's tier is <tier> or smaller."""
        if tier not in TIERS:
            raise ValueError(f"tier {tier!r} is not one of {TIERS}")
        return TIERS.index(self.tier) <= TIERS.index(tier)
