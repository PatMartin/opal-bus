"""FastAPI application factory: router wiring, exception handlers, and the lifespan that starts/
stops the shared :class:`~opal_event.service.EventService` (config, db, broker, executor)."""

from __future__ import annotations

import asyncio
import ipaddress
import logging
from contextlib import asynccontextmanager

from fastapi import FastAPI, HTTPException, Request
from fastapi.encoders import jsonable_encoder
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse

from opal_event.config import ConfigStore
from opal_event.errors import OpalContextualError, ProblemError, opal_contextual_error_handler, problem_exception_handler
from opal_event.opal_context import OpalContextMiddleware, get_opal_context
from opal_event.routers import actions, events, executions, operations, personas, profiles, rules, service, settings
from opal_event.routers import config as config_router
from opal_event.service import EventService
from opal_event.validation import ValidationProblem

logger = logging.getLogger("opal_event.app")


def _is_loopback(host: str) -> bool:
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return host in ("localhost",)


def _opal_error(request: Request, status: int, code: str, message: str, details: object) -> JSONResponse:
    """Every error response uses the nested OpalError envelope per openapi/opal_bus_v0.5.0.yaml."""
    ctx = get_opal_context(request)
    return JSONResponse(
        status_code=status,
        content={
            "error": {
                "code": code,
                "message": message,
                "details": jsonable_encoder(details),
                "request_id": ctx.request_id,
                "transaction_id": ctx.transaction_id,
                "session_id": ctx.session_id,
                "causation_id": ctx.causation_id,
            }
        },
    )


async def _validation_problem_handler(request: Request, exc: ValidationProblem) -> JSONResponse:
    return _opal_error(request, 422, "validation_error", "request validation failed", exc.detail)


async def _request_validation_handler(request: Request, exc: RequestValidationError) -> JSONResponse:
    return _opal_error(request, 422, "validation_error", "request validation failed", exc.errors())


_HTTP_CODES = {
    400: "bad_request",
    401: "unauthorized",
    403: "forbidden",
    404: "not_found",
    405: "method_not_allowed",
    409: "conflict",
    413: "payload_too_large",
    429: "rate_limited",
    500: "internal",
    503: "unavailable",
}


async def _http_exception_handler(request: Request, exc: HTTPException) -> JSONResponse:
    """Stray HTTPExceptions (auth 401/503, starlette 404/405) also emit the OpalError envelope."""
    return _opal_error(
        request,
        exc.status_code,
        _HTTP_CODES.get(exc.status_code, "error"),
        str(exc.detail) if exc.detail else "request failed",
        None,
    )


async def _unhandled_exception_handler(request: Request, exc: Exception) -> JSONResponse:
    logger.exception("unhandled error processing %s %s", request.method, request.url.path)
    return _opal_error(request, 500, "internal", "internal server error", None)


def create_app(config_path: str) -> FastAPI:
    config = ConfigStore(config_path)
    server_settings = config.settings.server
    if not _is_loopback(server_settings.host) and not config.settings.security.rest_auth.enabled:
        raise RuntimeError(
            "refusing to start: server.host is non-loopback but security.rest_auth.enabled is false "
            "(REST bearer auth is required on non-loopback interfaces)"
        )

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        service = EventService(config)
        app.state.config = config
        app.state.service = service
        service.start()
        watch_task = asyncio.create_task(service.watch_config_file())
        try:
            yield
        finally:
            watch_task.cancel()
            service.stop()

    app = FastAPI(
        title="Opal Bus API",
        version="0.5.0",
        lifespan=lifespan,
    )
    app.add_middleware(OpalContextMiddleware)
    app.add_exception_handler(ValidationProblem, _validation_problem_handler)
    app.add_exception_handler(ProblemError, problem_exception_handler)
    app.add_exception_handler(OpalContextualError, opal_contextual_error_handler)
    app.add_exception_handler(RequestValidationError, _request_validation_handler)
    app.add_exception_handler(HTTPException, _http_exception_handler)
    app.add_exception_handler(Exception, _unhandled_exception_handler)

    app.include_router(events.router)
    app.include_router(rules.router)
    app.include_router(actions.router)
    app.include_router(executions.router)
    app.include_router(operations.router)
    app.include_router(settings.router)
    app.include_router(config_router.router)
    app.include_router(personas.router)
    app.include_router(profiles.router)
    app.include_router(service.router)

    return app
