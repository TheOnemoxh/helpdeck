"""Request id, access log, Prometheus metrics and security headers in one pure-ASGI middleware."""

import json
import time
import uuid

import structlog
from prometheus_client import Counter, Histogram
from starlette.types import ASGIApp, Message, Receive, Scope, Send

REQUESTS = Counter("helpdeck_http_requests_total", "HTTP requests", ["method", "route", "status"])
LATENCY = Histogram(
    "helpdeck_http_request_duration_seconds", "HTTP request latency", ["method", "route"]
)

SECURITY_HEADERS = [
    (b"x-content-type-options", b"nosniff"),
    (b"x-frame-options", b"DENY"),
    (b"referrer-policy", b"no-referrer"),
    (b"strict-transport-security", b"max-age=63072000; includeSubDomains"),
]

log = structlog.get_logger("http")


def log_unexpected(path: str, exc: BaseException) -> None:
    """Logs an unexpected error without values that may hold personal data.

    Database errors carry the statement parameters (e-mails, ticket text) in their message,
    so only the error class and SQLSTATE are kept for those.
    """
    orig = getattr(exc, "orig", None)
    detail = (
        {"sqlstate": getattr(orig, "sqlstate", None) or getattr(orig, "pgcode", None)}
        if orig is not None
        else {"error": str(exc)[:300]}
    )
    structlog.get_logger("helpdeck.errors").error(
        "unhandled_error", path=path, error_type=type(exc).__name__, exc_info=exc, **detail
    )


class ObservabilityMiddleware:
    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        headers = dict(scope.get("headers", []))
        request_id = headers.get(b"x-request-id", b"").decode()[:64] or uuid.uuid4().hex
        structlog.contextvars.clear_contextvars()
        structlog.contextvars.bind_contextvars(request_id=request_id)
        start = time.perf_counter()
        status_code = 500
        started = False

        async def send_wrapper(message: Message) -> None:
            nonlocal status_code, started
            if message["type"] == "http.response.start":
                started = True
                status_code = message["status"]
                message.setdefault("headers", [])
                message["headers"] = [
                    *message["headers"],
                    (b"x-request-id", request_id.encode()),
                    *SECURITY_HEADERS,
                ]
            await send(message)

        try:
            await self.app(scope, receive, send_wrapper)
        except Exception as exc:
            # Unexpected errors are answered here, inside CORS and with the request id and
            # security headers, instead of by Starlette's outermost error middleware (whose
            # bare 500 the browser would report as a CORS failure).
            log_unexpected(scope["path"], exc)
            if started:
                raise
            body = json.dumps({"detail": "Internal error", "code": "internal_error"}).encode()
            await send_wrapper(
                {
                    "type": "http.response.start",
                    "status": 500,
                    "headers": [
                        (b"content-type", b"application/json"),
                        (b"content-length", str(len(body)).encode()),
                    ],
                }
            )
            await send_wrapper({"type": "http.response.body", "body": body})
        finally:
            elapsed = time.perf_counter() - start
            route = scope.get("route")
            route_path = getattr(route, "path", "unmatched")
            method = scope["method"]
            REQUESTS.labels(method, route_path, str(status_code)).inc()
            LATENCY.labels(method, route_path).observe(elapsed)
            if route_path not in ("/healthz", "/metrics"):
                log.info(
                    "request",
                    method=method,
                    path=scope["path"],
                    route=route_path,
                    status=status_code,
                    duration_ms=round(elapsed * 1000, 1),
                )
