"""Domain errors mapped to HTTP problem responses in one place."""

import structlog
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from sqlalchemy.exc import DataError, IntegrityError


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


class UpstreamError(AppError):
    status_code = 502
    code = "upstream_unavailable"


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

    @app.exception_handler(IntegrityError)
    async def _handle_conflict(request: Request, exc: IntegrityError) -> JSONResponse:
        # Two requests raced past a "does it exist?" check; the database constraint caught
        # the second. That is a conflict, not a server error.
        orig = getattr(exc, "orig", None)
        structlog.get_logger("helpdeck.errors").info(
            "integrity_conflict",
            path=request.url.path,
            sqlstate=getattr(orig, "sqlstate", None),
            constraint=getattr(getattr(orig, "__cause__", None), "constraint_name", None),
        )
        return JSONResponse(
            status_code=409,
            content={
                "detail": "This conflicts with existing data. Refresh and try again.",
                "code": "conflict",
            },
        )
