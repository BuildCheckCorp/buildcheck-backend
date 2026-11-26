"""Seed catalogue integrity, loader idempotency and the reference-build acceptance metric."""

from __future__ import annotations

from collections import Counter

import pytest
from sqlalchemy import func, select

from app.compat.base import Part
from app.compat.engine import CompatEngine
from app.config import get_settings
from app.models import CATEGORY_CODES, STORES, Build, CompatRule, Component, Offer, TrustedSeller, User
from app.schemas.specs import validate_specs
from parsers.normalizer import normalize_mpn
from seed.load import SEED_DIR, load_catalog_files, load_reference_builds, read_json
from seed.load import run as _run


def run(db) -> None:
    _run(db, with_demo=True)


CATALOG = load_catalog_files()
REFERENCE_BUILDS = load_reference_builds()
TRUSTED = read_json(SEED_DIR / "trusted_sellers.json")


def all_entries() -> list[tuple[str, dict]]:
    return [(category, entry) for category, entries in CATALOG.items() for entry in entries]


def test_catalog_size() -> None:
    assert sum(len(v) for v in CATALOG.values()) >= 60
    for category in CATEGORY_CODES:
        assert len(CATALOG[category]) >= 8, category


def test_catalog_specs_are_valid_and_mpns_unique() -> None:
    seen: Counter[str] = Counter()
    for category, entry in all_entries():
        validate_specs(category, entry["specs"])
        assert entry["brand"] and entry["model"] and entry["mpn"]
        seen[normalize_mpn(entry["mpn"])] += 1
    assert [mpn for mpn, n in seen.items() if n > 1] == []


def test_catalog_covers_required_platforms() -> None:
    sockets = {e["specs"]["socket"] for e in CATALOG["cpu"]}
    assert {"AM5", "AM4", "LGA1700", "LGA1851"} <= sockets
    assert {e["specs"]["socket"] for e in CATALOG["motherboard"]} >= {"AM5", "AM4", "LGA1700", "LGA1851"}
    assert {e["specs"]["type"] for e in CATALOG["ram"]} == {"DDR4", "DDR5"}
    assert {e["specs"]["mem_type"] for e in CATALOG["motherboard"]} == {"DDR4", "DDR5"}


def test_catalog_offers_are_well_formed() -> None:
    hosts = {
        "dns": "https://www.dns-shop.ru/",
        "citilink": "https://www.citilink.ru/",
        "ozon": "https://www.ozon.ru/",
    }
    stores_used = set()
    for _, entry in all_entries():
        offers = entry["offers"]
        assert offers, entry["mpn"]
        assert len({o["store"] for o in offers}) == len(offers)
        for offer in offers:
            assert offer["store"] in STORES
            assert offer["price"] > 0
            assert offer["url"].startswith(hosts[offer["store"]])
            assert set(offer) <= {"store", "price", "in_stock", "url", "seller"}  # no descriptions / images
            if offer["store"] == "ozon":
                assert offer["seller"] in TRUSTED
            stores_used.add(offer["store"])
    assert stores_used == set(STORES)


def test_loader_is_idempotent_and_creates_admin(db) -> None:
    def counts() -> tuple[int, ...]:
        db.expire_all()
        return tuple(
            db.scalar(select(func.count()).select_from(model))
            for model in (Component, Offer, Build, CompatRule, TrustedSeller, User)
        )

    run(db)
    first = counts()
    assert first[0] == sum(len(v) for v in CATALOG.values())
    assert first[2] == 5
    run(db)
    assert counts() == first

    admin = db.scalar(select(User).where(User.email == get_settings().admin_email))
    assert admin is not None and admin.role == "admin" and admin.password_hash.startswith("$argon2")
    assert db.scalar(select(func.count()).select_from(Offer).where(Offer.is_demo.is_(False))) == 0


def test_loader_keeps_real_prices_and_admin_rule_changes(db) -> None:
    run(db)
    offer = db.scalar(select(Offer).limit(1))
    offer.price, offer.is_demo = 12345, False
    rule = db.scalar(select(CompatRule).where(CompatRule.code == "psu_headroom"))
    rule.enabled, rule.params = False, {"max_load_percent": 90}
    removed = db.scalar(select(TrustedSeller).limit(1))
    removed_name = removed.name
    db.add(TrustedSeller(name="Kept Store", name_normalized="kept store"))
    db.delete(removed)
    db.commit()

    run(db)
    db.expire_all()
    assert float(db.get(Offer, offer.id).price) == 12345 and db.get(Offer, offer.id).is_demo is False
    rule = db.scalar(select(CompatRule).where(CompatRule.code == "psu_headroom"))
    assert rule.enabled is False and rule.params == {"max_load_percent": 90}
    assert db.scalar(select(TrustedSeller).where(TrustedSeller.name == removed_name)) is None


def test_reference_builds_are_public_after_seed(db, client) -> None:
    run(db)
    for ref in REFERENCE_BUILDS:
        response = client.get(f"/api/shared/demo-{ref['slug']}")
        assert response.status_code == 200
        assert response.json()["compat"]["compatible"] is ref["expected"]["compatible"]


# ---- acceptance metric: reference builds ----


def parts_of(ref: dict) -> tuple[list[Part], dict[int, str]]:
    by_mpn = {normalize_mpn(e["mpn"]): (c, e) for c, e in all_entries()}
    parts, mpn_by_id = [], {}
    for index, item in enumerate(ref["items"], start=1):
        category, entry = by_mpn[normalize_mpn(item["mpn"])]
        parts.append(
            Part(
                index,
                category,
                f"{entry['brand']} {entry['model']}",
                validate_specs(category, entry["specs"]),
                item.get("qty", 1),
            )
        )
        mpn_by_id[index] = normalize_mpn(item["mpn"])
    return parts, mpn_by_id


def actual_issues(ref: dict) -> set[tuple[str, str, tuple[str, ...]]]:
    parts, mpn_by_id = parts_of(ref)
    report = CompatEngine().check(parts)
    return {(i.code, i.severity, tuple(sorted(mpn_by_id[c] for c in i.component_ids))) for i in report.issues}


def expected_issues(ref: dict) -> set[tuple[str, str, tuple[str, ...]]]:
    return {
        (i["code"], i["severity"], tuple(sorted(normalize_mpn(m) for m in i["components"])))
        for i in ref["expected"]["issues"]
    }


def test_reference_set_shape() -> None:
    assert len(REFERENCE_BUILDS) == 5
    compatible = [r for r in REFERENCE_BUILDS if r["expected"]["compatible"]]
    broken = [r for r in REFERENCE_BUILDS if not r["expected"]["compatible"]]
    assert len(compatible) == 2 and len(broken) == 3
    error_sets = [
        frozenset(i["code"] for i in r["expected"]["issues"] if i["severity"] == "error") for r in broken
    ]
    assert len(set(error_sets)) == 3, "each broken build must demonstrate different errors"
    assert all(not (a & b) for i, a in enumerate(error_sets) for b in error_sets[i + 1 :])


@pytest.mark.parametrize("ref", REFERENCE_BUILDS, ids=[r["slug"] for r in REFERENCE_BUILDS])
def test_reference_build_matches_expected(ref: dict) -> None:
    parts, _ = parts_of(ref)
    assert CompatEngine().check(parts).compatible is ref["expected"]["compatible"]
    assert actual_issues(ref) == expected_issues(ref)


def test_reference_metric_at_least_95_percent() -> None:
    """Share of expected CRITICAL incompatibilities the engine finds, with no false errors."""
    expected_errors = found = false_errors = 0
    for ref in REFERENCE_BUILDS:
        expected = {i for i in expected_issues(ref) if i[1] == "error"}
        actual = {i for i in actual_issues(ref) if i[1] == "error"}
        expected_errors += len(expected)
        found += len(expected & actual)
        false_errors += len(actual - expected)
    assert expected_errors >= 8
    assert found / expected_errors >= 0.95
    assert false_errors == 0
