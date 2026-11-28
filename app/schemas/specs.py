"""Typed characteristics (`components.specs`) for every category.

The JSONB column stores exactly what these models dump. Required fields are the
ones the compatibility engine cannot work without; optional fields refine checks
and are skipped by the rules when missing.
"""

from __future__ import annotations

from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

MemType = Literal["DDR4", "DDR5"]
MbFormFactor = Literal["E-ATX", "ATX", "mATX", "Mini-ITX"]
PsuFormFactor = Literal["ATX", "SFX", "SFX-L"]
StorageInterface = Literal["M.2 NVMe", "M.2 SATA", "SATA"]
CoolerType = Literal["air", "aio"]

PositiveInt = Annotated[int, Field(gt=0)]


class _Specs(BaseModel):
    model_config = ConfigDict(extra="forbid")


class CpuSpecs(_Specs):
    socket: str
    tdp: PositiveInt = Field(description="Rated TDP, W")
    mem_type: list[MemType] = Field(min_length=1, description="Supported memory generations")
    cores: PositiveInt | None = None
    threads: PositiveInt | None = None
    max_power: PositiveInt | None = Field(None, description="Peak package power (PPT / PL2), W")
    igpu: bool = Field(False, description="Has integrated graphics")
    generation: str | None = Field(None, description="Family used for BIOS support checks, e.g. 'Ryzen 9000'")
    cooler_included: bool = False

    @field_validator("mem_type", mode="before")
    @classmethod
    def _one_or_many(cls, v: Any) -> Any:
        return [v] if isinstance(v, str) else v


class MotherboardSpecs(_Specs):
    socket: str
    form_factor: MbFormFactor
    mem_type: MemType
    mem_slots: PositiveInt
    max_mem: PositiveInt = Field(description="Maximum total memory, GB")
    chipset: str | None = None
    m2_slots: int | None = Field(None, ge=0)
    sata_ports: int | None = Field(None, ge=0)
    max_mem_speed: PositiveInt | None = Field(None, description="Highest supported memory speed, MHz")
    bios_update_for: list[str] = Field(
        default_factory=list,
        description="CPU generations that work only after a BIOS update on early board revisions",
    )


class RamSpecs(_Specs):
    type: MemType
    modules: PositiveInt = Field(description="Sticks in the kit")
    capacity: PositiveInt = Field(description="Total kit capacity, GB")
    speed: PositiveInt | None = Field(None, description="MHz")
    height_mm: PositiveInt | None = None


class GpuSpecs(_Specs):
    length_mm: PositiveInt
    tdp: PositiveInt = Field(description="Typical board power, W")
    recommended_psu: PositiveInt = Field(description="PSU wattage recommended by the vendor, W")
    slots: float | None = Field(None, gt=0, description="Thickness in expansion slots")
    power_connector: str | None = Field(None, description="e.g. '12V-2x6', '2x 8-pin', 'none'")
    vram_gb: PositiveInt | None = None


class PsuSpecs(_Specs):
    wattage: PositiveInt
    form_factor: PsuFormFactor
    efficiency: str | None = Field(None, description="80 PLUS level")
    pcie_8pin: int | None = Field(None, ge=0, description="Number of 6+2-pin PCIe connectors")
    has_12v_2x6: bool | None = Field(None, description="Native 12V-2x6 / 12VHPWR cable")
    modular: bool | None = None


class CaseSpecs(_Specs):
    supported_mb_form_factors: list[MbFormFactor] = Field(min_length=1)
    max_gpu_length_mm: PositiveInt
    max_cooler_height_mm: PositiveInt
    psu_form_factor: list[PsuFormFactor] = Field(min_length=1, description="PSU sizes that fit")
    supported_radiators_mm: list[int] = Field(default_factory=list, description="AIO radiator sizes that fit")
    drive_bays_25: int | None = Field(None, ge=0)
    psu_included: bool = False

    @field_validator("psu_form_factor", mode="before")
    @classmethod
    def _one_or_many(cls, v: Any) -> Any:
        return [v] if isinstance(v, str) else v


class CoolerSpecs(_Specs):
    supported_sockets: list[str] = Field(min_length=1)
    # Required for tower coolers (checked against the case); for an AIO it is the pump
    # block height, which stores often do not publish and no rule uses.
    height_mm: PositiveInt | None = Field(None, description="Tower height; for AIO - pump block height")
    type: CoolerType = "air"
    tdp_rating: PositiveInt | None = Field(None, description="Heat the cooler is rated to dissipate, W")
    radiator_mm: PositiveInt | None = Field(None, description="AIO radiator size: 120/240/280/360/420")

    @model_validator(mode="after")
    def _tower_has_height(self) -> CoolerSpecs:
        if self.type == "air" and self.height_mm is None:
            raise ValueError("height_mm is required for an air cooler")
        if self.type == "aio" and self.radiator_mm is None:
            raise ValueError("radiator_mm is required for an AIO")
        return self


class StorageSpecs(_Specs):
    interface: StorageInterface
    capacity_gb: PositiveInt | None = None
    form_factor: str | None = Field(None, description="e.g. 'M.2 2280', '2.5\"', '3.5\"'")


SPECS_BY_CATEGORY: dict[str, type[_Specs]] = {
    "cpu": CpuSpecs,
    "motherboard": MotherboardSpecs,
    "ram": RamSpecs,
    "gpu": GpuSpecs,
    "psu": PsuSpecs,
    "case": CaseSpecs,
    "cooler": CoolerSpecs,
    "storage": StorageSpecs,
}


def validate_specs(category: str, specs: dict[str, Any]) -> dict[str, Any]:
    """Validate raw specs for a category and return the normalized dict for JSONB.

    Raises `KeyError` for an unknown category and `pydantic.ValidationError`
    for bad data.
    """
    model = SPECS_BY_CATEGORY[category]
    return model.model_validate(specs).model_dump(mode="json", exclude_none=True)
