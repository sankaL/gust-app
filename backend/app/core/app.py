import asyncio
import contextlib
import logging
from contextlib import AsyncExitStack, asynccontextmanager

from fastapi import FastAPI, HTTPException
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from starlette.middleware.gzip import GZipMiddleware
from starlette.middleware.trustedhost import TrustedHostMiddleware

from app.api.routes import (
    agent_access,
    ai_settings,
    apple_push,
    auth,
    captures,
    groups,
    health,
    notifications,
    tasks,
    voice_settings,
)
from app.core.concurrency import run_blocking
from app.core.errors import (
    ApiError,
    api_error_handler,
    http_exception_handler,
    migration_exception_handler,
    unexpected_exception_handler,
    validation_exception_handler,
)
from app.core.logging import configure_logging
from app.core.middleware import RequestContextMiddleware
from app.core.request_security import trusted_hosts
from app.core.settings import get_settings
from app.db.engine import dispose_all_engines
from app.db.migrations import MigrationVersionError, check_required_revision
from app.mcp.server import install_mcp
from app.services.ai_clients import open_ai_clients
from app.services.auth import SupabaseAuthService, build_auth_service, shared_auth_http_client

logger = logging.getLogger("gust.api")


async def _warm_auth_signing_keys(auth_service: SupabaseAuthService) -> None:
    try:
        await asyncio.wait_for(run_blocking(auth_service.warm_signing_keys), timeout=10.0)
    except asyncio.CancelledError:
        raise
    except Exception:
        logger.debug("jwks_warmup_skipped")


@asynccontextmanager
async def lifespan(app: FastAPI):
    settings = get_settings()
    if settings.run_startup_checks:
        check_required_revision(settings.database_url, settings.required_alembic_revision)
    warmup_task: asyncio.Task[None] | None = None
    async with AsyncExitStack() as stack:
        app.state.ai_clients = await stack.enter_async_context(open_ai_clients(settings))
        auth_service = getattr(app.state, "auth_service", None)
        await stack.enter_async_context(shared_auth_http_client(auth_service))
        if (
            isinstance(auth_service, SupabaseAuthService)
            and settings.app_env.strip().lower() != "test"
        ):
            # Pre-fetch Supabase JWKS off the startup path so the first request after a
            # Railway wake-up validates JWTs locally without blocking on a JWKS round trip.
            warmup_task = asyncio.create_task(_warm_auth_signing_keys(auth_service))
        mcp_runtime = getattr(app.state, "mcp_runtime", None)
        if mcp_runtime is not None:
            # Mounting the MCP app skips its own lifespan, so its session manager runs here.
            await stack.enter_async_context(mcp_runtime.run())
        try:
            yield
        finally:
            if warmup_task is not None and not warmup_task.done():
                warmup_task.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await warmup_task
    dispose_all_engines()


def create_app() -> FastAPI:
    settings = get_settings()
    configure_logging(settings.log_level)

    app = FastAPI(
        title="Gust API",
        version="0.1.0",
        docs_url="/docs" if settings.app_env != "production" else None,
        redoc_url=None,
        lifespan=lifespan,
    )

    app.state.settings = settings
    # One auth service per process, shared by the middleware and the session dependency, keeps
    # Supabase's signing keys and HTTP connections warm between requests.
    app.state.auth_service = build_auth_service(settings)
    allowed_origins = [settings.frontend_app_url] if settings.frontend_app_url else []
    if settings.extra_allowed_origins:
        allowed_origins.extend(settings.extra_allowed_origins)
    if allowed_origins:
        app.add_middleware(
            CORSMiddleware,
            allow_origins=allowed_origins,
            allow_credentials=True,
            allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"],
            allow_headers=["Content-Type", "X-CSRF-Token"],
        )
    app.add_middleware(GZipMiddleware, minimum_size=500)
    app.add_middleware(TrustedHostMiddleware, allowed_hosts=trusted_hosts(settings))
    app.add_middleware(
        RequestContextMiddleware,
        settings=settings,
        auth_service=app.state.auth_service,
    )
    app.add_exception_handler(ApiError, api_error_handler)
    app.add_exception_handler(HTTPException, http_exception_handler)
    app.add_exception_handler(RequestValidationError, validation_exception_handler)
    app.add_exception_handler(MigrationVersionError, migration_exception_handler)
    app.add_exception_handler(Exception, unexpected_exception_handler)

    app.include_router(health.router)
    app.include_router(apple_push.router, prefix="/settings/apple-push", tags=["apple-push"])
    app.include_router(ai_settings.router, prefix="/settings/ai", tags=["ai-settings"])
    app.include_router(voice_settings.router, prefix="/settings/voice", tags=["voice-settings"])
    app.include_router(auth.router, prefix="/auth/session", tags=["auth-session"])
    app.include_router(captures.router, prefix="/captures", tags=["captures"])
    app.include_router(tasks.router, prefix="/tasks", tags=["tasks"])
    app.include_router(groups.router, prefix="/groups", tags=["groups"])
    app.include_router(
        notifications.router,
        prefix="/settings/notifications",
        tags=["notification-settings"],
    )
    app.include_router(
        agent_access.router,
        prefix="/settings/agent-access",
        tags=["agent-access-settings"],
    )
    # Last, so the MCP routes never shadow an API route.
    app.state.mcp_runtime = install_mcp(app, settings)

    return app
