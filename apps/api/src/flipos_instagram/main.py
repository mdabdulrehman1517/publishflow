from __future__ import annotations

import logging
import re
import uuid

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException as StarletteHTTPException

from . import __version__, logredact
from .api import audio, auth, clients, dispatch, drafts, health, imports, instagram, media, scheduling
from .errors import AppError, ErrorBody, ErrorCode, ErrorResponse, FieldError
from .settings import get_settings

log = logging.getLogger("flipos")
_RID_OK = re.compile(r"^[A-Za-z0-9._\-]{8,64}$")


def _body(request: Request, code: ErrorCode, message: str, fields=None, details=None) -> dict:
    return ErrorResponse(error=ErrorBody(
        code=code, message=message, fields=fields or [],
        request_id=getattr(request.state, "request_id", "unknown"), details=details,
    )).model_dump(mode="json", exclude_none=True)


def create_app() -> FastAPI:
    settings = get_settings()
    logredact.install()  # before any request is logged: strips code/state/tokens from log lines
    app = FastAPI(title="FlipOS Instagram Scheduler API", version=__version__,
                  docs_url="/docs" if settings.environment != "production" else None,
                  redoc_url=None)

    app.add_middleware(
        CORSMiddleware,
        allow_origins=settings.cors_origins,  # explicit list; "*" is rejected by Settings
        allow_credentials=True,
        allow_methods=["GET", "POST", "PATCH", "PUT", "OPTIONS"],  # PUT: signed upload capability
        allow_headers=["Content-Type", "X-CSRF-Token", "Idempotency-Key", "X-Request-ID", "X-Upload-Expires",
                       "X-Upload-Signature"],
        expose_headers=["X-Request-ID", "Idempotent-Replayed", "Retry-After"],
    )

    @app.middleware("http")
    async def request_context(request: Request, call_next):
        supplied = request.headers.get("x-request-id", "")
        request.state.request_id = supplied if _RID_OK.match(supplied) else uuid.uuid4().hex
        response = await call_next(request)
        response.headers["X-Request-ID"] = request.state.request_id
        response.headers.setdefault("X-Content-Type-Options", "nosniff")
        response.headers.setdefault("Cache-Control", "no-store")
        return response

    @app.exception_handler(AppError)
    async def _app_error(request: Request, exc: AppError):
        return JSONResponse(_body(request, exc.code, exc.message, exc.fields, exc.details),
                            status_code=exc.status_code, headers=exc.headers)

    @app.exception_handler(RequestValidationError)
    async def _validation(request: Request, exc: RequestValidationError):
        fields = [
            FieldError(path=".".join(str(p) for p in e["loc"]), code=e["type"],
                       message=str(e["msg"]))
            for e in exc.errors()
        ]
        return JSONResponse(_body(request, ErrorCode.VALIDATION_FAILED, "Request validation failed.", fields),
                            status_code=422)

    @app.exception_handler(StarletteHTTPException)
    async def _http(request: Request, exc: StarletteHTTPException):
        code = {404: ErrorCode.NOT_FOUND, 401: ErrorCode.UNAUTHENTICATED,
                403: ErrorCode.FORBIDDEN}.get(exc.status_code, ErrorCode.INTERNAL)
        msg = "Not found." if exc.status_code == 404 else "Request could not be processed."
        return JSONResponse(_body(request, code, msg), status_code=exc.status_code)

    @app.exception_handler(Exception)
    async def _unhandled(request: Request, exc: Exception):
        log.exception("unhandled error request_id=%s", getattr(request.state, "request_id", None))
        return JSONResponse(_body(request, ErrorCode.INTERNAL, "Something went wrong."), status_code=500)

    app.include_router(health.router)
    api = "/api"
    app.include_router(auth.router, prefix=api)
    app.include_router(drafts.router, prefix=api)
    app.include_router(clients.router, prefix=api)
    app.include_router(audio.router, prefix=api)
    app.include_router(instagram.client_router, prefix=api)
    app.include_router(instagram.router, prefix=api)
    app.include_router(media.client_router, prefix=api)
    app.include_router(media.asset_router, prefix=api)
    app.include_router(media.public_router, prefix=api)
    app.include_router(scheduling.router, prefix=api)
    app.include_router(imports.router, prefix=api)
    app.include_router(dispatch.router, prefix=api)
    return app


app = create_app()
