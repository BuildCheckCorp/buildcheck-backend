"""Storage connectivity and build composition rules."""

from __future__ import annotations

from typing import Any

from app.compat.base import BaseRule, BuildContext, Finding, ids

CATEGORY_NAMES = {
    "cpu": "процессор",
    "motherboard": "материнская плата",
    "ram": "оперативная память",
    "gpu": "видеокарта",
    "psu": "блок питания",
    "case": "корпус",
    "cooler": "кулер",
    "storage": "накопитель",
}


class StorageM2SlotsRule(BaseRule):
    code = "storage_m2_slots"
    description = "Число накопителей M.2 не должно превышать число слотов M.2 на плате"
    default_severity = "error"

    def check(self, ctx: BuildContext, params: dict[str, Any]) -> list[Finding]:
        mb = ctx.first("motherboard")
        drives = [s for s in ctx.all("storage") if str(s.get("interface", "")).startswith("M.2")]
        if not mb or not drives or mb.get("m2_slots") is None:
            return []
        count = sum(d.qty for d in drives)
        if count <= mb.get("m2_slots"):
            return []
        return [
            Finding(
                f"В сборке накопителей M.2: {count}, а слотов M.2 на плате {mb.title} — "
                f"{mb.get('m2_slots')}.",
                ids(*drives, mb),
            )
        ]


class StorageSataPortsRule(BaseRule):
    code = "storage_sata_ports"
    description = "Число SATA-накопителей не должно превышать число портов SATA на плате"
    default_severity = "error"

    def check(self, ctx: BuildContext, params: dict[str, Any]) -> list[Finding]:
        mb = ctx.first("motherboard")
        drives = [s for s in ctx.all("storage") if s.get("interface") == "SATA"]
        if not mb or not drives or mb.get("sata_ports") is None:
            return []
        count = sum(d.qty for d in drives)
        if count <= mb.get("sata_ports"):
            return []
        return [
            Finding(
                f"В сборке SATA-накопителей: {count}, а портов SATA на плате {mb.title} — "
                f"{mb.get('sata_ports')}.",
                ids(*drives, mb),
            )
        ]


class CategoryLimitRule(BaseRule):
    code = "category_limit"
    description = "В сборке может быть только одна деталь этих категорий"
    default_severity = "error"
    default_params = {"single_categories": ["cpu", "motherboard", "psu", "case", "cooler", "gpu"]}

    def check(self, ctx: BuildContext, params: dict[str, Any]) -> list[Finding]:
        findings = []
        for category in params.get("single_categories", []):
            parts = ctx.all(category)
            if sum(p.qty for p in parts) > 1:
                findings.append(
                    Finding(
                        "В сборке должна быть одна деталь категории "
                        f"«{CATEGORY_NAMES.get(category, category)}», "
                        f"а выбрано {sum(p.qty for p in parts)}.",
                        ids(*parts),
                    )
                )
        return findings


class IncompleteBuildRule(BaseRule):
    code = "incomplete_build"
    description = "В сборке должны быть все обязательные детали"
    default_severity = "warning"
    default_params = {"required_categories": ["cpu", "motherboard", "ram", "psu", "case", "storage"]}

    def check(self, ctx: BuildContext, params: dict[str, Any]) -> list[Finding]:
        missing = [c for c in params.get("required_categories", []) if not ctx.has(c)]
        if not missing or not ctx.parts:
            return []
        names = ", ".join(CATEGORY_NAMES.get(c, c) for c in missing)
        return [Finding(f"Сборка неполная, не хватает: {names}.", ())]
