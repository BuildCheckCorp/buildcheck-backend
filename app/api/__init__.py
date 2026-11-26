from fastapi import APIRouter

from app.api import admin, auth, builds, catalog, configurator, health

api_router = APIRouter(prefix="/api")
api_router.include_router(health.router)
api_router.include_router(auth.router)
api_router.include_router(catalog.router)
api_router.include_router(configurator.router)
api_router.include_router(builds.router)
api_router.include_router(admin.router)
