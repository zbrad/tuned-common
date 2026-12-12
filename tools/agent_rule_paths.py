"""Agent rule-file paths: where coding agents load rule files by default (J5).

The one definition in tuned-common, used by tuned_compliance.py (J5) and
rule_file_scan.py. Upstream's copies in a fork are moved under rules_advisory/
(unmodified) or rules_local/ (changed locally), at the same relative path (under
rules_advisory/, CLAUDE.md, AGENTS.md and .claude/ are renamed: see
docs/ARCHITECTURE.md J5). dotfiles' quarantine_instructions.py keeps its own
copy of the pattern (it is standalone); tests/test_agent_rule_paths.py checks
that the two agree.

Standard library only and import-free of the rest of tools/: dotfiles'
fork_rule_warning.py loads this file by path and calls AgentRulePaths.load().
Until 2026-12-11 the pattern lived in agent_rule_paths.sh, which this module
parsed; the bash tools that sourced it are ported.
"""

import re

RULE_RE = (
    r"(^|/)(CLAUDE|AGENTS|GEMINI)\.md$|(^|/)\.claude/|(^|/)\.agents/|(^|/)\.cursor/"
    r"|(^|/)\.cursorrules$|(^|/)\.windsurfrules$"
    r"|(^|/)\.github/copilot-instructions\.md$|(^|/)\.mcp\.json$"
)
HOMES = ("rules_advisory", "rules_local")


class AgentRulePaths:
    """Which repo paths hold agent rule files that coding agents load by default."""

    def __init__(self, rule_re: str, homes: tuple[str, ...]) -> None:
        """Set the path regex and the quarantine homes (rules_advisory, rules_local)."""
        self._rule = re.compile(rule_re)
        self._homes = tuple(f"{home}/" for home in homes)

    @classmethod
    def load(cls) -> "AgentRulePaths":
        """The definition above (the name kept for dotfiles' fork_rule_warning.py)."""
        return cls(RULE_RE, HOMES)

    def is_loadable(self, path: str) -> bool:
        """Whether `path` (repo-relative, "/"-separated) is a rule file, not in a home."""
        return bool(self._rule.search(path)) and not path.startswith(self._homes)
