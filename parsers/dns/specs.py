"""DNS product characteristics page -> a catalogue component (brand, model, MPN, specs).

Pure parsing: no database, no network. The page is
/product/characteristics/<code>/<slug>/ after a click on "Все характеристики"
(parsers.http.Fetcher with expand_selector); markup checked on 2026-11-27:

  div.product-characteristics__group
    div.product-characteristics__group-title          "Общие параметры", "Габариты и вес", ...
    li.product-characteristics__spec
      .product-characteristics__spec-title            "Длина видеокарты"
      .product-characteristics__spec-value            "240 мм"

The first group has no title: a short summary that repeats (sometimes abridged) rows
of the full groups, so a row from a titled group wins.

Every value of `specs` comes from a row of that page; nothing is guessed. A product
whose page lacks a field the compatibility rules need is not importable
(NotImportable with the reason), it is never filled with a default. One exception:
DNS leaves out "Потребляемая мощность" on many Gigabyte, ASUS and PowerColor cards,
and then a card's `tdp` is its chip's reference board power from NVIDIA / AMD
(_REFERENCE_BOARD_POWER), a published number of that chip, not a default.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any

from bs4 import BeautifulSoup
from pydantic import ValidationError

from app.schemas.specs import validate_specs

GROUP_SELECTOR = ".product-characteristics__group"
SPEC_SELECTOR = ".product-characteristics__spec"
EXPAND_SELECTOR = ".product-characteristics__expand"

_NUMBER = re.compile(r"\d+(?:[.,]\d+)?")
_MM = re.compile(r"(\d+)\s*мм")
_BRACKETS = re.compile(r"^\[(.*)\]$")
_SECTIONS = {"одна": 1, "две": 2, "три": 3, "четыре": 4}
_COLOURS = {
    "черный": "Black",
    "белый": "White",
    "серый": "Gray",
    "серебристый": "Silver",
    "розовый": "Pink",
    "синий": "Blue",
    "красный": "Red",
    "зеленый": "Green",
}
_MB_FORM_FACTORS = {
    "e-atx": "E-ATX",
    "standard-atx": "ATX",
    "atx": "ATX",
    "micro-atx": "mATX",
    "mini-itx": "Mini-ITX",
}
_PSU_FORM_FACTORS = {"atx": "ATX", "sfx": "SFX", "sfx-l": "SFX-L"}
# Reference total board power (W) by chip, as NVIDIA / AMD publish it; keyed by the
# chip number and suffix, or by (chip, video memory GB) where the memory size changes
# it. Used only when DNS gives no "Потребляемая мощность" (see the module docstring).
# DNS's own rows for the cards that have it agree: 5050 130, 5060 145, 5060 Ti 180,
# 5070 250, 5070 Ti 300, 5080 360 (checked on the 2026-11-28 collect).
_REFERENCE_BOARD_POWER: dict[str | tuple[str, int], int] = {
    "5050": 130,
    "5060": 145,
    "5060 Ti": 180,
    "5070": 250,
    "5070 Ti": 300,
    "5080": 360,
    "5090": 575,
    ("3050", 6): 70,
    ("3050", 8): 130,
    "6600": 132,
    ("9060 XT", 8): 150,
    ("9060 XT", 16): 160,
    "9070": 220,
    "9070 XT": 304,
}
_GPU_CHIP = re.compile(r"\b(?:RTX|RX|Radeon)\s+(?:RX\s+)?(\d{4})(?:\s+(Ti|XT))?\b", re.IGNORECASE)
# Brands of more than one word: the first word of "Модель" is the brand otherwise.
_MULTIWORD_BRANDS = (
    "Lian Li",
    "be quiet!",
    "Cooler Master",
    "ARDOR GAMING",
    "Fractal Design",
    "Western Digital",
)


class NotImportable(ValueError):
    """The page does not describe a product the catalogue can hold (reason in Russian)."""


@dataclass
class ComponentDraft:
    category: str
    brand: str
    model: str
    mpn: str
    specs: dict[str, Any] = field(default_factory=dict)
    color: str | None = None
    # "brand model" without the colour: the colour versions of one product share it.
    variant_group: str = ""


def parse_characteristics(html: str) -> dict[str, str]:
    """{row title: value}. Rows of the full groups win over the untitled summary."""
    soup = BeautifulSoup(html, "lxml")
    full: dict[str, str] = {}
    summary: dict[str, str] = {}
    for group in soup.select(GROUP_SELECTOR):
        title = group.select_one(".product-characteristics__group-title")
        target = full if title and title.get_text(strip=True) else summary
        for row in group.select(SPEC_SELECTOR):
            name = row.select_one(".product-characteristics__spec-title")
            value = row.select_one(".product-characteristics__spec-value")
            if not name or not value:
                continue
            key = " ".join(name.get_text(" ", strip=True).split())
            target.setdefault(key, " ".join(value.get_text(" ", strip=True).split()))
    return {**summary, **full}


def build_component(
    category: str, rows: dict[str, str], title: str, known_brands: dict[str, str] | None = None
) -> ComponentDraft:
    """Map the characteristics of one product onto the catalogue.

    `title` is the listing card title (it carries BOX/OEM and the colour), `known_brands`
    maps lower-cased brand names of the catalogue to their spelling there, so that
    "DEEPCOOL" becomes the catalogue's "DeepCool".
    """
    builder = _BUILDERS.get(category)
    if builder is None:
        raise NotImportable(f"категория {category} не поддерживается")
    full_name = rows.get("Модель")
    if not full_name:
        raise NotImportable("на странице нет строки «Модель»")
    brand, model = split_brand(full_name, known_brands or {})
    specs, model = builder(rows, model, title)
    model = model.strip()
    if not model:
        raise NotImportable(f"не удалось выделить бренд и модель: {full_name}")
    try:
        specs = validate_specs(category, specs)
    except ValidationError as exc:
        fields = ", ".join(".".join(str(p) for p in e["loc"]) or e["msg"] for e in exc.errors())
        raise NotImportable(f"не хватает или неверны характеристики: {fields}") from exc
    mpn = _unbracket(rows.get("Код производителя")) or model
    colour = _colour(rows, title)
    return ComponentDraft(
        category=category,
        brand=brand,
        model=model,
        mpn=mpn,
        specs=specs,
        color=colour,
        variant_group=f"{brand} {_without_colour(model, colour)}",
    )


def split_brand(full_name: str, known_brands: dict[str, str]) -> tuple[str, str]:
    """'DEEPCOOL AK400' -> ('DeepCool', 'AK400') when the catalogue knows DeepCool."""
    lowered = full_name.lower()
    candidates = sorted({*known_brands.values(), *_MULTIWORD_BRANDS}, key=len, reverse=True)
    for brand in candidates:
        if lowered.startswith(brand.lower() + " "):
            return known_brands.get(brand.lower(), brand), full_name[len(brand) :].strip()
    head, _, rest = full_name.partition(" ")
    if not rest and head.lower() not in known_brands:
        raise NotImportable(f"не удалось выделить бренд и модель: {full_name}")
    # A known brand alone ("DEXP" for a memory kit): the builder names the model from the specs.
    return known_brands.get(head.lower(), head), rest.strip()


# ---- value helpers ----


def _unbracket(value: str | None) -> str | None:
    if not value:
        return None
    match = _BRACKETS.match(value.strip())
    return (match.group(1) if match else value).strip() or None


def _int(value: str | None) -> int | None:
    match = _NUMBER.search(value or "")
    return round(float(match.group(0).replace(",", "."))) if match else None


def _float(value: str | None) -> float | None:
    match = _NUMBER.search(value or "")
    return float(match.group(0).replace(",", ".")) if match else None


def _yes(value: str | None) -> bool | None:
    if value is None:
        return None
    text = value.lower()
    if text.startswith(("есть", "да")):
        return True
    if text.startswith(("нет", "отсутств")):
        return False
    return None


def _items(value: str | None) -> list[str]:
    return [part.strip() for part in (value or "").split(",") if part.strip()]


def _socket(value: str) -> str:
    """'LGA 1700' -> 'LGA1700' (the catalogue's spelling); AM4/AM5 stay as they are."""
    return re.sub(r"^LGA\s+", "LGA", value.strip())


def _mem_types(value: str | None) -> list[str]:
    return [t for t in ("DDR4", "DDR5") if t in (value or "").upper()]


def _colour(rows: dict[str, str], title: str) -> str | None:
    # memory: "Цвет радиатора" (checked on ADATA XPG GAMMIX D35 white, 2026-11-28)
    value = rows.get("Основной цвет") or rows.get("Цвет") or rows.get("Цвет радиатора")
    if not value:
        tail = title.lower().split()
        value = next((word for word in reversed(tail) if word in _COLOURS), None)
    if not value:
        return None
    first = _items(value)[0].lower()
    return _COLOURS.get(first, first)


def _with_suffix(model: str, suffix: str | None) -> str:
    if not suffix or suffix.lower() in model.lower():
        return model
    return f"{model} {suffix}"


def _without_colour(model: str, colour: str | None) -> str:
    if not colour:
        return model
    return " ".join(word for word in model.split() if word.lower() != colour.lower())


def _packaging(title: str) -> str | None:
    words = title.upper().split()
    return next((p for p in ("BOX", "OEM", "MPK") if p in words), None)


def _capacity_label(gb: int) -> str:
    return f"{gb // 1000}TB" if gb >= 1000 and gb % 1000 == 0 else f"{gb}GB"


def _generation(model: str) -> str | None:
    """CPU family used by the BIOS rule, in the catalogue's wording."""
    if m := re.search(r"Ryzen\s+\d\s+(?:PRO\s+)?(\d)\d{3}", model):
        return f"Ryzen {m.group(1)}000"
    if m := re.search(r"Core\s+Ultra\s+\d\s+(\d)\d{2}", model):
        return f"Core Ultra {m.group(1)}00S"
    if m := re.search(r"Core\s+i\d-(1\d|\d)\d{3}", model):
        return f"Core {m.group(1)}th Gen"
    return None


# ---- categories: rows -> (specs, model) ----


def _cpu(rows: dict[str, str], model: str, title: str) -> tuple[dict[str, Any], str]:
    igpu = _yes(rows.get("Интегрированное графическое ядро"))
    if igpu is None:
        # "no integrated graphics" makes a build without a video card an error: never assumed.
        raise NotImportable("на странице не сказано, есть ли встроенная графика")
    specs = {
        "socket": _socket(rows.get("Сокет", "")) or None,
        "tdp": _int(rows.get("Тепловыделение (TDP)") or rows.get("Базовое тепловыделение")),
        "mem_type": _mem_types(rows.get("Тип памяти")),
        "cores": _int(rows.get("Общее количество ядер")),
        "threads": _int(rows.get("Максимальное число потоков")),
        "igpu": igpu,
        "generation": _generation(model),
        "cooler_included": bool(_yes(rows.get("Система охлаждения в комплекте"))),
    }
    return specs, _with_suffix(model, _packaging(title))


def _motherboard(rows: dict[str, str], model: str, title: str) -> tuple[dict[str, Any], str]:
    chipset = rows.get("Чипсет AMD") or rows.get("Чипсет Intel") or rows.get("Чипсет")
    if chipset:
        chipset = re.sub(r"^(AMD|Intel)\s+", "", chipset)
    speeds = [_int(s) for s in _items(rows.get("Частота оперативной памяти в разгоне"))]
    speeds.append(_int(rows.get("Максимальная частота памяти (JEDEC / без разгона)")))
    mem_types = _mem_types(rows.get("Тип поддерживаемой памяти"))
    specs = {
        "socket": _socket(rows.get("Сокет", "")) or None,
        "form_factor": _MB_FORM_FACTORS.get((rows.get("Форм-фактор") or "").lower()),
        "mem_type": mem_types[0] if len(mem_types) == 1 else None,
        "mem_slots": _int(rows.get("Количество слотов памяти")),
        "max_mem": _int(rows.get("Максимальный объем памяти")),
        "chipset": chipset,
        "m2_slots": _int(rows.get("Количество разъемов M.2")),
        "sata_ports": _int(rows.get("Количество портов SATA")),
        "max_mem_speed": max((s for s in speeds if s), default=None),
    }
    return specs, model


def _ram(rows: dict[str, str], model: str, title: str) -> tuple[dict[str, Any], str]:
    mem_types = _mem_types(rows.get("Тип памяти"))
    kind = mem_types[0] if len(mem_types) == 1 else None
    modules = _int(rows.get("Количество модулей в комплекте"))
    module_gb = _int(rows.get("Объем одного модуля памяти"))
    speed = _int(rows.get("Тактовая частота"))
    specs = {
        "type": kind,
        "modules": modules,
        "capacity": _int(rows.get("Суммарный объем памяти всего комплекта")),
        "speed": speed,
        "height_mm": _int(rows.get("Высота")),
    }
    # DNS names the series only ("Corsair Vengeance LPX"): the kit is told apart by its
    # generation, speed, layout and latency, as in the catalogue ("... DDR4-3200 2x8GB CL16").
    parts = [model]
    if kind and speed:
        parts.append(f"{kind}-{speed}")
    if modules and module_gb:
        parts.append(f"{modules}x{module_gb}GB")
    if cl := _int(rows.get("CAS Latency (CL)")):
        parts.append(f"CL{cl}")
    # the colour tells apart the black and the white kit of one series
    return specs, _with_suffix(" ".join(p for p in parts if p), _colour(rows, title))


def _gpu(rows: dict[str, str], model: str, title: str) -> tuple[dict[str, Any], str]:
    vram_gb = _int(rows.get("Объем видеопамяти"))
    specs = {
        "length_mm": _int(rows.get("Длина видеокарты")),
        "tdp": _int(rows.get("Потребляемая мощность")) or reference_board_power(model, vram_gb),
        "recommended_psu": _int(rows.get("Рекомендуемый блок питания")),
        "slots": _float(rows.get("Количество занимаемых слотов расширения")),
        "power_connector": gpu_power_connector(rows.get("Разъемы дополнительного питания")),
        "vram_gb": vram_gb,
    }
    # "AMD Radeon RX 7600 PULSE" -> "Radeon RX 7600 PULSE": the chip vendor is not the brand.
    model = re.sub(r"^(AMD|NVIDIA|Intel)\s+", "", model)
    # DNS names the 8 GB and the 16 GB card of a series alike; the catalogue names carry
    # the memory size ("GeForce RTX 4060 WINDFORCE OC 8G").
    if vram_gb and not re.search(rf"\b{vram_gb}\s*GB?\b", model, re.IGNORECASE):
        model = f"{model} {vram_gb}GB"
    return specs, model


def reference_board_power(model: str, vram_gb: int | None) -> int | None:
    """'GeForce RTX 5070 Ti WINDFORCE OC SFF' -> 300; None for a chip not in the table."""
    match = _GPU_CHIP.search(model)
    if not match:
        return None
    number, suffix = match.group(1), (match.group(2) or "").lower()
    chip = {"ti": f"{number} Ti", "xt": f"{number} XT"}.get(suffix, number)
    return _REFERENCE_BOARD_POWER.get(chip) or _REFERENCE_BOARD_POWER.get((chip, vram_gb or 0))


def gpu_power_connector(value: str | None) -> str | None:
    """DNS wording -> the catalogue's: '8 pin' -> '8-pin', '2 x 8 pin' -> '2x 8-pin',
    '16 pin (12V-2x6)' -> '12V-2x6', 'нет' -> 'none'."""
    if not value:
        return None
    text = value.strip()
    if text.lower().startswith(("нет", "отсутств")):
        return "none"
    if m := re.search(r"12V-2x6|12VHPWR", text, re.IGNORECASE):
        return "12VHPWR" if m.group(0).upper() == "12VHPWR" else "12V-2x6"
    text = re.sub(r"(\d+)\s*x\s*", r"\1x ", text)
    return re.sub(r"(\d+(?:\+\d+)?)\s*pin", r"\1-pin", text)


def _psu(rows: dict[str, str], model: str, title: str) -> tuple[dict[str, Any], str]:
    pcie = rows.get("Разъемы для питания видеокарты (PCI-E)") or ""
    eight_pin = sum(int(m.group(1) or 1) for m in re.finditer(r"(?:(\d+)\s*x\s*)?(?:6\+2|8)\s*pin", pcie))
    modular = (rows.get("Отстегивающиеся кабели") or "").lower()
    certificate = rows.get("Сертификат 80 PLUS")
    efficiency = None
    if certificate and not certificate.lower().startswith("нет"):
        # DNS "Standard" is the base 80 PLUS level, the catalogue calls it "80 PLUS White".
        efficiency = "80 PLUS " + ("White" if certificate.lower() == "standard" else certificate)
    specs = {
        "wattage": _int(rows.get("Мощность (номинал)")),
        "form_factor": _PSU_FORM_FACTORS.get((rows.get("Форм-фактор") or "").lower()),
        "efficiency": efficiency,
        "pcie_8pin": eight_pin if pcie else None,
        "has_12v_2x6": bool(re.search(r"12V-2x6|12VHPWR|16\s*pin", pcie, re.IGNORECASE)) if pcie else None,
        "modular": (not modular.startswith("нет")) if modular else None,
    }
    return specs, _with_suffix(model, _colour(rows, title))


def _case(rows: dict[str, str], model: str, title: str) -> tuple[dict[str, Any], str]:
    boards = [_MB_FORM_FACTORS.get(f.lower()) for f in _items(rows.get("Форм-фактор совместимых плат"))]
    psus = [
        _PSU_FORM_FACTORS.get(f.lower()) for f in _items(rows.get("Форм-фактор совместимых блоков питания"))
    ]
    radiators = sorted(
        {int(size) for key, value in rows.items() if "радиатора СЖО" in key for size in _MM.findall(value)}
    )
    bays = [
        _int(rows.get('Количество отсеков для 2.5" накопителей')),
        _int(rows.get('Количество отсеков для 2.5" / 3.5" накопителей')),
    ]
    builtin_psu = _int(rows.get("Встроенный БП"))
    specs = {
        "supported_mb_form_factors": list(dict.fromkeys(b for b in boards if b)),
        "max_gpu_length_mm": _int(rows.get("Максимальная длина устанавливаемой видеокарты")),
        "max_cooler_height_mm": _int(rows.get("Максимальная высота процессорного кулера")),
        "psu_form_factor": list(dict.fromkeys(p for p in psus if p)),
        "supported_radiators_mm": radiators,
        "drive_bays_25": sum(b for b in bays if b) if any(b is not None for b in bays) else None,
        "psu_included": bool(builtin_psu),
    }
    return specs, _with_suffix(model, _colour(rows, title))


def _cooler(rows: dict[str, str], model: str, title: str) -> tuple[dict[str, Any], str]:
    sockets = [_socket(s) for s in _items(rows.get("Сокет"))]
    if any(s in ("LGA1150", "LGA1151", "LGA1155", "LGA1156") for s in sockets):
        sockets.append("LGA115x")  # the catalogue's name for the shared LGA115x mount
    radiator = rows.get("Монтажный размер радиатора")
    specs: dict[str, Any] = {"supported_sockets": list(dict.fromkeys(sockets))}
    if radiator or "жидкост" in title.lower() or rows.get("Тип", "").lower() == "система охлаждения":
        purpose = (rows.get("Назначение") or "для процессора").lower()
        if "процессор" not in purpose:
            raise NotImportable(f"система охлаждения не для процессора: {purpose}")
        size = _int(radiator)
        sections = next((n for word, n in _SECTIONS.items() if word in (radiator or "").lower()), 1)
        specs |= {"type": "aio", "radiator_mm": size * sections if size else None}
    else:
        specs |= {
            "type": "air",
            "height_mm": _int(rows.get("Высота")),
            "tdp_rating": _int(rows.get("Рассеиваемая мощность")),
        }
    return specs, _with_suffix(model, _colour(rows, title))


def _storage(rows: dict[str, str], model: str, title: str) -> tuple[dict[str, Any], str]:
    kind = (rows.get("Тип") or "").lower()
    capacity = _int(rows.get("Объем накопителя"))
    if capacity is None and (hdd := rows.get("Объем HDD")):
        capacity = _int(hdd) * (1000 if "ТБ" in hdd else 1) if _int(hdd) else None
    if "m.2" in kind:
        nvme = _yes(rows.get("NVMe"))
        interface = "M.2 NVMe" if nvme or "nvme" in title.lower() else "M.2 SATA"
        size = rows.get("Форм-фактор")
        form_factor = f"M.2 {size}" if size else None
    elif "жесткий диск" in kind:
        interface, form_factor = "SATA", '3.5"'
    elif '2.5"' in kind:
        interface, form_factor = "SATA", '2.5"'
    else:
        raise NotImportable(f"неизвестный тип накопителя: {rows.get('Тип')}")
    specs = {"interface": interface, "capacity_gb": capacity, "form_factor": form_factor}
    return specs, _with_suffix(model, _capacity_label(capacity) if capacity else None)


_BUILDERS = {
    "cpu": _cpu,
    "motherboard": _motherboard,
    "ram": _ram,
    "gpu": _gpu,
    "psu": _psu,
    "case": _case,
    "cooler": _cooler,
    "storage": _storage,
}
