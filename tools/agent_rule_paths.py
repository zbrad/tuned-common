"""Agent rule-file paths: where coding agents load rule files by default (J5).

The one definition in tuned-common, used by tuned_compliance.py (J5) and
rule_file_scan.py. Upstream's copies in a fork are moved under rules_advisory/
(unmodified) or rules_local/ (changed locally), at the same relative path (under
rules_advisory/, CLAUDE.md, AGENTS.md and .claude/ are renamed: see
docs/ARCHITECTURE.md J5). dotfiles' quarantine_instructions.py keeps its own
copy of the pattern (it is standalone); tests/test_agent_rule_paths.py checks
that the two agree.

It also holds upstream's automation pattern (J7: .github/, CI configs and
.pre-commit-config.yaml, moved to advisory_github/) and the .upstream marker that
makes a repo without an `upstream` remote count as built from upstream code
(user, 2026-12-16). dotfiles keeps equal copies (AUTOMATION_RE, and
hook_dispatch.py's UPSTREAM_MARKER).

Standard library only and import-free of the rest of tools/: dotfiles'
fork_rule_warning.py loads this file by path and calls AgentRulePaths.load().
Until 2026-12-11 the pattern lived in agent_rule_paths.sh, which this module
parsed; the bash tools that sourced it are ported.
"""

from re import compile as re_compile
from pathlib import Path

RULE_RE = (
    r"(^|/)(CLAUDE|AGENTS|GEMINI)\.md$|(^|/)\.claude/|(^|/)\.agents/|(^|/)\.cursor/"
    r"|(^|/)\.cursorrules$|(^|/)\.windsurfrules$"
    r"|(^|/)\.github/copilot-instructions\.md$|(^|/)\.mcp\.json$"
)
AUTOMATION_RE = (
    r"(^|/)\.github/|(^|/)\.buildkite/|(^|/)\.circleci/|(^|/)\.gitlab-ci\.yml$"
    r"|(^|/)\.pre-commit-config\.ya?ml$"
)
HOMES = ("rules_advisory", "rules_local", "advisory_github")
# A tracked file at a repo's top level naming the upstream it is built from.
UPSTREAM_MARKER = ".upstream"


class AgentRulePaths:
    """Which repo paths hold agent rule files that coding agents load by default."""

    def __init__(
        self, rule_re: str, homes: tuple[str, ...], automation_re: str = AUTOMATION_RE
    ) -> None:
        """Set the rule-file and automation regexes and the quarantine homes."""
        self._rule = re_compile(rule_re)
        self._automation = re_compile(automation_re)
        self._homes = tuple(f"{home}/" for home in homes)

    @classmethod
    def load(cls) -> "AgentRulePaths":
        """The definition above (the name kept for dotfiles' fork_rule_warning.py)."""
        return cls(RULE_RE, HOMES)

    def is_loadable(self, path: str) -> bool:
        """Whether `path` (repo-relative, "/"-separated) is a rule file, not in a home."""
        return bool(self._rule.search(path)) and not path.startswith(self._homes)

    def is_automation(self, path: str) -> bool:
        """Whether `path` is upstream automation outside the homes (J7), and not an
        agent rule file, which J5 covers (.github/copilot-instructions.md)."""
        return (
            bool(self._automation.search(path))
            and not path.startswith(self._homes)
            and not self._rule.search(path)
        )

    @staticmethod
    def has_upstream_marker(top: Path) -> bool:
        """Whether the repo whose top level is `top` holds the .upstream marker."""
        return (top / UPSTREAM_MARKER).exists() or (top / UPSTREAM_MARKER).is_symlink()
