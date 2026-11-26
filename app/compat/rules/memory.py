"""Memory rules."""

from __future__ import annotations

from typing import Any

from app.compat.base import BaseRule, BuildContext, Finding, ids


class RamMotherboardTypeRule(BaseRule):
    code = "ram_mb_type"
    description = "Тип оперативной памяти должен совпадать с типом, который поддерживает плата"
    default_severity = "error"

    def check(self, ctx: BuildContext, params: dict[str, Any]) -> list[Finding]:
        mb = ctx.first("motherboard")
        if not mb or not mb.get("mem_type"):
            return []
        findings = []
        for ram in ctx.all("ram"):
            if ram.get("type") and ram.get("type") != mb.get("mem_type"):
                findings.append(
                    Finding(
                        f"Память {ram.title} — {ram.get('type')}, а плата {mb.title} "
                        f"принимает только {mb.get('mem_type')}.",
                        ids(ram, mb),
                    )
                )
        return findings


class RamSlotsRule(BaseRule):
    code = "ram_slots"
    description = "Число модулей памяти не должно превышать число слотов на плате"
    default_severity = "error"

    def check(self, ctx: BuildContext, params: dict[str, Any]) -> list[Finding]:
        mb, rams = ctx.first("motherboard"), ctx.all("ram")
        if not mb or not rams or not mb.get("mem_slots"):
            return []
        modules = sum((r.get("modules") or 0) * r.qty for r in rams)
        if modules <= mb.get("mem_slots"):
            return []
        return [
            Finding(
                f"В сборке {modules} модулей памяти, а на плате {mb.title} слотов — {mb.get('mem_slots')}.",
                ids(*rams, mb),
            )
        ]


class RamCapacityRule(BaseRule):
    code = "ram_capacity"
    description = "Суммарный объём памяти не должен превышать максимум платы"
    default_severity = "error"

    def check(self, ctx: BuildContext, params: dict[str, Any]) -> list[Finding]:
        mb, rams = ctx.first("motherboard"), ctx.all("ram")
        if not mb or not rams or not mb.get("max_mem"):
            return []
        total = sum((r.get("capacity") or 0) * r.qty for r in rams)
        if total <= mb.get("max_mem"):
            return []
        return [
            Finding(
                f"Суммарный объём памяти {total} ГБ превышает максимум платы "
                f"{mb.title} — {mb.get('max_mem')} ГБ.",
                ids(*rams, mb),
            )
        ]


class RamSingleModuleRule(BaseRule):
    code = "ram_single_module"
    description = "Один модуль памяти работает в одноканальном режиме"
    default_severity = "warning"

    def check(self, ctx: BuildContext, params: dict[str, Any]) -> list[Finding]:
        mb, rams = ctx.first("motherboard"), ctx.all("ram")
        if not rams:
            return []
        modules = sum((r.get("modules") or 0) * r.qty for r in rams)
        if modules != 1 or (mb and (mb.get("mem_slots") or 2) < 2):
            return []
        return [
            Finding(
                "В сборке один модуль памяти: он будет работать в одноканальном режиме, "
                "это снижает производительность. Лучше взять комплект из двух модулей.",
                ids(*rams),
            )
        ]


class RamSpeedRule(BaseRule):
    code = "ram_speed"
    description = "Частота памяти не должна превышать максимум, поддерживаемый платой"
    default_severity = "warning"

    def check(self, ctx: BuildContext, params: dict[str, Any]) -> list[Finding]:
        mb = ctx.first("motherboard")
        if not mb or not mb.get("max_mem_speed"):
            return []
        findings = []
        for ram in ctx.all("ram"):
            if ram.get("type") != mb.get("mem_type") or not ram.get("speed"):
                continue
            if ram.get("speed") > mb.get("max_mem_speed"):
                findings.append(
                    Finding(
                        f"Память {ram.title} рассчитана на {ram.get('speed')} МГц, а плата {mb.title} "
                        f"поддерживает до {mb.get('max_mem_speed')} МГц — "
                        "память заработает на меньшей частоте.",
                        ids(ram, mb),
                    )
                )
        return findings
