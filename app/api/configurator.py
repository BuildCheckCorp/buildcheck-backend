"""Stateless endpoints used by the live configurator (work without an account)."""

from __future__ import annotations

from fastapi import APIRouter

from app.api.deps import ServicesDep
from app.schemas.build import (
    CompatOut,
    EvaluationOut,
    ItemsIn,
    PricingOut,
    RecommendationIn,
    RecommendationOut,
)

router = APIRouter(tags=["configurator"])


@router.post("/compat/check", response_model=CompatOut)
def check_compatibility(data: ItemsIn, services: ServicesDep) -> CompatOut:
    """Compatibility report for an arbitrary set of parts."""
    return services.compat.check(services.builds.resolve_items(data.items))


@router.post("/pricing/calculate", response_model=PricingOut)
def calculate_prices(data: ItemsIn, services: ServicesDep) -> PricingOut:
    """Price table by store, per-store totals and the cheapest combined total."""
    return services.prices.calculate(services.builds.resolve_items(data.items))


@router.post("/configurator/evaluate", response_model=EvaluationOut)
def evaluate(data: ItemsIn, services: ServicesDep) -> EvaluationOut:
    """Compatibility and prices in one call (what the configurator requests on every change)."""
    return services.builds.evaluate(services.builds.resolve_items(data.items))


@router.post("/recommendations", response_model=RecommendationOut)
def recommend(data: RecommendationIn, services: ServicesDep) -> RecommendationOut:
    """Parts of a category for the current build: compatible first, cheapest first."""
    return services.recommendations.recommend(data, services.builds.resolve_items(data.items))
