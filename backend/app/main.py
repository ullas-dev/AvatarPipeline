"""Application backend: auth, sessions, signalling proxy, transcripts, monitoring."""
from __future__ import annotations

import asyncio
import logging
from contextlib import asynccontextmanager
from typing import Optional

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException as StarletteHTTPException

from .api import admin, auth, internal, sessions
from .config import Settings, get_settings
from .db import Database
from .rate_limit import RateLimiter
from .services.sessions import SessionError, SessionService
from .services.workers import WorkerPool

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
log = logging.getLogger("app")


async def _background(app: FastAPI):
    settings: Settings = app.state.settings
    last_probe = 0.0
    loop = asyncio.get_running_loop()
    while True:
        try:
            if loop.time() - last_probe >= settings.worker_health_interval_s:
                await app.state.workers.probe_all()
                last_probe = loop.time()
            await app.state.sessions.cleanup()
            app.state.rate_limiter.prune()
        except asyncio.CancelledError:
            raise
        except Exception:
            log.exception("background maintenance failed")
        await asyncio.sleep(settings.cleanup_interval_s)


def create_app(settings: Optional[Settings] = None, worker_transport=None, run_background: bool = True) -> FastAPI:
    settings = settings or get_settings()
    settings.check_production()

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        db = Database(settings.database_url)
        await db.create_all()
        pool = WorkerPool(settings.workers, settings.oac_verify_tls, settings.oac_request_timeout_s,
                          transport=worker_transport)
        app.state.db, app.state.workers = db, pool
        app.state.sessions = SessionService(settings, db.sessionmaker, pool)
        await pool.probe_all()
        task = asyncio.create_task(_background(app)) if run_background else None
        log.info("backend started: %d worker(s), max %d concurrent session(s)",
                 len(pool.workers), settings.max_concurrent_sessions)
        yield
        if task:
            task.cancel()
        await pool.close()
        await db.dispose()

    app = FastAPI(title="Live Avatar Conversation API", lifespan=lifespan,
                  docs_url="/api/docs" if settings.app_env != "production" else None, redoc_url=None,
                  openapi_url="/api/openapi.json" if settings.app_env != "production" else None)
    app.state.settings = settings
    app.state.rate_limiter = RateLimiter()

    app.add_middleware(CORSMiddleware, allow_origins=settings.origins, allow_credentials=False,
                       allow_methods=["GET", "POST"], allow_headers=["Authorization", "Content-Type"])

    @app.middleware("http")
    async def security_headers(request: Request, call_next):
        response = await call_next(request)
        response.headers.setdefault("X-Content-Type-Options", "nosniff")
        response.headers.setdefault("Referrer-Policy", "no-referrer")
        response.headers.setdefault("Cache-Control", "no-store")
        return response

    @app.exception_handler(SessionError)
    async def session_error(_: Request, exc: SessionError):
        return JSONResponse(status_code=exc.http_status,
                            content={"error": {"code": exc.code, "message": exc.message, **exc.extra}})

    @app.exception_handler(StarletteHTTPException)
    async def http_error(_: Request, exc: StarletteHTTPException):
        return JSONResponse(status_code=exc.status_code, headers=getattr(exc, "headers", None),
                            content={"error": {"code": f"HTTP_{exc.status_code}", "message": exc.detail}})

    @app.exception_handler(RequestValidationError)
    async def validation_error(_: Request, exc: RequestValidationError):
        fields = [".".join(str(p) for p in e["loc"][1:]) for e in exc.errors()]
        return JSONResponse(status_code=422, content={"error": {"code": "INVALID",
                                                                "message": "Invalid request", "fields": fields}})

    @app.get("/api/health")
    async def health():
        return {"status": "ok"}

    @app.get("/api/health/ready")
    async def ready(request: Request):
        pool = request.app.state.workers
        healthy = [w.id for w in pool.workers.values() if w.healthy]
        ok = bool(healthy)
        return JSONResponse(status_code=200 if ok else 503,
                            content={"status": "ready" if ok else "no_avatar_worker", "healthy_workers": healthy})

    app.include_router(auth.router)
    app.include_router(sessions.router)
    app.include_router(admin.router)
    app.include_router(internal.router)
    return app


app = create_app() if __name__ != "__main__" else None
