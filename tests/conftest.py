"""Shared fixtures. Tests run against a real PostgreSQL (see docker-compose.test.yml);
the schema is created by `alembic upgrade head` before pytest starts."""

from __future__ import annotations

from collections.abc import Callable, Iterator
from decimal import Decimal
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text
from sqlalchemy.orm import Session

from app.db import Base, SessionLocal, engine
from app.main import app
from app.models import Component, Offer, TrustedSeller
from app.schemas.specs import validate_specs
from app.services.prices import normalize_seller
from parsers.normalizer import normalize_mpn
from seed.load import ensure_categories, ensure_rules


@pytest.fixture(autouse=True)
def _clean_database() -> Iterator[None]:
    """Every test starts with empty tables plus categories and default rules."""
    from app.api.ratelimit import auth_limiter

    auth_limiter.reset()
    tables = ", ".join(f'"{t.name}"' for t in Base.metadata.sorted_tables)
    with engine.begin() as conn:
        conn.execute(text(f"TRUNCATE {tables} RESTART IDENTITY CASCADE"))
    with SessionLocal() as session:
        ensure_categories(session)
        ensure_rules(session)
        session.add(TrustedSeller(name="OZON", name_normalized=normalize_seller("OZON")))
        session.commit()
    yield


@pytest.fixture
def db() -> Iterator[Session]:
    with SessionLocal() as session:
        yield session


@pytest.fixture
def client() -> Iterator[TestClient]:
    with TestClient(app) as test_client:
        yield test_client


DEFAULT_SPECS: dict[str, dict[str, Any]] = {
    "cpu": dict(socket="AM5", tdp=105, mem_type=["DDR5"], max_power=142, igpu=True, generation="Ryzen 7000"),
    "motherboard": dict(
        socket="AM5",
        form_factor="ATX",
        mem_type="DDR5",
        mem_slots=4,
        max_mem=192,
        m2_slots=2,
        sata_ports=4,
        max_mem_speed=6400,
        chipset="B650",
    ),
    "ram": dict(type="DDR5", modules=2, capacity=32, speed=6000),
    "gpu": dict(length_mm=300, tdp=200, recommended_psu=650, power_connector="2x 8-pin", vram_gb=12),
    "psu": dict(wattage=750, form_factor="ATX", pcie_8pin=4, has_12v_2x6=True, efficiency="80+ Gold"),
    "case": dict(
        supported_mb_form_factors=["ATX", "mATX", "Mini-ITX"],
        max_gpu_length_mm=360,
        max_cooler_height_mm=165,
        psu_form_factor=["ATX"],
        supported_radiators_mm=[240, 360],
    ),
    "cooler": dict(supported_sockets=["AM4", "AM5", "LGA1700"], height_mm=155, type="air", tdp_rating=220),
    "storage": dict(interface="M.2 NVMe", capacity_gb=1000),
}

_counter = iter(range(1, 100_000))


@pytest.fixture
def make_component(db: Session) -> Callable[..., Component]:
    """Factory: make_component("cpu", prices={"dns": 100}, socket="AM4") -> persisted Component."""

    def factory(
        category: str,
        *,
        brand: str = "Brand",
        model: str | None = None,
        mpn: str | None = None,
        prices: dict[str, float | tuple[float, bool]] | None = None,
        seller: str | None = "OZON",
        demo: bool = False,
        **spec_overrides: Any,
    ) -> Component:
        n = next(_counter)
        mpn = mpn or f"MPN-{category}-{n}"
        specs = validate_specs(category, {**DEFAULT_SPECS[category], **spec_overrides})
        component = Component(
            category=category,
            brand=brand,
            model=model or f"{category.title()} {n}",
            mpn=mpn,
            mpn_normalized=normalize_mpn(mpn),
            specs=specs,
            is_demo=demo,
        )
        for store, value in (
            prices if prices is not None else {"dns": 10000, "citilink": 10500, "ozon": 9900}
        ).items():
            price, in_stock = value if isinstance(value, tuple) else (value, True)
            component.offers.append(
                Offer(
                    store=store,
                    price=Decimal(str(price)),
                    in_stock=in_stock,
                    url=f"https://example.test/{store}/{mpn}",
                    seller=seller if store == "ozon" else None,
                    is_demo=demo,
                )
            )
        db.add(component)
        db.commit()
        return component

    return factory


@pytest.fixture
def register(client: TestClient) -> Callable[..., dict[str, Any]]:
    """Register a user and return {"headers": ..., "tokens": ..., "user": ...}."""

    def do(email: str = "user@example.com", password: str = "password123") -> dict[str, Any]:
        response = client.post(
            "/api/auth/register", json={"email": email, "password": password, "consent": True}
        )
        assert response.status_code == 201, response.text
        body = response.json()
        return {
            "headers": {"Authorization": f"Bearer {body['access_token']}"},
            "tokens": body,
            "user": body["user"],
            "password": password,
        }

    return do


@pytest.fixture
def admin_headers(client: TestClient, db: Session) -> dict[str, str]:
    from app.services.users import UserService

    UserService(db).ensure_admin("admin@example.com", "adminpass123")
    response = client.post("/api/auth/login", json={"email": "admin@example.com", "password": "adminpass123"})
    assert response.status_code == 200, response.text
    return {"Authorization": f"Bearer {response.json()['access_token']}"}
