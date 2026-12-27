from datetime import UTC, datetime, timedelta
from typing import Annotated, Literal
from uuid import uuid4

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, ConfigDict, Field

from app.core.concurrency import run_blocking
from app.core.dependencies import SettingsDep, get_current_session_context, require_csrf
from app.core.errors import RateLimitExceededError
from app.core.settings import Settings
from app.db.engine import user_connection_scope
from app.db.repositories import (
    SessionContext,
    increment_rate_limit_counter,
    list_open_tasks_with_reminders,
)
from app.services.apple_push import (
    PUSH_PREFERENCES,
    ApplePush,
    ApplePushError,
    get_installation,
    remove_installation,
    save_installation,
)
from app.services.push_messages import TEST_MESSAGE
from app.services.task_service import TaskService

router = APIRouter()
ReadSession = Annotated[SessionContext, Depends(get_current_session_context)]
WriteSession = Annotated[SessionContext, Depends(require_csrf)]
APPLE_TEST_HOURLY_LIMIT = 3


class ApplePushSettings(BaseModel):
    available: bool
    connected: bool
    task_alerts: bool = False
    daily_alerts: bool = False
    weekly_alerts: bool = False
    show_task_title: bool = False


class ApplePushUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    token: str | None = Field(default=None, pattern=r"^[a-fA-F0-9]{32,512}$")
    environment: Literal["development", "production"] | None = None
    task_alerts: bool | None = None
    daily_alerts: bool | None = None
    weekly_alerts: bool | None = None
    show_task_title: bool | None = None


def _load(settings: Settings, user_id: str):
    with user_connection_scope(settings.database_url, user_id=user_id) as connection:
        return get_installation(connection, user_id)


def _load_and_count_test(settings: Settings, user_id: str):
    now = datetime.now(UTC)
    window_start = now.replace(minute=0, second=0, microsecond=0)
    with user_connection_scope(settings.database_url, user_id=user_id) as connection:
        installation = get_installation(connection, user_id)
        if installation is None:
            return None, 0
        count = increment_rate_limit_counter(
            connection,
            scope="apple_push_test",
            subject_key=user_id,
            window_start=window_start,
            window_seconds=3600,
            expires_at=window_start + timedelta(hours=1),
        )
        return installation, count


def _response(settings: Settings, installation) -> ApplePushSettings:
    return ApplePushSettings(
        available=ApplePush(settings).available,
        connected=installation is not None,
        **({key: getattr(installation, key) for key in PUSH_PREFERENCES} if installation else {}),
    )


@router.get("", response_model=ApplePushSettings)
def get_apple_settings(settings: SettingsDep, session: ReadSession) -> ApplePushSettings:
    return _response(settings, _load(settings, session.user.id))


@router.put("", response_model=ApplePushSettings)
def set_apple_settings(
    payload: ApplePushUpdate,
    settings: SettingsDep,
    session: WriteSession,
) -> ApplePushSettings:
    push = ApplePush(settings)
    if not push.available:
        raise HTTPException(503, "Apple notifications are unavailable.")
    user = session.user
    with user_connection_scope(settings.database_url, user_id=user.id) as connection:
        previous = get_installation(connection, user.id)
        if payload.token and payload.environment:
            token = push.encrypt_token(payload.token.lower())
            environment = payload.environment
        elif previous is not None and payload.token is None and payload.environment is None:
            token = previous.token
            environment = previous.environment
        else:
            raise HTTPException(409, "Register this iPhone first.")
        values = {"token": token, "environment": environment}
        values.update(
            {
                key: getattr(payload, key)
                if getattr(payload, key) is not None
                else getattr(previous, key, False)
                for key in PUSH_PREFERENCES
            }
        )
        save_installation(connection, user.id, values=values)
        installation = get_installation(connection, user.id)
        if previous is None or previous.task_alerts != installation.task_alerts:
            for task in list_open_tasks_with_reminders(connection, user_id=user.id):
                TaskService._sync_task_reminder(
                    connection,
                    user_id=user.id,
                    settings=settings,
                    task=task,
                    user_timezone=user.timezone,
                    now=datetime.now(UTC),
                    preserve_sent=True,
                )
    return _response(settings, installation)


def _remove_invalid_installation(settings: Settings, user_id: str, token: str) -> None:
    with user_connection_scope(settings.database_url, user_id=user_id) as connection:
        remove_installation(connection, user_id, token=token)


@router.post("/test", status_code=204)
async def test_apple_push(settings: SettingsDep, session: WriteSession) -> None:
    push = ApplePush(settings)
    if not push.available:
        raise HTTPException(503, "Apple notifications are unavailable.")
    installation, count = await run_blocking(_load_and_count_test, settings, session.user.id)
    if installation is None:
        raise HTTPException(409, "Register this iPhone first.")
    if count > APPLE_TEST_HOURLY_LIMIT:
        raise RateLimitExceededError(message="Too many test alerts. Try again in an hour.")
    try:
        await push.send(
            installation=installation,
            message=TEST_MESSAGE,
            collapse_id=str(uuid4()),
            expires_at=datetime.now(UTC) + timedelta(minutes=2),
        )
    except ApplePushError as exc:
        if exc.invalid_token:
            await run_blocking(
                _remove_invalid_installation, settings, session.user.id, installation.token
            )
        raise HTTPException(503, "The test notification could not be sent.") from exc
