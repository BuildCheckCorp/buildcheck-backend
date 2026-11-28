from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from fastapi.routing import APIRoute
from sqlalchemy.exc import IntegrityError

from app.api import api_router
from app.config import get_settings
from app.errors import DomainError


def _operation_id(route: APIRoute) -> str:
    # Short stable ids (function names) make the generated TypeScript client readable.
    return route.name


FIELD_NAMES = {
    "email": "Адрес почты",
    "password": "Пароль",
    "consent": "Согласие на обработку данных",
    "name": "Название",
    "qty": "Количество",
    "items": "Список деталей",
    "component_id": "Деталь",
    "new_component_id": "Новая деталь",
    "category": "Категория",
    "store": "Магазин",
    "severity": "Важность",
    "page": "Номер страницы",
    "page_size": "Размер страницы",
    "price_min": "Минимальная цена",
    "price_max": "Максимальная цена",
    "refresh_token": "Токен обновления",
    "q": "Поисковый запрос",
    "limit": "Количество записей",
    "offset": "Смещение",
}


def _describe_error(error: dict) -> str:
    """Russian text for one pydantic validation error."""
    kind, ctx = str(error.get("type", "")), error.get("ctx") or {}
    location = [
        p for p in error.get("loc", []) if p not in ("body", "query", "path") and not isinstance(p, int)
    ]
    field = str(location[-1]) if location else ""
    label = FIELD_NAMES.get(field, field)
    if field == "email" and kind in ("value_error", "string_type"):
        text = "указан неверно"
    elif kind == "missing":
        text = "обязательное поле"
    elif kind == "string_too_short":
        text = f"слишком короткое значение (не меньше {ctx.get('min_length')} символов)"
    elif kind == "string_too_long":
        text = f"слишком длинное значение (не больше {ctx.get('max_length')} символов)"
    elif kind in ("greater_than_equal", "greater_than"):
        text = f"значение должно быть не меньше {ctx.get('ge', ctx.get('gt'))}"
    elif kind in ("less_than_equal", "less_than"):
        text = f"значение должно быть не больше {ctx.get('le', ctx.get('lt'))}"
    elif kind in ("literal_error", "enum"):
        text = "недопустимое значение"
    elif kind == "too_long":
        text = f"слишком много элементов (не больше {ctx.get('max_length')})"
    elif kind.endswith("_parsing") or kind.endswith("_type"):
        text = "значение неверного типа"
    elif kind == "value_error" and ctx.get("error") is not None:
        text = str(ctx["error"])  # raised by our own validators, already in Russian
    else:
        text = "недопустимое значение"
    return f"{label}: {text}" if label else text[:1].upper() + text[1:]


def _validation_message(exc: RequestValidationError) -> str:
    """One human-readable Russian sentence instead of the raw pydantic error list."""
    seen: list[str] = []
    for error in exc.errors():
        text = _describe_error(error)
        if text not in seen:
            seen.append(text)
    return "; ".join(seen[:3])


def create_app() -> FastAPI:
    settings = get_settings()
    settings.assert_production_ready()
    app = FastAPI(
        title="BuildCheck API",
        version="0.1.0",
        description="PC configurator: compatibility checks and price comparison (DNS, Citilink, Regard).",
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
        return JSONResponse(status_code=exc.status_code, content={"detail": exc.message, **exc.extra})

    @app.exception_handler(IntegrityError)
    async def integrity_error_handler(_: Request, exc: IntegrityError) -> JSONResponse:
        # Two simultaneous requests changed the same rows (e.g. adding one part twice).
        return JSONResponse(status_code=409, content={"detail": "Данные изменились, повторите действие"})

    @app.exception_handler(RequestValidationError)
    async def validation_error_handler(_: Request, exc: RequestValidationError) -> JSONResponse:
        return JSONResponse(
            status_code=422,
            content={
                "detail": _validation_message(exc),
                "errors": [
                    {"loc": list(e.get("loc", [])), "msg": e.get("msg", ""), "type": e.get("type", "")}
                    for e in exc.errors()
                ],
            },
        )

    app.include_router(api_router)
    return app


app = create_app()
