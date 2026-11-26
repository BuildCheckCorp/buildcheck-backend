"""Unit tests: every rule fires when it should, stays silent when it should not,
and skips gracefully when parts or optional fields are missing."""

from __future__ import annotations

import pytest

from app.compat.base import BuildContext, Part, RuleConfig
from app.compat.engine import CompatEngine
from app.compat.rules import ALL_RULES

_next_id = iter(range(1, 10_000))


def part(category: str, qty: int = 1, **specs) -> Part:
    cid = next(_next_id)
    return Part(component_id=cid, category=category, title=f"{category}-{cid}", specs=specs, qty=qty)


def cpu(**kw) -> Part:
    base = dict(socket="AM5", tdp=105, mem_type=["DDR5"], max_power=142, igpu=True, generation="Ryzen 7000")
    return part("cpu", **{**base, **kw})


def mb(**kw) -> Part:
    base = dict(
        socket="AM5",
        form_factor="ATX",
        mem_type="DDR5",
        mem_slots=4,
        max_mem=192,
        m2_slots=2,
        sata_ports=4,
        max_mem_speed=6400,
        bios_update_for=[],
    )
    return part("motherboard", **{**base, **kw})


def ram(qty: int = 1, **kw) -> Part:
    return part("ram", qty, **{**dict(type="DDR5", modules=2, capacity=32, speed=6000), **kw})


def gpu(**kw) -> Part:
    base = dict(length_mm=300, tdp=200, recommended_psu=650, power_connector="2x 8-pin")
    return part("gpu", **{**base, **kw})


def psu(**kw) -> Part:
    return part("psu", **{**dict(wattage=750, form_factor="ATX", pcie_8pin=4, has_12v_2x6=True), **kw})


def case(**kw) -> Part:
    base = dict(
        supported_mb_form_factors=["ATX", "mATX", "Mini-ITX"],
        max_gpu_length_mm=360,
        max_cooler_height_mm=165,
        psu_form_factor=["ATX"],
        supported_radiators_mm=[240, 360],
    )
    return part("case", **{**base, **kw})


def cooler(**kw) -> Part:
    base = dict(supported_sockets=["AM4", "AM5", "LGA1700"], height_mm=155, type="air", tdp_rating=220)
    return part("cooler", **{**base, **kw})


def storage(qty: int = 1, **kw) -> Part:
    return part("storage", qty, **{**dict(interface="M.2 NVMe", capacity_gb=1000), **kw})


def codes(parts: list[Part], configs: dict[str, RuleConfig] | None = None) -> list[str]:
    return [i.code for i in CompatEngine(configs=configs).check(parts).issues]


def full_build() -> list[Part]:
    return [cpu(), mb(), ram(), gpu(), psu(), case(), cooler(), storage()]


def test_valid_build_has_no_issues() -> None:
    report = CompatEngine().check(full_build())
    assert report.issues == []
    assert report.compatible


def test_empty_build_has_no_issues() -> None:
    assert codes([]) == []


# (rule code, parts that must trigger it, parts that must not)
CASES = [
    ("cpu_mb_socket", lambda: [cpu(socket="AM4"), mb()], lambda: [cpu(), mb()]),
    (
        "cpu_mb_mem_type",
        lambda: [cpu(mem_type=["DDR4"]), mb()],
        lambda: [cpu(socket="LGA1700", mem_type=["DDR4", "DDR5"]), mb(socket="LGA1700", mem_type="DDR4")],
    ),
    ("ram_mb_type", lambda: [ram(type="DDR4"), mb()], lambda: [ram(), mb()]),
    ("ram_slots", lambda: [ram(qty=3), mb()], lambda: [ram(qty=2), mb()]),
    ("ram_slots", lambda: [ram(modules=4), mb(mem_slots=2)], lambda: [ram(modules=4), mb()]),
    ("ram_capacity", lambda: [ram(capacity=128, qty=2), mb()], lambda: [ram(capacity=96, qty=2), mb()]),
    (
        "mb_case_form_factor",
        lambda: [mb(), case(supported_mb_form_factors=["Mini-ITX"])],
        lambda: [mb(), case()],
    ),
    ("gpu_case_length", lambda: [gpu(length_mm=361), case()], lambda: [gpu(length_mm=360), case()]),
    ("cooler_case_height", lambda: [cooler(height_mm=166), case()], lambda: [cooler(height_mm=165), case()]),
    (
        "cooler_case_radiator",
        lambda: [cooler(type="aio", radiator_mm=280, height_mm=52), case()],
        lambda: [cooler(type="aio", radiator_mm=360, height_mm=52), case()],
    ),
    ("cooler_cpu_socket", lambda: [cooler(supported_sockets=["AM4"]), cpu()], lambda: [cooler(), cpu()]),
    (
        "psu_case_form_factor",
        lambda: [psu(), case(psu_form_factor=["SFX", "SFX-L"])],
        lambda: [psu(), case()],
    ),
    # load = 142 + 200 + 75 = 417
    ("psu_wattage", lambda: [psu(wattage=400), cpu(), gpu()], lambda: [psu(wattage=650), cpu(), gpu()]),
    # no max_power: 105 * 1.3 = 137 (rounded) + 75 = 212
    (
        "psu_wattage",
        lambda: [psu(wattage=200), cpu(max_power=None)],
        lambda: [psu(wattage=300), cpu(max_power=None)],
    ),
    ("storage_m2_slots", lambda: [storage(qty=3), mb()], lambda: [storage(qty=2), mb()]),
    (
        "storage_m2_slots",
        lambda: [storage(), storage(), storage(interface="M.2 SATA"), mb()],
        lambda: [storage(), storage(interface="SATA"), storage(interface="SATA"), mb()],
    ),
    (
        "storage_sata_ports",
        lambda: [storage(interface="SATA", qty=5), mb()],
        lambda: [storage(interface="SATA", qty=4), mb()],
    ),
    ("no_video_output", lambda: [cpu(igpu=False)], lambda: [cpu(igpu=False), gpu()]),
    ("category_limit", lambda: [cpu(), cpu()], lambda: [ram(), ram(), storage(), storage()]),
    (
        "category_limit",
        lambda: [part("gpu", 2, length_mm=200, tdp=100, recommended_psu=450)],
        lambda: [gpu()],
    ),
    # 500 >= load 417 but below the 650 the vendor recommends
    ("psu_recommended", lambda: [psu(wattage=500), cpu(), gpu()], lambda: [psu(wattage=650), cpu(), gpu()]),
    # 417 / 500 = 83% (no GPU recommendation in the way)
    (
        "psu_headroom",
        lambda: [psu(wattage=500), cpu(), gpu(recommended_psu=450)],
        lambda: [psu(wattage=550), cpu(), gpu(recommended_psu=450)],
    ),
    ("cooler_tdp", lambda: [cooler(tdp_rating=95), cpu()], lambda: [cooler(tdp_rating=105), cpu()]),
    (
        "bios_update",
        lambda: [cpu(generation="Ryzen 9000"), mb(bios_update_for=["Ryzen 9000"])],
        lambda: [cpu(generation="Ryzen 7000"), mb(bios_update_for=["Ryzen 9000"])],
    ),
    ("ram_single_module", lambda: [ram(modules=1, capacity=16), mb()], lambda: [ram(), mb()]),
    ("ram_speed", lambda: [ram(speed=7200), mb()], lambda: [ram(speed=6400), mb()]),
    (
        "gpu_power_connector",
        lambda: [gpu(power_connector="12V-2x6"), psu(has_12v_2x6=False)],
        lambda: [gpu(power_connector="12V-2x6"), psu()],
    ),
    (
        "gpu_power_connector",
        lambda: [gpu(power_connector="3x 8-pin"), psu(pcie_8pin=2)],
        lambda: [gpu(power_connector="8-pin"), psu(pcie_8pin=1)],
    ),
    ("missing_cooler", lambda: [cpu()], lambda: [cpu(cooler_included=True)]),
    ("missing_cooler", lambda: [cpu()], lambda: [cpu(), cooler()]),
    ("incomplete_build", lambda: [cpu(), mb()], full_build),
]


@pytest.mark.parametrize(("code", "bad", "good"), CASES, ids=[f"{c[0]}-{i}" for i, c in enumerate(CASES)])
def test_rule_fires_and_stays_silent(code, bad, good) -> None:
    assert code in codes(bad()), f"{code} must fire"
    assert code not in codes(good()), f"{code} must not fire"


def test_every_rule_is_covered() -> None:
    covered = {c[0] for c in CASES}
    assert covered == {rule.code for rule in ALL_RULES}


def test_rule_codes_are_unique_and_described() -> None:
    all_codes = [rule.code for rule in ALL_RULES]
    assert len(all_codes) == len(set(all_codes))
    for rule in ALL_RULES:
        assert rule.description
        assert rule.default_severity in ("error", "warning")


@pytest.mark.parametrize("rule_cls", ALL_RULES, ids=[r.code for r in ALL_RULES])
def test_rules_skip_when_specs_are_missing(rule_cls) -> None:
    """Parts with empty specs (e.g. freshly parsed, not yet described) never crash a rule."""
    bare = [part(c) for c in ("cpu", "motherboard", "ram", "gpu", "psu", "case", "cooler", "storage")]
    rule = rule_cls()
    findings = rule.check(BuildContext(bare), dict(rule.default_params))
    if rule.code != "missing_cooler":  # legitimately fires: no cooler_included flag
        assert findings == []


def test_issue_lists_involved_components() -> None:
    c, m = cpu(socket="AM4"), mb()
    issue = next(i for i in CompatEngine().check([c, m]).issues if i.code == "cpu_mb_socket")
    assert issue.component_ids == (c.component_id, m.component_id)
    assert issue.severity == "error"
    assert "AM4" in issue.message and "AM5" in issue.message


def test_psu_rules_are_mutually_exclusive() -> None:
    result = codes([psu(wattage=400), cpu(), gpu()])
    assert "psu_wattage" in result
    assert "psu_recommended" not in result and "psu_headroom" not in result
    result = codes([psu(wattage=500), cpu(), gpu()])
    assert "psu_recommended" in result and "psu_headroom" not in result


def test_disabled_rule_is_skipped() -> None:
    parts = [cpu(socket="AM4"), mb()]
    assert "cpu_mb_socket" not in codes(parts, {"cpu_mb_socket": RuleConfig(enabled=False)})


def test_severity_override() -> None:
    parts = [cpu(socket="AM4"), mb()]
    report = CompatEngine(configs={"cpu_mb_socket": RuleConfig(severity="warning")}).check(parts)
    issue = next(i for i in report.issues if i.code == "cpu_mb_socket")
    assert issue.severity == "warning"
    assert report.compatible


def test_params_override_changes_outcome() -> None:
    parts = [gpu(length_mm=355), case()]
    assert "gpu_case_length" not in codes(parts)
    assert "gpu_case_length" in codes(parts, {"gpu_case_length": RuleConfig(params={"clearance_mm": 10})})

    parts = [psu(wattage=450), cpu(), gpu(recommended_psu=450)]
    assert "psu_wattage" not in codes(parts)
    assert "psu_wattage" in codes(parts, {"psu_wattage": RuleConfig(params={"base_load_w": 150})})

    parts = [psu(wattage=550), cpu(), gpu(recommended_psu=450)]  # 76%
    assert "psu_headroom" not in codes(parts)
    assert "psu_headroom" in codes(parts, {"psu_headroom": RuleConfig(params={"max_load_percent": 70})})


def test_errors_are_sorted_first_and_report_helpers() -> None:
    c, m, r = cpu(socket="AM4"), mb(), ram(modules=1, capacity=16)
    report = CompatEngine().check([c, m, r])
    severities = [i.severity for i in report.issues]
    assert severities == sorted(severities, key=lambda s: s != "error")
    assert not report.compatible
    assert report.conflicting_component_ids() == {c.component_id, m.component_id}
    marks = report.severity_by_component()
    assert marks[c.component_id] == "error" and marks[r.component_id] == "warning"


def test_is_compatible_with_candidate() -> None:
    engine = CompatEngine()
    build = [cpu(), case(max_gpu_length_mm=250)]
    assert engine.is_compatible_with(build, gpu(length_mm=240))
    assert not engine.is_compatible_with(build, gpu(length_mm=300))
    # a candidate replaces the part of its category instead of being added to it
    assert engine.is_compatible_with([cpu(socket="AM4"), mb()], cpu())
