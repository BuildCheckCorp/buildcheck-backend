"""Compatibility engine: runs every enabled rule against a build."""

from __future__ import annotations

from dataclasses import dataclass, field

from app.compat.base import BaseRule, BuildContext, Issue, Part, RuleConfig
from app.compat.rules import ALL_RULES


@dataclass(frozen=True)
class CompatReport:
    issues: list[Issue] = field(default_factory=list)

    @property
    def errors(self) -> list[Issue]:
        return [i for i in self.issues if i.severity == "error"]

    @property
    def warnings(self) -> list[Issue]:
        return [i for i in self.issues if i.severity == "warning"]

    @property
    def compatible(self) -> bool:
        return not self.errors

    def conflicting_component_ids(self) -> set[int]:
        """Components involved in at least one error."""
        return {cid for issue in self.errors for cid in issue.component_ids}

    def severity_by_component(self) -> dict[int, str]:
        """Worst severity per component (for marking parts in the UI)."""
        result: dict[int, str] = {}
        for issue in self.issues:
            for cid in issue.component_ids:
                if result.get(cid) != "error":
                    result[cid] = issue.severity
        return result


class CompatEngine:
    """Applies rules to a list of parts.

    `configs` maps a rule code to admin settings (enabled / severity / params);
    rules without a config run with their defaults.
    """

    def __init__(
        self,
        rules: list[BaseRule] | None = None,
        configs: dict[str, RuleConfig] | None = None,
    ) -> None:
        self.rules: list[BaseRule] = rules if rules is not None else [cls() for cls in ALL_RULES]
        self.configs: dict[str, RuleConfig] = configs or {}

    def effective_params(self, rule: BaseRule) -> dict:
        config = self.configs.get(rule.code)
        return {**rule.default_params, **(config.params if config else {})}

    def is_enabled(self, rule: BaseRule) -> bool:
        config = self.configs.get(rule.code)
        return config.enabled if config else True

    def check(self, parts: list[Part]) -> CompatReport:
        """Run all enabled rules and return the report (errors first)."""
        ctx = BuildContext(parts, {rule.code: self.effective_params(rule) for rule in self.rules})
        issues: list[Issue] = []
        for rule in self.rules:
            if not self.is_enabled(rule):
                continue
            config = self.configs.get(rule.code)
            severity = (config.severity if config and config.severity else None) or rule.default_severity
            for finding in rule.check(ctx, self.effective_params(rule)):
                issues.append(Issue(rule.code, severity, finding.message, finding.component_ids))
        issues.sort(key=lambda i: 0 if i.severity == "error" else 1)
        return CompatReport(issues)

    def is_compatible_with(self, parts: list[Part], candidate: Part) -> bool:
        """Would `candidate` cause an error if it replaced its category in the build?

        Used by recommendations. Multi-item categories (memory, storage) are
        replaced as a whole too, so the answer is "does this part fit the rest".
        """
        others = [p for p in parts if p.category != candidate.category]
        report = self.check([*others, candidate])
        return candidate.component_id not in report.conflicting_component_ids()
