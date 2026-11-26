"""Idempotent bootstrap executed on every API start (see docker-entrypoint.sh).

Always: categories, compatibility rule settings, the administrator account.
With SEED_ON_START=true also: the demo catalogue with demo prices, trusted Ozon
sellers and the five reference builds.

Running it again never duplicates rows and never overwrites admin changes or
prices received from real parser runs.
"""

from __future__ import annotations

import json
import logging
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session, selectinload

from app.compat.rules import ALL_RULES
from app.config import get_settings
from app.db import SessionLocal
from app.models import (
    CATEGORY_CODES,
    Build,
    BuildItem,
    Category,
    CompatRule,
    Component,
    Offer,
    TrustedSeller,
)
from app.schemas.specs import validate_specs
from app.services.prices import normalize_seller
from app.services.users import UserService
from parsers.normalizer import normalize_mpn

log = logging.getLogger("seed")

SEED_DIR = Path(__file__).resolve().parent
CATALOG_DIR = SEED_DIR / "catalog"

CATEGORY_NAMES = {
    "cpu": "Процессоры",
    "motherboard": "Материнские платы",
    "ram": "Оперативная память",
    "gpu": "Видеокарты",
    "psu": "Блоки питания",
    "case": "Корпуса",
    "cooler": "Охлаждение",
    "storage": "Накопители",
}


def read_json(path: Path) -> Any:
    return json.loads(path.read_text(encoding="utf-8"))


def load_catalog_files() -> dict[str, list[dict[str, Any]]]:
    """Seed catalogue as {category: [component dict, ...]}."""
    return {code: read_json(CATALOG_DIR / f"{code}.json") for code in CATEGORY_CODES}


def load_reference_builds() -> list[dict[str, Any]]:
    return read_json(SEED_DIR / "reference_builds.json")


def ensure_categories(db: Session) -> None:
    existing = set(db.scalars(select(Category.code)))
    for order, code in enumerate(CATEGORY_CODES):
        if code not in existing:
            db.add(Category(code=code, name=CATEGORY_NAMES[code], sort_order=order))
    db.commit()


def ensure_rules(db: Session) -> int:
    """Create settings rows for rules that do not have one yet; keep admin edits."""
    existing = set(db.scalars(select(CompatRule.code)))
    created = 0
    for rule in ALL_RULES:
        if rule.code not in existing:
            db.add(
                CompatRule(
                    code=rule.code,
                    description=rule.description,
                    severity=rule.default_severity,
                    enabled=True,
                    params=dict(rule.default_params),
                )
            )
            created += 1
    db.commit()
    return created


def ensure_trusted_sellers(db: Session) -> None:
    """Fill the list only when it is empty, so sellers removed by the admin stay removed."""
    if db.scalar(select(TrustedSeller.id).limit(1)) is not None:
        return
    for name in read_json(SEED_DIR / "trusted_sellers.json"):
        db.add(TrustedSeller(name=name, name_normalized=normalize_seller(name)))
    db.commit()


def seed_catalog(db: Session) -> tuple[int, int]:
    """Insert missing demo components and demo offers. Returns (components, offers) created."""
    by_mpn = {
        c.mpn_normalized: c for c in db.scalars(select(Component).options(selectinload(Component.offers)))
    }
    now = datetime.now(UTC)
    new_components = new_offers = 0
    for category, entries in load_catalog_files().items():
        for entry in entries:
            key = normalize_mpn(entry["mpn"])
            specs = validate_specs(category, entry["specs"])
            component = by_mpn.get(key)
            if component is None:
                component = Component(
                    category=category,
                    brand=entry["brand"],
                    model=entry["model"],
                    mpn=entry["mpn"],
                    mpn_normalized=key,
                    specs=specs,
                    is_demo=True,
                )
                db.add(component)
                by_mpn[key] = component
                new_components += 1
            elif component.is_demo:
                component.specs = specs  # corrections of the seed files reach existing databases
                component.brand, component.model = entry["brand"], entry["model"]
            have = {o.store for o in component.offers}
            for offer in entry.get("offers", []):
                if offer["store"] in have:
                    continue
                component.offers.append(
                    Offer(
                        store=offer["store"],
                        price=Decimal(str(offer["price"])),
                        in_stock=offer.get("in_stock", True),
                        url=offer["url"],
                        seller=offer.get("seller"),
                        is_demo=True,
                        updated_at=now,
                    )
                )
                new_offers += 1
    db.commit()
    return new_components, new_offers


def seed_reference_builds(db: Session, owner_id: int) -> int:
    """Save the reference builds under the admin account with stable public links."""
    by_mpn = dict(db.execute(select(Component.mpn_normalized, Component.id)).all())
    created = 0
    for ref in load_reference_builds():
        token = f"demo-{ref['slug']}"
        if db.scalar(select(Build.id).where(Build.share_token == token)) is not None:
            continue
        build = Build(user_id=owner_id, name=ref["name"], share_token=token)
        for item in ref["items"]:
            build.items.append(
                BuildItem(component_id=by_mpn[normalize_mpn(item["mpn"])], qty=item.get("qty", 1))
            )
        db.add(build)
        created += 1
    db.commit()
    return created


def run(db: Session, with_demo: bool | None = None) -> None:
    """Bootstrap the database. `with_demo` overrides the SEED_ON_START setting."""
    settings = get_settings()
    if with_demo is None:
        with_demo = settings.seed_on_start
    ensure_categories(db)
    created_rules = ensure_rules(db)
    admin = UserService(db).ensure_admin(settings.admin_email, settings.admin_password)
    log.info("rules: %d new; admin account: %s", created_rules, admin.email)
    if not with_demo:
        log.info("SEED_ON_START is off, demo catalogue skipped")
        return
    ensure_trusted_sellers(db)
    components, offers = seed_catalog(db)
    builds = seed_reference_builds(db, admin.id)
    log.info(
        "demo catalogue: %d new components, %d new offers, %d new reference builds",
        components,
        offers,
        builds,
    )


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(levelname)s [%(name)s] %(message)s")
    settings = get_settings()
    settings.assert_production_ready()
    if settings.insecure_defaults():
        log.warning(
            "development values in use for: %s. Set real ones and ENVIRONMENT=production before deploying.",
            ", ".join(settings.insecure_defaults()),
        )
    with SessionLocal() as db:
        run(db)


if __name__ == "__main__":
    main()
