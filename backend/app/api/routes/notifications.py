from __future__ import annotations

from datetime import UTC, datetime, time
from typing import Annotated

from fastapi import APIRouter, Depends
from pydantic import BaseModel

from app.core.dependencies import (
    get_current_session_context,
    require_csrf,
)
from app.core.settings import Settings, get_settings
from app.db.engine import user_connection_scope
from app.db.repositories import (
    NotificationPreferencesRecord,
    SessionContext,
    cancel_pending_reminders_for_user,
    get_notification_preferences,
    list_open_tasks_with_reminders,
    update_notification_preferences,
)
from app.services.apple_push import ApplePush, get_installation
from app.services.task_service import TaskService

router = APIRouter()

SessionDep = Annotated[SessionContext, Depends(get_current_session_context)]
CsrfSessionDep = Annotated[SessionContext, Depends(require_csrf)]


class NotificationSettingsResponse(BaseModel):
    email_daily_enabled: bool
    email_weekly_enabled: bool
    date_only_reminder_time: time
    timezone: str


class UpdateNotificationSettingsRequest(BaseModel):
    email_daily_enabled: bool | None = None
    email_weekly_enabled: bool | None = None
    date_only_reminder_time: time | None = None


def _response(
    preferences: NotificationPreferencesRecord,
    *,
    timezone: str,
) -> NotificationSettingsResponse:
    return NotificationSettingsResponse(
        email_daily_enabled=preferences.email_daily_enabled,
        email_weekly_enabled=preferences.email_weekly_enabled,
        date_only_reminder_time=preferences.date_only_reminder_time,
        timezone=timezone,
    )


def _reconcile_task_reminders(
    *,
    connection,
    user_id: str,
    timezone: str,
    settings: Settings,
) -> None:
    apple = get_installation(connection, user_id) if ApplePush(settings).available else None
    should_notify = bool(apple is not None and apple.task_alerts)
    if not should_notify:
        cancel_pending_reminders_for_user(connection, user_id=user_id)
        return
    now = datetime.now(UTC)
    for task in list_open_tasks_with_reminders(connection, user_id=user_id):
        TaskService._sync_task_reminder(
            connection,
            settings=settings,
            user_id=user_id,
            task=task,
            user_timezone=timezone,
            now=now,
            preserve_sent=True,
        )


@router.get("", response_model=NotificationSettingsResponse)
def get_notification_settings(
    session_context: SessionDep,
    settings: Annotated[Settings, Depends(get_settings)],
) -> NotificationSettingsResponse:
    with user_connection_scope(
        settings.database_url, user_id=session_context.user.id
    ) as connection:
        preferences = get_notification_preferences(connection, user_id=session_context.user.id)
    return _response(
        preferences,
        timezone=session_context.user.timezone,
    )


@router.patch("", response_model=NotificationSettingsResponse)
def update_notification_settings(
    payload: UpdateNotificationSettingsRequest,
    session_context: CsrfSessionDep,
    settings: Annotated[Settings, Depends(get_settings)],
) -> NotificationSettingsResponse:
    values = payload.model_dump(exclude_none=True)
    with user_connection_scope(
        settings.database_url, user_id=session_context.user.id
    ) as connection:
        preferences = update_notification_preferences(
            connection,
            user_id=session_context.user.id,
            values=values,
        )
        _reconcile_task_reminders(
            connection=connection,
            user_id=session_context.user.id,
            timezone=session_context.user.timezone,
            settings=settings,
        )
    return _response(
        preferences,
        timezone=session_context.user.timezone,
    )
