"""CPU / motherboard / cooler platform rules."""

from __future__ import annotations

from typing import Any

from app.compat.base import BaseRule, BuildContext, Finding, ids


class CpuMotherboardSocketRule(BaseRule):
    code = "cpu_mb_socket"
    description = "Сокет процессора должен совпадать с сокетом материнской платы"
    default_severity = "error"

    def check(self, ctx: BuildContext, params: dict[str, Any]) -> list[Finding]:
        cpu, mb = ctx.first("cpu"), ctx.first("motherboard")
        if not cpu or not mb or not cpu.get("socket") or not mb.get("socket"):
            return []
        if cpu.get("socket") == mb.get("socket"):
            return []
        return [
            Finding(
                f"Процессор {cpu.title} рассчитан на сокет {cpu.get('socket')}, "
                f"а на плате {mb.title} сокет {mb.get('socket')}.",
                ids(cpu, mb),
            )
        ]


class CpuMotherboardMemoryTypeRule(BaseRule):
    code = "cpu_mb_mem_type"
    description = "Процессор должен поддерживать тип памяти материнской платы"
    default_severity = "error"

    def check(self, ctx: BuildContext, params: dict[str, Any]) -> list[Finding]:
        cpu, mb = ctx.first("cpu"), ctx.first("motherboard")
        if not cpu or not mb:
            return []
        supported, board_type = cpu.get("mem_type"), mb.get("mem_type")
        if not supported or not board_type or board_type in supported:
            return []
        return [
            Finding(
                f"Плата {mb.title} работает с памятью {board_type}, "
                f"а процессор {cpu.title} поддерживает только {', '.join(supported)}.",
                ids(cpu, mb),
            )
        ]


class CoolerCpuSocketRule(BaseRule):
    code = "cooler_cpu_socket"
    description = "Кулер должен иметь крепление под сокет процессора"
    default_severity = "error"

    def check(self, ctx: BuildContext, params: dict[str, Any]) -> list[Finding]:
        cpu, cooler = ctx.first("cpu"), ctx.first("cooler")
        if not cpu or not cooler:
            return []
        socket, supported = cpu.get("socket"), cooler.get("supported_sockets")
        if not socket or not supported or socket in supported:
            return []
        return [
            Finding(
                f"Кулер {cooler.title} не имеет крепления под сокет {socket} "
                f"(поддерживает: {', '.join(supported)}).",
                ids(cooler, cpu),
            )
        ]


class CoolerTdpRule(BaseRule):
    code = "cooler_tdp"
    description = "Кулер должен быть рассчитан на тепловыделение процессора"
    default_severity = "warning"

    def check(self, ctx: BuildContext, params: dict[str, Any]) -> list[Finding]:
        cpu, cooler = ctx.first("cpu"), ctx.first("cooler")
        if not cpu or not cooler:
            return []
        rating, tdp = cooler.get("tdp_rating"), cpu.get("tdp")
        if not rating or not tdp or rating >= tdp:
            return []
        return [
            Finding(
                f"Кулер {cooler.title} рассчитан на {rating} Вт, а тепловыделение "
                f"процессора {cpu.title} — {tdp} Вт: возможен перегрев под нагрузкой.",
                ids(cooler, cpu),
            )
        ]


class BiosUpdateRule(BaseRule):
    code = "bios_update"
    description = "Плате может потребоваться обновление BIOS для работы с процессором"
    default_severity = "warning"

    def check(self, ctx: BuildContext, params: dict[str, Any]) -> list[Finding]:
        cpu, mb = ctx.first("cpu"), ctx.first("motherboard")
        if not cpu or not mb or cpu.get("socket") != mb.get("socket"):
            return []
        generation = cpu.get("generation")
        if not generation or generation not in (mb.get("bios_update_for") or []):
            return []
        return [
            Finding(
                f"Плата {mb.title} выпущена раньше процессоров {generation}: "
                f"для {cpu.title} может понадобиться обновление BIOS.",
                ids(cpu, mb),
            )
        ]


class MissingCoolerRule(BaseRule):
    code = "missing_cooler"
    description = "Процессору без комплектного кулера нужен отдельный кулер"
    default_severity = "warning"

    def check(self, ctx: BuildContext, params: dict[str, Any]) -> list[Finding]:
        cpu = ctx.first("cpu")
        if not cpu or ctx.has("cooler") or cpu.get("cooler_included", False):
            return []
        return [
            Finding(
                f"Процессор {cpu.title} продаётся без кулера — добавьте кулер в сборку.",
                ids(cpu),
            )
        ]


class NoVideoOutputRule(BaseRule):
    code = "no_video_output"
    description = "В сборке должна быть видеокарта или процессор со встроенной графикой"
    default_severity = "error"

    def check(self, ctx: BuildContext, params: dict[str, Any]) -> list[Finding]:
        cpu = ctx.first("cpu")
        if not cpu or ctx.has("gpu") or cpu.get("igpu") is not False:
            return []
        return [
            Finding(
                f"У процессора {cpu.title} нет встроенной графики, а видеокарты в сборке нет — "
                "изображения не будет.",
                ids(cpu),
            )
        ]
