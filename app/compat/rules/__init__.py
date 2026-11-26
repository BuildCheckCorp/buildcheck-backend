"""Registry of compatibility rules.

To add a rule: write a `BaseRule` subclass and append it to `ALL_RULES`. The
seed loader creates its `compat_rules` row (so it shows up in the admin panel)
on the next start.
"""

from app.compat.base import BaseRule
from app.compat.rules.general import (
    CategoryLimitRule,
    IncompleteBuildRule,
    StorageM2SlotsRule,
    StorageSataPortsRule,
)
from app.compat.rules.memory import (
    RamCapacityRule,
    RamMotherboardTypeRule,
    RamSingleModuleRule,
    RamSlotsRule,
    RamSpeedRule,
)
from app.compat.rules.physical import (
    CoolerCaseHeightRule,
    CoolerCaseRadiatorRule,
    GpuCaseLengthRule,
    MotherboardCaseFormFactorRule,
    PsuCaseFormFactorRule,
)
from app.compat.rules.platform import (
    BiosUpdateRule,
    CoolerCpuSocketRule,
    CoolerTdpRule,
    CpuMotherboardMemoryTypeRule,
    CpuMotherboardSocketRule,
    MissingCoolerRule,
    NoVideoOutputRule,
)
from app.compat.rules.power import (
    GpuPowerConnectorRule,
    PsuHeadroomRule,
    PsuRecommendedRule,
    PsuWattageRule,
)

ALL_RULES: list[type[BaseRule]] = [
    # errors
    CpuMotherboardSocketRule,
    CpuMotherboardMemoryTypeRule,
    RamMotherboardTypeRule,
    RamSlotsRule,
    RamCapacityRule,
    MotherboardCaseFormFactorRule,
    GpuCaseLengthRule,
    CoolerCaseHeightRule,
    CoolerCaseRadiatorRule,
    CoolerCpuSocketRule,
    PsuCaseFormFactorRule,
    PsuWattageRule,
    StorageM2SlotsRule,
    StorageSataPortsRule,
    NoVideoOutputRule,
    CategoryLimitRule,
    # warnings
    PsuRecommendedRule,
    PsuHeadroomRule,
    CoolerTdpRule,
    BiosUpdateRule,
    RamSingleModuleRule,
    RamSpeedRule,
    GpuPowerConnectorRule,
    MissingCoolerRule,
    IncompleteBuildRule,
]

__all__ = ["ALL_RULES"]
