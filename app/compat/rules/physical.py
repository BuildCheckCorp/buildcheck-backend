"""Form factor and clearance rules (what physically fits into the case)."""

from __future__ import annotations

from typing import Any

from app.compat.base import BaseRule, BuildContext, Finding, ids

MB_FORM_FACTOR_NAMES = {"E-ATX": "E-ATX", "ATX": "ATX", "mATX": "microATX", "Mini-ITX": "Mini-ITX"}


class MotherboardCaseFormFactorRule(BaseRule):
    code = "mb_case_form_factor"
    description = "Корпус должен поддерживать форм-фактор материнской платы"
    default_severity = "error"

    def check(self, ctx: BuildContext, params: dict[str, Any]) -> list[Finding]:
        mb, case = ctx.first("motherboard"), ctx.first("case")
        if not mb or not case:
            return []
        ff, supported = mb.get("form_factor"), case.get("supported_mb_form_factors")
        if not ff or not supported or ff in supported:
            return []
        names = ", ".join(MB_FORM_FACTOR_NAMES.get(s, s) for s in supported)
        return [
            Finding(
                f"Плата {mb.title} формата {MB_FORM_FACTOR_NAMES.get(ff, ff)} не встанет в корпус "
                f"{case.title} (поддерживает: {names}).",
                ids(mb, case),
            )
        ]


class GpuCaseLengthRule(BaseRule):
    code = "gpu_case_length"
    description = "Длина видеокарты не должна превышать допустимую для корпуса"
    default_severity = "error"
    # Extra millimetres to keep free between the card and the front of the case.
    default_params = {"clearance_mm": 0}

    def check(self, ctx: BuildContext, params: dict[str, Any]) -> list[Finding]:
        gpu, case = ctx.first("gpu"), ctx.first("case")
        if not gpu or not case:
            return []
        length, limit = gpu.get("length_mm"), case.get("max_gpu_length_mm")
        if not length or not limit or length + params.get("clearance_mm", 0) <= limit:
            return []
        return [
            Finding(
                f"Видеокарта {gpu.title} длиной {length} мм не поместится в корпус {case.title}: "
                f"допустимо до {limit} мм.",
                ids(gpu, case),
            )
        ]


class CoolerCaseHeightRule(BaseRule):
    code = "cooler_case_height"
    description = "Высота башенного кулера не должна превышать допустимую для корпуса"
    default_severity = "error"
    default_params = {"clearance_mm": 0}

    def check(self, ctx: BuildContext, params: dict[str, Any]) -> list[Finding]:
        cooler, case = ctx.first("cooler"), ctx.first("case")
        if not cooler or not case or cooler.get("type", "air") != "air":
            return []
        height, limit = cooler.get("height_mm"), case.get("max_cooler_height_mm")
        if not height or not limit or height + params.get("clearance_mm", 0) <= limit:
            return []
        return [
            Finding(
                f"Кулер {cooler.title} высотой {height} мм не поместится в корпус {case.title}: "
                f"допустимо до {limit} мм.",
                ids(cooler, case),
            )
        ]


class CoolerCaseRadiatorRule(BaseRule):
    code = "cooler_case_radiator"
    description = "Корпус должен иметь посадочное место под радиатор СЖО"
    default_severity = "error"

    def check(self, ctx: BuildContext, params: dict[str, Any]) -> list[Finding]:
        cooler, case = ctx.first("cooler"), ctx.first("case")
        if not cooler or not case or cooler.get("type") != "aio" or not cooler.get("radiator_mm"):
            return []
        supported = case.get("supported_radiators_mm") or []
        if cooler.get("radiator_mm") in supported:
            return []
        fits = ", ".join(f"{s} мм" for s in supported) if supported else "радиаторы не предусмотрены"
        return [
            Finding(
                f"Радиатор {cooler.get('radiator_mm')} мм системы {cooler.title} некуда установить "
                f"в корпусе {case.title} (поддерживает: {fits}).",
                ids(cooler, case),
            )
        ]


class PsuCaseFormFactorRule(BaseRule):
    code = "psu_case_form_factor"
    description = "Корпус должен поддерживать форм-фактор блока питания"
    default_severity = "error"

    def check(self, ctx: BuildContext, params: dict[str, Any]) -> list[Finding]:
        psu, case = ctx.first("psu"), ctx.first("case")
        if not psu or not case:
            return []
        ff, supported = psu.get("form_factor"), case.get("psu_form_factor")
        if isinstance(supported, str):
            supported = [supported]
        if not ff or not supported or ff in supported:
            return []
        return [
            Finding(
                f"Блок питания {psu.title} формата {ff} не подходит к корпусу {case.title} "
                f"(поддерживает: {', '.join(supported)}).",
                ids(psu, case),
            )
        ]
