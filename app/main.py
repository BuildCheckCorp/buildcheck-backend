from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from fastapi.routing import APIRoute

from app.api import api_router
from app.config import get_settings
from app.errors import DomainError


def _operation_id(route: APIRoute) -> str:
    # Short stable ids (function names) make the generated TypeScript client readable.
    return route.name


def _validation_message(exc: RequestValidationError) -> str:
    """One human-readable Russian sentence instead of the raw pydantic error list."""
    parts = []
    for error in exc.errors()[:3]:
        location = ".".join(str(p) for p in error.get("loc", []) if p not in ("body", "query", "path"))
        parts.append(f"{location}: {error.get('msg', '')}" if location else str(error.get("msg", "")))
    return "Некорректные данные запроса — " + "; ".join(parts)


def create_app() -> FastAPI:
    settings = get_settings()
    app = FastAPI(
        title="BuildCheck API",
        version="0.1.0",
        description="PC configurator: compatibility checks and price comparison (DNS, Citilink, Ozon).",
        docs_url="/api/docs",
        redoc_url=None,
        openapi_url="/api/openapi.json",
        generate_unique_id_function=_operation_id,
    )
    app.add_middleware(
        CORSMiddleware,
        allow_origins=settings.cors_origin_list,
        allow_credentials=False,  # tokens travel in the Authorization header, not cookies
        allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"],
        allow_headers=["Authorization", "Content-Type"],
    )

    @app.exception_handler(DomainError)
    async def domain_error_handler(_: Request, exc: DomainError) -> JSONResponse:
        return JSONResponse(status_code=exc.status_code, content={"detail": exc.message})

    @app.exception_handler(RequestValidationError)
    async def validation_error_handler(_: Request, exc: RequestValidationError) -> JSONResponse:
        return JSONResponse(
            status_code=422,
            content={"detail": _validation_message(exc), "errors": [
                {"loc": list(e.get("loc", [])), "msg": e.get("msg", ""), "type": e.get("type", "")}
                for e in exc.errors()
            ]},
        )

    app.include_router(api_router)
    return app


app = create_app()
