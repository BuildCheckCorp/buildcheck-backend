"""Building blocks of the compatibility engine. Pure Python: no database access."""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from typing import Any, ClassVar, Literal

Severity = Literal["error", "warning"]


@dataclass(frozen=True)
class Part:
    """One line of a build: a component with its specs and quantity."""

    component_id: int
    category: str
    title: str
    specs: dict[str, Any]
    qty: int = 1

    def get(self, key: str, default: Any = None) -> Any:
        return self.specs.get(key, default)


@dataclass(frozen=True)
class Finding:
    """What a rule reports: a human-readable message and the parts involved."""

    message: str
    component_ids: tuple[int, ...] = ()


@dataclass(frozen=True)
class Issue:
    """A finding enriched by the engine with the rule code and effective severity."""

    code: str
    severity: Severity
    message: str
    component_ids: tuple[int, ...] = ()


@dataclass(frozen=True)
class RuleConfig:
    """Admin-controlled settings of one rule (a row of `compat_rules`)."""

    enabled: bool = True
    severity: Severity | None = None
    params: dict[str, Any] = field(default_factory=dict)


class BuildContext:
    """Read-only view of the build handed to every rule."""

    def __init__(self, parts: list[Part], params_by_code: dict[str, dict[str, Any]] | None = None) -> None:
        self.parts = list(parts)
        self._params_by_code = params_by_code or {}

    def all(self, category: str) -> list[Part]:
        return [p for p in self.parts if p.category == category]

    def first(self, category: str) -> Part | None:
        for p in self.parts:
            if p.category == category:
                return p
        return None

    def has(self, category: str) -> bool:
        return self.first(category) is not None

    def params_of(self, code: str) -> dict[str, Any]:
        """Effective parameters of another rule (used for shared values such as PSU load)."""
        return self._params_by_code.get(code, {})


class BaseRule(ABC):
    """A single compatibility check.

    Subclasses define the class attributes and implement `check`. A rule must
    return no findings when the parts or spec fields it needs are missing.
    """

    code: ClassVar[str]
    description: ClassVar[str]
    default_severity: ClassVar[Severity]
    default_params: ClassVar[dict[str, Any]] = {}

    @abstractmethod
    def check(self, ctx: BuildContext, params: dict[str, Any]) -> list[Finding]:
        """Inspect the build and return findings (empty list = no problem)."""


def ids(*parts: Part | None) -> tuple[int, ...]:
    """Component ids of the given parts, skipping absent ones, without duplicates."""
    seen: list[int] = []
    for p in parts:
        if p is not None and p.component_id not in seen:
            seen.append(p.component_id)
    return tuple(seen)
