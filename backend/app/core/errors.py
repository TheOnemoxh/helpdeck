"""Domain errors mapped to HTTP problem responses in one place."""

import structlog
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from sqlalchemy.exc import DataError


class AppError(Exception):
    status_code = 400
    code = "bad_request"

    def __init__(self, detail: str, *, code: str | None = None) -> None:
        super().__init__(detail)
        self.detail = detail
        if code:
            self.code = code


class NotFound(AppError):
    status_code = 404
    code = "not_found"


class Conflict(AppError):
    status_code = 409
    code = "conflict"


class Forbidden(AppError):
    status_code = 403
    code = "forbidden"


class Unauthorized(AppError):
    status_code = 401
    code = "unauthorized"


class PlanLimitReached(AppError):
    status_code = 402
    code = "plan_limit_reached"


class ServiceUnavailable(AppError):
    status_code = 503
    code = "service_unavailable"


def install_error_handlers(app: FastAPI) -> None:
    @app.exception_handler(AppError)
    async def _handle(_: Request, exc: AppError) -> JSONResponse:
        headers = {"WWW-Authenticate": "Bearer"} if exc.status_code == 401 else None
        return JSONResponse(
            status_code=exc.status_code,
            content={"detail": exc.detail, "code": exc.code},
            headers=headers,
        )

    @app.exception_handler(DataError)
    async def _handle_bad_value(_: Request, __: DataError) -> JSONResponse:
        # A value PostgreSQL cannot store (out-of-range number, malformed id) is the client's
        # mistake: answer 422 without echoing database details.
        return JSONResponse(
            status_code=422, content={"detail": "Invalid value", "code": "invalid_value"}
        )

    @app.exception_handler(Exception)
    async def _handle_unexpected(request: Request, exc: Exception) -> JSONResponse:
        # Log the full error for operators; tell the client nothing about internals.
        structlog.get_logger("helpdeck.errors").error(
            "unhandled_error",
            path=request.url.path,
            error_type=type(exc).__name__,
            error=str(exc)[:500],
            exc_info=exc,
        )
        return JSONResponse(
            status_code=500, content={"detail": "Internal error", "code": "internal_error"}
        )
