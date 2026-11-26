"""Power supply rules."""

from __future__ import annotations

import re
from typing import Any

from app.compat.base import BaseRule, BuildContext, Finding, ids

PSU_LOAD_DEFAULTS = {"base_load_w": 75, "cpu_tdp_factor": 1.3}


def estimate_load(ctx: BuildContext) -> int | None:
    """Estimated peak consumption of the build, W. None when there is no CPU.

    CPU peak power (PPT/PL2, or TDP x factor when unknown) + GPU board power +
    a fixed allowance for the board, memory, drives and fans. The allowance and
    the factor are parameters of the `psu_wattage` rule.
    """
    cpu, gpu = ctx.first("cpu"), ctx.first("gpu")
    if not cpu or not cpu.get("tdp"):
        return None
    params = {**PSU_LOAD_DEFAULTS, **ctx.params_of("psu_wattage")}
    cpu_power = cpu.get("max_power") or round(cpu.get("tdp") * float(params["cpu_tdp_factor"]))
    gpu_power = (gpu.get("tdp") or 0) if gpu else 0
    return int(cpu_power + gpu_power + int(params["base_load_w"]))


class PsuWattageRule(BaseRule):
    code = "psu_wattage"
    description = "Мощность блока питания должна покрывать расчётное потребление сборки"
    default_severity = "error"
    default_params = dict(PSU_LOAD_DEFAULTS)

    def check(self, ctx: BuildContext, params: dict[str, Any]) -> list[Finding]:
        psu = ctx.first("psu")
        load = estimate_load(ctx)
        if not psu or load is None or not psu.get("wattage") or psu.get("wattage") >= load:
            return []
        return [
            Finding(
                f"Блок питания {psu.title} на {psu.get('wattage')} Вт не потянет сборку: "
                f"расчётное потребление — около {load} Вт.",
                ids(psu, ctx.first("cpu"), ctx.first("gpu")),
            )
        ]


class PsuRecommendedRule(BaseRule):
    code = "psu_recommended"
    description = "Мощность блока питания ниже рекомендованной производителем видеокарты"
    default_severity = "warning"

    def check(self, ctx: BuildContext, params: dict[str, Any]) -> list[Finding]:
        psu, gpu = ctx.first("psu"), ctx.first("gpu")
        if not psu or not gpu or not psu.get("wattage") or not gpu.get("recommended_psu"):
            return []
        load = estimate_load(ctx)
        if load is not None and psu.get("wattage") < load:
            return []  # already reported as an error by psu_wattage
        if psu.get("wattage") >= gpu.get("recommended_psu"):
            return []
        return [
            Finding(
                f"Для видеокарты {gpu.title} производитель рекомендует блок питания от "
                f"{gpu.get('recommended_psu')} Вт, а в сборке {psu.title} на {psu.get('wattage')} Вт.",
                ids(psu, gpu),
            )
        ]


class PsuHeadroomRule(BaseRule):
    code = "psu_headroom"
    description = "У блока питания должен оставаться запас мощности"
    default_severity = "warning"
    default_params = {"max_load_percent": 80}

    def check(self, ctx: BuildContext, params: dict[str, Any]) -> list[Finding]:
        psu, gpu = ctx.first("psu"), ctx.first("gpu")
        load = estimate_load(ctx)
        if not psu or load is None or not psu.get("wattage"):
            return []
        wattage = psu.get("wattage")
        if wattage < load:
            return []  # psu_wattage
        if gpu and gpu.get("recommended_psu") and wattage < gpu.get("recommended_psu"):
            return []  # psu_recommended
        percent = load * 100 / wattage
        if percent <= float(params.get("max_load_percent", 80)):
            return []
        return [
            Finding(
                f"Блок питания {psu.title} будет загружен примерно на {percent:.0f}% "
                f"({load} из {wattage} Вт) — запаса мощности почти нет.",
                ids(psu),
            )
        ]


def required_8pin(connector: str) -> int:
    """Number of 8-pin PCIe plugs in a connector description ('2x 8-pin' -> 2)."""
    if "8-pin" not in connector:
        return 0
    match = re.search(r"(\d+)\s*x\s*8-pin", connector)
    return int(match.group(1)) if match else 1


class GpuPowerConnectorRule(BaseRule):
    code = "gpu_power_connector"
    description = "У блока питания должны быть разъёмы, нужные видеокарте"
    default_severity = "warning"

    def check(self, ctx: BuildContext, params: dict[str, Any]) -> list[Finding]:
        psu, gpu = ctx.first("psu"), ctx.first("gpu")
        if not psu or not gpu or not gpu.get("power_connector"):
            return []
        connector = str(gpu.get("power_connector"))
        if "12V" in connector:
            if psu.get("has_12v_2x6") is False:
                return [
                    Finding(
                        f"Видеокарте {gpu.title} нужен разъём {connector}, а у блока питания {psu.title} "
                        "такого кабеля нет — придётся использовать переходник.",
                        ids(gpu, psu),
                    )
                ]
            return []
        need, have = required_8pin(connector), psu.get("pcie_8pin")
        if need and have is not None and have < need:
            return [
                Finding(
                    f"Видеокарте {gpu.title} нужно разъёмов PCIe 8-pin: {need}, "
                    f"а у блока питания {psu.title} их {have}.",
                    ids(gpu, psu),
                )
            ]
        return []
