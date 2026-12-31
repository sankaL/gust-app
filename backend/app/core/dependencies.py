from __future__ import annotations

from typing import Annotated

from fastapi import Depends, Request, Response

from app.core.concurrency import run_blocking
from app.core.errors import (
    AuthEmailNotAllowedError,
    AuthRequiredError,
    CsrfValidationError,
    OriginValidationError,
)
from app.core.request_security import validate_browser_origin
from app.core.security import (
    ACCESS_TOKEN_COOKIE,
    CSRF_COOKIE,
    CSRF_HEADER,
    REFRESH_TOKEN_COOKIE,
    clear_csrf_cookie,
    clear_session_cookies,
    set_session_cookies,
)
from app.core.settings import Settings, get_settings
from app.core.timing import timed_stage
from app.db.engine import user_connection_scope
from app.db.repositories import (
    EmailNotAllowedLookupError,
    SessionContext,
    get_session_context,
)
from app.services.agent_access import AgentAccessService
from app.services.auth import (
    AuthenticatedIdentity,
    AuthService,
    ExpiredSignatureError,
    InvalidTokenError,
    build_auth_service,
)
from app.services.capture import CaptureService
from app.services.extraction import ClaudeExtractionService
from app.services.group_service import GroupService
from app.services.reminders import (
    ReminderWorkerService,
    ResendReminderService,
)
from app.services.staging import StagingService
from app.services.task_service import TaskService
from app.services.transcription import (
    ElevenLabsTranscriptionService,
    OpenRouterTranscriptionService,
)

SettingsDep = Annotated[Settings, Depends(get_settings)]


def get_auth_service(request: Request, settings: SettingsDep) -> AuthService:
    # The app builds one auth service per process, so Supabase's signing keys stay cached
    # between requests instead of being fetched again on every call.
    shared = getattr(request.app.state, "auth_service", None)
    return shared if shared is not None else build_auth_service(settings)


def get_transcription_service(
    request: Request,
    settings: SettingsDep,
) -> OpenRouterTranscriptionService:
    clients = getattr(request.app.state, "ai_clients", None)
    return OpenRouterTranscriptionService(
        settings,
        client=clients.transcription if clients is not None else None,
    )


def get_elevenlabs_service(
    request: Request,
    settings: SettingsDep,
) -> ElevenLabsTranscriptionService:
    clients = getattr(request.app.state, "ai_clients", None)
    return ElevenLabsTranscriptionService(
        settings,
        client=clients.transcription if clients is not None else None,
    )


def get_extraction_service(request: Request, settings: SettingsDep) -> ClaudeExtractionService:
    clients = getattr(request.app.state, "ai_clients", None)
    return ClaudeExtractionService(
        settings,
        client=clients.extraction if clients is not None else None,
    )


def get_capture_service(
    settings: SettingsDep,
    transcription_service: Annotated[
        OpenRouterTranscriptionService,
        Depends(get_transcription_service),
    ],
    elevenlabs_service: Annotated[
        ElevenLabsTranscriptionService,
        Depends(get_elevenlabs_service),
    ],
    extraction_service: Annotated[
        ClaudeExtractionService,
        Depends(get_extraction_service),
    ],
    staging_service: Annotated[
        StagingService,
        Depends(get_staging_service),
    ],
) -> CaptureService:
    return CaptureService(
        settings=settings,
        transcription_service=transcription_service,
        elevenlabs_service=elevenlabs_service,
        extraction_service=extraction_service,
        staging_service=staging_service,
    )


def get_staging_service(settings: SettingsDep) -> StagingService:
    return StagingService(settings=settings)


def get_task_service(settings: SettingsDep) -> TaskService:
    return TaskService(settings=settings)


def get_agent_access_service(settings: SettingsDep) -> AgentAccessService:
    return AgentAccessService(settings=settings)


def get_resend_reminder_service(settings: SettingsDep) -> ResendReminderService:
    return ResendReminderService(settings)


def get_reminder_worker_service(
    settings: SettingsDep,
    resend_reminder_service: Annotated[
        ResendReminderService,
        Depends(get_resend_reminder_service),
    ],
) -> ReminderWorkerService:
    return ReminderWorkerService(
        settings=settings,
        reminder_delivery_service=resend_reminder_service,
    )


def get_group_service(
    settings: SettingsDep,
    task_service: Annotated[TaskService, Depends(get_task_service)],
) -> GroupService:
    return GroupService(settings=settings, task_service=task_service)


async def resolve_optional_authenticated_identity(
    request: Request,
    response: Response,
    settings: Settings,
    auth_service: AuthService,
) -> AuthenticatedIdentity | None:
    access_token = request.cookies.get(ACCESS_TOKEN_COOKIE)
    refresh_token = request.cookies.get(REFRESH_TOKEN_COOKIE)
    prefetched_session = getattr(request.state, "prefetched_session", None)
    validated_identity = getattr(request.state, "validated_identity", None)
    validated_auth_service = getattr(request.state, "validated_auth_service", None)

    if prefetched_session is not None:
        set_session_cookies(response, settings, prefetched_session.tokens)
        return prefetched_session.identity

    if validated_identity is not None and validated_auth_service is auth_service:
        return validated_identity

    if access_token:
        try:
            return await run_blocking(auth_service.validate_access_token, access_token)
        except ExpiredSignatureError:
            if not refresh_token:
                clear_session_cookies(response, settings)
                clear_csrf_cookie(response, settings)
                return None

            try:
                refreshed_session = await auth_service.refresh_session(refresh_token=refresh_token)
                set_session_cookies(response, settings, refreshed_session.tokens)
                return refreshed_session.identity
            except Exception:
                clear_session_cookies(response, settings)
                clear_csrf_cookie(response, settings)
                return None
        except InvalidTokenError:
            clear_session_cookies(response, settings)
            clear_csrf_cookie(response, settings)
            return None

    if refresh_token:
        try:
            refreshed_session = await auth_service.refresh_session(refresh_token=refresh_token)
            set_session_cookies(response, settings, refreshed_session.tokens)
            return refreshed_session.identity
        except Exception:
            clear_session_cookies(response, settings)
            clear_csrf_cookie(response, settings)
            return None

    return None


async def get_optional_session_context(
    request: Request,
    response: Response,
    settings: SettingsDep,
    auth_service: Annotated[AuthService, Depends(get_auth_service)],
) -> SessionContext | None:
    identity = await resolve_optional_authenticated_identity(
        request=request,
        response=response,
        settings=settings,
        auth_service=auth_service,
    )
    if identity is None:
        return None

    try:
        return await run_blocking(_load_session_context, settings.database_url, identity)
    except AuthEmailNotAllowedError:
        clear_session_cookies(response, settings)
        clear_csrf_cookie(response, settings)
        raise


def _load_session_context(
    database_url: str,
    identity: AuthenticatedIdentity,
) -> SessionContext | None:
    with (
        timed_stage("auth.session.resolve"),
        user_connection_scope(database_url, user_id=identity.user_id) as connection,
    ):
        try:
            return get_session_context(
                connection,
                identity.user_id,
                allowed_email=identity.email,
            )
        except EmailNotAllowedLookupError as exc:
            raise AuthEmailNotAllowedError() from exc


async def get_current_session_context(
    session_context: Annotated[SessionContext | None, Depends(get_optional_session_context)],
) -> SessionContext:
    if session_context is None:
        raise AuthRequiredError()
    return session_context


def require_csrf(
    request: Request,
    settings: SettingsDep,
    session_context: Annotated[SessionContext, Depends(get_current_session_context)],
) -> SessionContext:
    cookie_token = request.cookies.get(CSRF_COOKIE)
    header_token = request.headers.get(CSRF_HEADER)

    if not cookie_token or not header_token or cookie_token != header_token:
        raise CsrfValidationError()
    if not validate_browser_origin(request, settings):
        raise OriginValidationError()

    return session_context
