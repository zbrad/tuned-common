"""Agent rule-file paths for Python tools, read from agent_rule_paths.sh.

agent_rule_paths.sh stays the single definition: bash tools source it, and
this module parses its two settings instead of keeping a second copy, so the
two cannot drift. See docs/ARCHITECTURE.md J5.
"""

import re
from pathlib import Path

DEFAULT_SOURCE = Path(__file__).resolve().parent / "agent_rule_paths.sh"


class AgentRulePaths:
    """Which repo paths hold agent rule files that coding agents load by default."""

    def __init__(self, rule_re: str, homes: list[str]) -> None:
        """Set the path regex and the quarantine homes (rules_advisory, rules_local)."""
        self._rule = re.compile(rule_re)
        self._homes = tuple(f"{home}/" for home in homes)

    @classmethod
    def load(cls, source: Path = DEFAULT_SOURCE) -> "AgentRulePaths":
        """Parse GPU_TUNED_AGENT_RULE_RE and GPU_TUNED_AGENT_RULE_HOMES from `source`."""
        text = source.read_text(encoding="utf-8")
        values = dict(re.findall(r"^(GPU_TUNED_AGENT_RULE_\w+)='([^']*)'$", text, re.M))
        try:
            rule_re = values["GPU_TUNED_AGENT_RULE_RE"]
            homes = values["GPU_TUNED_AGENT_RULE_HOMES"].split()
        except KeyError as missing:
            raise ValueError(f"{source}: no {missing} assignment") from None
        return cls(rule_re, homes)

    def is_loadable(self, path: str) -> bool:
        """True if `path` (repo-relative, "/"-separated) is a rule file outside the homes."""
        return bool(self._rule.search(path)) and not path.startswith(self._homes)
