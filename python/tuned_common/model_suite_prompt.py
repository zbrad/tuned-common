"""One prompt of a models-suite case and the answer it expects.

A prompt is sent greedy (temperature 0) over the OpenAI-compatible API that vllm
and llama-server both serve: kind "completion" to /v1/completions with the text as
the prompt, kind "chat" to /v1/chat/completions as one user message (so the model's
chat template is exercised). It passes when the reply contains one of the expected
strings, compared case-insensitively. <extra> is merged into the request body, for
backend or model settings such as chat_template_kwargs.
"""

from dataclasses import dataclass, field
from typing import Any

KINDS = ("completion", "chat")


@dataclass(frozen=True)
class ModelSuitePrompt:
    """A greedy request and the strings, any one of which its reply must contain."""

    kind: str
    text: str
    expect: tuple[str, ...]
    max_tokens: int = 32
    extra: dict[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        if self.kind not in KINDS:
            raise ValueError(f"prompt kind {self.kind!r} is not one of {KINDS}")
        if not self.text:
            raise ValueError("prompt text is empty")
        if not self.expect or not all(self.expect):
            raise ValueError(f"prompt {self.text!r} expects nothing (expect = [...])")
        if self.max_tokens <= 0:
            raise ValueError(f"max_tokens must be > 0, not {self.max_tokens}")

    @classmethod
    def from_table(cls, table: dict[str, Any]) -> "ModelSuitePrompt":
        """A prompt from one [[prompts]] table of a case file."""
        unknown = set(table) - {"kind", "text", "expect", "max_tokens", "extra"}
        if unknown:
            raise ValueError(f"unknown prompt keys: {sorted(unknown)}")
        expect = table.get("expect", ())
        if isinstance(expect, str):
            expect = (expect,)
        return cls(
            kind=table.get("kind", ""),
            text=table.get("text", ""),
            expect=tuple(expect),
            max_tokens=table.get("max_tokens", 32),
            extra=dict(table.get("extra", {})),
        )

    def path(self) -> str:
        """The API path this prompt is sent to."""
        return "/v1/chat/completions" if self.kind == "chat" else "/v1/completions"

    def body(self, model: str) -> dict[str, Any]:
        """The request body for served model name <model>."""
        body: dict[str, Any] = {
            "model": model,
            "max_tokens": self.max_tokens,
            "temperature": 0,
        }
        if self.kind == "chat":
            body["messages"] = [{"role": "user", "content": self.text}]
        else:
            body["prompt"] = self.text
        return {**body, **self.extra}

    @staticmethod
    def reply_text(kind: str, reply: dict[str, Any]) -> str:
        """The generated text of an API reply; empty when it has none."""
        choices = reply.get("choices") or [{}]
        first = choices[0]
        if kind == "chat":
            return (first.get("message") or {}).get("content") or ""
        return first.get("text") or ""

    def passes(self, text: str) -> bool:
        """True when <text> contains one of the expected strings, any case."""
        low = text.lower()
        return any(e.lower() in low for e in self.expect)
