import hmac
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Annotated

from fastapi import APIRouter, FastAPI, Header, Response
from fastapi.middleware.cors import CORSMiddleware
from prometheus_client import CONTENT_TYPE_LATEST, generate_latest
from sqlalchemy import text

from app.api.routes import auth, billing, demo, inbound, internal, team, tickets, webhooks
from app.core.config import get_settings
from app.core.errors import NotFound, Unauthorized, install_error_handlers
from app.core.logging import configure_logging
from app.core.middleware import ObservabilityMiddleware
from app.core.redis import close_redis, get_redis
from app.db.session import get_engine


@asynccontextmanager
async def lifespan(_: FastAPI) -> AsyncIterator[None]:
    yield
    await close_redis()
    await get_engine().dispose()


def create_app() -> FastAPI:
    settings = get_settings()
    configure_logging(json_logs=settings.environment != "development")
    app = FastAPI(
        title="Helpdeck API",
        version="0.1.0",
        description="Multi-tenant helpdesk SaaS. Authenticate with a Bearer JWT or an X-API-Key.",
        lifespan=lifespan,
        docs_url="/docs",
        redoc_url=None,
    )
    # Added first, so it runs inside CORS: even a 500 it produces carries CORS headers.
    app.add_middleware(ObservabilityMiddleware)
    app.add_middleware(
        CORSMiddleware,
        allow_origins=settings.cors_origins,
        allow_credentials=False,
        allow_methods=["GET", "POST", "PATCH", "PUT", "DELETE"],
        allow_headers=["Authorization", "Content-Type", "X-API-Key", "X-Request-Id"],
        expose_headers=["X-Request-Id", "Retry-After"],
    )
    install_error_handlers(app)

    api = APIRouter(prefix="/api/v1")
    for module in (auth, tickets, team, webhooks, billing, inbound, demo, internal):
        api.include_router(module.router)
    app.include_router(api)

    @app.get("/healthz", include_in_schema=False)
    async def healthz() -> dict[str, str]:
        return {"status": "ok"}

    @app.get("/readyz", include_in_schema=False)
    async def readyz() -> dict[str, str]:
        async with get_engine().connect() as conn:
            await conn.execute(text("SELECT 1"))
        if settings.rate_limit_backend == "redis" or settings.job_mode == "celery":
            await get_redis().ping()
        return {"status": "ready"}

    @app.get("/metrics", include_in_schema=False)
    async def metrics(authorization: Annotated[str | None, Header()] = None) -> Response:
        token = settings.metrics_token.get_secret_value()
        if token:
            if not hmac.compare_digest(authorization or "", f"Bearer {token}"):
                raise Unauthorized("Invalid metrics token")
        elif settings.is_production:
            raise NotFound("Not found")
        return Response(generate_latest(), media_type=CONTENT_TYPE_LATEST)

    return app


app = create_app()
