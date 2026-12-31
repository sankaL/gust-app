from __future__ import annotations

import base64
import json
import uuid
from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta
from typing import Literal

import sqlalchemy as sa
from sqlalchemy.engine import Connection

from app.db.schema import (
    allowed_users,
    captures,
    digest_dispatches,
    extracted_tasks,
    groups,
    notification_preferences,
    rate_limit_counters,
    reminders,
    subtasks,
    tasks,
    users,
)

CURRENT_TIMESTAMP = sa.text("CURRENT_TIMESTAMP")


def normalize_email(email: str) -> str:
    return email.strip().lower()


@dataclass
class UserRecord:
    id: str
    email: str
    display_name: str | None
    timezone: str


@dataclass
class GroupRecord:
    id: str
    user_id: str
    name: str
    description: str | None
    is_system: bool
    system_key: str | None


@dataclass
class GroupSummaryRecord(GroupRecord):
    open_task_count: int
    completed_task_count: int


@dataclass
class GroupContextRecord(GroupRecord):
    recent_task_titles: list[str]


@dataclass
class CaptureRecord:
    id: str
    user_id: str
    input_type: str
    status: str
    source_text: str | None
    transcript_text: str | None
    transcript_edited_text: str | None
    transcription_provider: str | None
    transcription_latency_ms: int | None
    extraction_attempt_count: int
    tasks_created_count: int
    tasks_skipped_count: int
    error_code: str | None
    expires_at: datetime
    client_capture_id: str | None = None
    payload_fingerprint: str | None = None
    ai_selection: dict[str, str] | None = None
    processing_finished: bool = False
    transcription_model: str | None = None
    transcription_fallback_reason: str | None = None


@dataclass
class TaskRecord:
    id: str
    user_id: str
    group_id: str
    capture_id: str | None
    series_id: str | None
    title: str
    description: str | None
    status: str
    needs_review: bool
    due_date: date | None
    reminder_at: datetime | None
    reminder_date: date | None
    reminder_offset_minutes: int | None
    recurrence_frequency: str | None
    recurrence_interval: int | None
    recurrence_weekday: int | None
    recurrence_day_of_month: int | None
    recurrence_month: int | None
    completed_at: datetime | None
    deleted_at: datetime | None
    created_at: datetime
    updated_at: datetime
    subtask_count: int = 0


@dataclass
class TaskWithGroupRecord:
    task: TaskRecord
    group: GroupRecord


@dataclass
class SubtaskRecord:
    id: str
    task_id: str
    user_id: str
    title: str
    is_completed: bool
    completed_at: datetime | None
    created_at: datetime
    updated_at: datetime


@dataclass
class ReminderRecord:
    id: str
    user_id: str
    task_id: str
    scheduled_for: datetime
    next_attempt_at: datetime | None
    status: str
    idempotency_key: str
    claim_token: str | None
    claimed_at: datetime | None
    claim_expires_at: datetime | None
    send_attempt_count: int
    last_error_code: str | None
    provider_message_id: str | None
    sent_at: datetime | None
    cancelled_at: datetime | None


@dataclass
class DigestDispatchRecord:
    id: str
    user_id: str
    digest_type: str
    channel: str
    period_start_date: date
    period_end_date: date
    status: str
    idempotency_key: str
    provider_message_id: str | None
    last_error_code: str | None
    attempted_at: datetime | None
    retry_payload: dict[str, str] | None = None


@dataclass
class DigestTaskRecord:
    id: str
    title: str
    due_date: date | None
    completed_at: datetime | None
    group_name: str
    recurrence_frequency: str | None
    recurrence_weekday: int | None
    recurrence_day_of_month: int | None


@dataclass
class ExtractedTaskRecord:
    id: str
    user_id: str
    capture_id: str
    title: str
    description: str | None
    group_id: str
    group_name: str | None
    due_date: date | None
    reminder_at: datetime | None
    reminder_date: date | None
    recurrence_frequency: str | None
    recurrence_weekday: int | None
    recurrence_day_of_month: int | None
    recurrence_month: int | None
    top_confidence: float
    needs_review: bool
    status: str
    subtask_titles: list[str]
    created_at: datetime
    updated_at: datetime


@dataclass
class SessionContext:
    user: UserRecord
    inbox_group_id: str


class EmailNotAllowedLookupError(Exception):
    """Raised when a session lookup finds an email outside allowed_users."""


@dataclass
class NotificationPreferencesRecord:
    user_id: str
    email_daily_enabled: bool
    email_weekly_enabled: bool
    pushover_enabled: bool
    pushover_task_reminders_enabled: bool
    pushover_daily_digest_enabled: bool
    pushover_weekly_digest_enabled: bool
    date_only_reminder_time: time
    pushover_user_key_encrypted: str | None
    pushover_user_key_hint: str | None
    pushover_verified_at: datetime | None
    pushover_connection_error_code: str | None


def _row_to_user(row: sa.Row) -> UserRecord:
    return UserRecord(
        id=str(row.id),
        email=row.email,
        display_name=row.display_name,
        timezone=row.timezone,
    )


def _row_to_group(row: sa.Row) -> GroupRecord:
    return GroupRecord(
        id=str(row.id),
        user_id=str(row.user_id),
        name=row.name,
        description=row.description,
        is_system=bool(row.is_system),
        system_key=row.system_key,
    )


def _row_to_group_summary(row: sa.Row) -> GroupSummaryRecord:
    return GroupSummaryRecord(
        id=str(row.id),
        user_id=str(row.user_id),
        name=row.name,
        description=row.description,
        is_system=bool(row.is_system),
        system_key=row.system_key,
        open_task_count=int(row.open_task_count),
        completed_task_count=int(row.completed_task_count),
    )


def _row_to_capture(row: sa.Row) -> CaptureRecord:
    return CaptureRecord(
        id=str(row.id),
        user_id=str(row.user_id),
        input_type=row.input_type,
        status=row.status,
        source_text=row.source_text,
        transcript_text=row.transcript_text,
        transcript_edited_text=row.transcript_edited_text,
        transcription_provider=row.transcription_provider,
        transcription_latency_ms=row.transcription_latency_ms,
        extraction_attempt_count=int(row.extraction_attempt_count),
        tasks_created_count=int(row.tasks_created_count),
        tasks_skipped_count=int(row.tasks_skipped_count),
        error_code=row.error_code,
        expires_at=row.expires_at,
        client_capture_id=row.client_capture_id,
        payload_fingerprint=row.payload_fingerprint,
        ai_selection=row.ai_selection,
        processing_finished=row.processing_finished,
        transcription_model=row.transcription_model,
        transcription_fallback_reason=row.transcription_fallback_reason,
    )


def _row_to_task(row: sa.Row) -> TaskRecord:
    return TaskRecord(
        id=str(row.id),
        user_id=str(row.user_id),
        group_id=str(row.group_id),
        capture_id=str(row.capture_id) if row.capture_id is not None else None,
        series_id=str(row.series_id) if row.series_id is not None else None,
        title=row.title,
        description=row.description,
        status=row.status,
        needs_review=bool(row.needs_review),
        due_date=row.due_date,
        reminder_at=row.reminder_at,
        reminder_date=row.reminder_date,
        reminder_offset_minutes=row.reminder_offset_minutes,
        recurrence_frequency=row.recurrence_frequency,
        recurrence_interval=row.recurrence_interval,
        recurrence_weekday=row.recurrence_weekday,
        recurrence_day_of_month=row.recurrence_day_of_month,
        recurrence_month=row.recurrence_month,
        completed_at=row.completed_at,
        deleted_at=row.deleted_at,
        created_at=row.created_at,
        updated_at=row.updated_at,
        subtask_count=int(row.subtask_count)
        if hasattr(row, "subtask_count") and row.subtask_count is not None
        else 0,
    )


def _row_to_joined_group(row: sa.Row) -> GroupRecord:
    return GroupRecord(
        id=str(row.joined_group_id),
        user_id=str(row.joined_group_user_id),
        name=row.joined_group_name,
        description=row.joined_group_description,
        is_system=bool(row.joined_group_is_system),
        system_key=row.joined_group_system_key,
    )


def _row_to_subtask(row: sa.Row) -> SubtaskRecord:
    return SubtaskRecord(
        id=str(row.id),
        task_id=str(row.task_id),
        user_id=str(row.user_id),
        title=row.title,
        is_completed=bool(row.is_completed),
        completed_at=row.completed_at,
        created_at=row.created_at,
        updated_at=row.updated_at,
    )


def _row_to_reminder(row: sa.Row) -> ReminderRecord:
    return ReminderRecord(
        id=str(row.id),
        user_id=str(row.user_id),
        task_id=str(row.task_id),
        scheduled_for=row.scheduled_for,
        next_attempt_at=row.next_attempt_at,
        status=row.status,
        idempotency_key=row.idempotency_key,
        claim_token=str(row.claim_token) if row.claim_token is not None else None,
        claimed_at=row.claimed_at,
        claim_expires_at=row.claim_expires_at,
        send_attempt_count=int(row.send_attempt_count),
        last_error_code=row.last_error_code,
        provider_message_id=row.provider_message_id,
        sent_at=row.sent_at,
        cancelled_at=row.cancelled_at,
    )


def _row_to_digest_dispatch(row: sa.Row) -> DigestDispatchRecord:
    return DigestDispatchRecord(
        id=str(row.id),
        user_id=str(row.user_id),
        digest_type=row.digest_type,
        channel=row.channel,
        period_start_date=row.period_start_date,
        period_end_date=row.period_end_date,
        status=row.status,
        idempotency_key=row.idempotency_key,
        provider_message_id=row.provider_message_id,
        last_error_code=row.last_error_code,
        attempted_at=row.attempted_at,
        retry_payload=row.retry_payload,
    )


def _row_to_digest_task(row: sa.Row) -> DigestTaskRecord:
    return DigestTaskRecord(
        id=str(row.id),
        title=row.title,
        due_date=row.due_date,
        completed_at=row.completed_at,
        group_name=row.group_name,
        recurrence_frequency=row.recurrence_frequency,
        recurrence_weekday=row.recurrence_weekday,
        recurrence_day_of_month=row.recurrence_day_of_month,
    )


def _row_to_extracted_task(row: sa.Row) -> ExtractedTaskRecord:
    raw_subtasks = row.subtask_titles
    subtask_titles = [str(t) for t in raw_subtasks] if isinstance(raw_subtasks, list) else []
    return ExtractedTaskRecord(
        id=str(row.id),
        user_id=str(row.user_id),
        capture_id=str(row.capture_id),
        title=row.title,
        description=row.description,
        group_id=str(row.group_id),
        group_name=row.group_name,
        due_date=row.due_date,
        reminder_at=row.reminder_at,
        reminder_date=row.reminder_date,
        recurrence_frequency=row.recurrence_frequency,
        recurrence_weekday=row.recurrence_weekday,
        recurrence_day_of_month=row.recurrence_day_of_month,
        recurrence_month=row.recurrence_month,
        top_confidence=float(row.top_confidence),
        needs_review=bool(row.needs_review),
        status=row.status,
        subtask_titles=subtask_titles,
        created_at=row.created_at,
        updated_at=row.updated_at,
    )


def _row_to_notification_preferences(row: sa.Row) -> NotificationPreferencesRecord:
    return NotificationPreferencesRecord(
        user_id=str(row.user_id),
        email_daily_enabled=bool(row.email_daily_enabled),
        email_weekly_enabled=bool(row.email_weekly_enabled),
        pushover_enabled=bool(row.pushover_enabled),
        pushover_task_reminders_enabled=bool(row.pushover_task_reminders_enabled),
        pushover_daily_digest_enabled=bool(row.pushover_daily_digest_enabled),
        pushover_weekly_digest_enabled=bool(row.pushover_weekly_digest_enabled),
        date_only_reminder_time=row.date_only_reminder_time,
        pushover_user_key_encrypted=row.pushover_user_key_encrypted,
        pushover_user_key_hint=row.pushover_user_key_hint,
        pushover_verified_at=row.pushover_verified_at,
        pushover_connection_error_code=row.pushover_connection_error_code,
    )


def upsert_user(
    connection: Connection,
    *,
    user_id: str,
    email: str,
    display_name: str | None,
    timezone: str,
) -> UserRecord:
    dialect_name = connection.dialect.name
    values = {
        "id": user_id,
        "email": email,
        "display_name": display_name,
        "timezone": timezone,
    }

    if dialect_name == "sqlite":
        insert_stmt = sa.dialects.sqlite.insert(users).values(**values)
        statement = insert_stmt.on_conflict_do_update(
            index_elements=[users.c.id],
            set_={
                "email": email,
                "display_name": display_name,
                "timezone": timezone,
                "updated_at": CURRENT_TIMESTAMP,
            },
        )
    else:
        insert_stmt = sa.dialects.postgresql.insert(users).values(**values)
        statement = insert_stmt.on_conflict_do_update(
            index_elements=[users.c.id],
            set_={
                "email": email,
                "display_name": display_name,
                "timezone": timezone,
                "updated_at": CURRENT_TIMESTAMP,
            },
        )

    connection.execute(statement)
    ensure_notification_preferences(connection, user_id=user_id)
    row = connection.execute(sa.select(users).where(users.c.id == user_id)).one()
    return _row_to_user(row)


def get_user(connection: Connection, user_id: str) -> UserRecord | None:
    row = connection.execute(sa.select(users).where(users.c.id == user_id)).first()
    if row is None:
        return None
    return _row_to_user(row)


def ensure_notification_preferences(
    connection: Connection,
    *,
    user_id: str,
) -> NotificationPreferencesRecord:
    values = {"user_id": user_id}
    if connection.dialect.name == "sqlite":
        statement = sa.dialects.sqlite.insert(notification_preferences).values(**values)
    else:
        statement = sa.dialects.postgresql.insert(notification_preferences).values(**values)
    connection.execute(
        statement.on_conflict_do_nothing(index_elements=[notification_preferences.c.user_id])
    )
    row = connection.execute(
        sa.select(notification_preferences).where(notification_preferences.c.user_id == user_id)
    ).one()
    return _row_to_notification_preferences(row)


def get_notification_preferences(
    connection: Connection,
    *,
    user_id: str,
) -> NotificationPreferencesRecord:
    return ensure_notification_preferences(connection, user_id=user_id)


def update_notification_preferences(
    connection: Connection,
    *,
    user_id: str,
    values: dict[str, object],
) -> NotificationPreferencesRecord:
    ensure_notification_preferences(connection, user_id=user_id)
    if values:
        connection.execute(
            notification_preferences.update()
            .where(notification_preferences.c.user_id == user_id)
            .values(**values, updated_at=CURRENT_TIMESTAMP)
        )
    return get_notification_preferences(connection, user_id=user_id)


def cancel_pending_reminders_for_user(connection: Connection, *, user_id: str) -> int:
    result = connection.execute(
        reminders.update()
        .where(
            reminders.c.user_id == user_id,
            reminders.c.status.in_(["pending", "claimed"]),
        )
        .values(
            status="cancelled",
            claim_token=None,
            claimed_at=None,
            claim_expires_at=None,
            cancelled_at=CURRENT_TIMESTAMP,
            updated_at=CURRENT_TIMESTAMP,
        )
    )
    return int(result.rowcount or 0)


def is_email_allowed(connection: Connection, *, email: str) -> bool:
    normalized_email = normalize_email(email)
    row = connection.execute(
        sa.select(allowed_users.c.email).where(
            sa.func.lower(sa.func.trim(allowed_users.c.email)) == normalized_email
        )
    ).first()
    return row is not None


def list_users(connection: Connection) -> list[UserRecord]:
    rows = connection.execute(
        sa.select(users)
        .where(users.c.email.is_not(None))
        .order_by(users.c.created_at.asc(), users.c.id.asc())
    ).fetchall()
    return [_row_to_user(row) for row in rows]


def list_open_tasks_due_on_date(
    connection: Connection,
    *,
    user_id: str,
    due_date: date,
) -> list[DigestTaskRecord]:
    rows = connection.execute(
        sa.select(
            tasks.c.id,
            tasks.c.title,
            tasks.c.due_date,
            tasks.c.completed_at,
            groups.c.name.label("group_name"),
            tasks.c.recurrence_frequency,
            tasks.c.recurrence_weekday,
            tasks.c.recurrence_day_of_month,
        )
        .select_from(tasks.join(groups, groups.c.id == tasks.c.group_id))
        .where(
            tasks.c.user_id == user_id,
            tasks.c.status == "open",
            tasks.c.deleted_at.is_(None),
            tasks.c.due_date == due_date,
        )
        .order_by(sa.func.lower(groups.c.name), tasks.c.created_at.asc(), tasks.c.id.asc())
    ).fetchall()
    return [_row_to_digest_task(row) for row in rows]


def list_open_tasks_overdue_before_date(
    connection: Connection,
    *,
    user_id: str,
    due_date: date,
) -> list[DigestTaskRecord]:
    rows = connection.execute(
        sa.select(
            tasks.c.id,
            tasks.c.title,
            tasks.c.due_date,
            tasks.c.completed_at,
            groups.c.name.label("group_name"),
            tasks.c.recurrence_frequency,
            tasks.c.recurrence_weekday,
            tasks.c.recurrence_day_of_month,
        )
        .select_from(tasks.join(groups, groups.c.id == tasks.c.group_id))
        .where(
            tasks.c.user_id == user_id,
            tasks.c.status == "open",
            tasks.c.deleted_at.is_(None),
            tasks.c.due_date.is_not(None),
            tasks.c.due_date < due_date,
        )
        .order_by(
            tasks.c.due_date.asc(),
            sa.func.lower(groups.c.name),
            tasks.c.created_at.asc(),
            tasks.c.id.asc(),
        )
    ).fetchall()
    return [_row_to_digest_task(row) for row in rows]


def list_completed_tasks_between(
    connection: Connection,
    *,
    user_id: str,
    completed_start: datetime,
    completed_end: datetime,
) -> list[DigestTaskRecord]:
    rows = connection.execute(
        sa.select(
            tasks.c.id,
            tasks.c.title,
            tasks.c.due_date,
            tasks.c.completed_at,
            groups.c.name.label("group_name"),
            tasks.c.recurrence_frequency,
            tasks.c.recurrence_weekday,
            tasks.c.recurrence_day_of_month,
        )
        .select_from(tasks.join(groups, groups.c.id == tasks.c.group_id))
        .where(
            tasks.c.user_id == user_id,
            tasks.c.status == "completed",
            tasks.c.completed_at.is_not(None),
            tasks.c.completed_at >= completed_start,
            tasks.c.completed_at <= completed_end,
            tasks.c.deleted_at.is_(None),
        )
        .order_by(tasks.c.completed_at.desc(), sa.func.lower(groups.c.name), tasks.c.id.asc())
    ).fetchall()
    return [_row_to_digest_task(row) for row in rows]


def list_open_tasks_due_between_dates(
    connection: Connection,
    *,
    user_id: str,
    due_date_start: date,
    due_date_end: date,
) -> list[DigestTaskRecord]:
    rows = connection.execute(
        sa.select(
            tasks.c.id,
            tasks.c.title,
            tasks.c.due_date,
            tasks.c.completed_at,
            groups.c.name.label("group_name"),
            tasks.c.recurrence_frequency,
            tasks.c.recurrence_weekday,
            tasks.c.recurrence_day_of_month,
        )
        .select_from(tasks.join(groups, groups.c.id == tasks.c.group_id))
        .where(
            tasks.c.user_id == user_id,
            tasks.c.status == "open",
            tasks.c.deleted_at.is_(None),
            tasks.c.due_date.is_not(None),
            tasks.c.due_date >= due_date_start,
            tasks.c.due_date <= due_date_end,
        )
        .order_by(
            tasks.c.due_date.asc(),
            sa.func.lower(groups.c.name),
            tasks.c.created_at.asc(),
            tasks.c.id.asc(),
        )
    ).fetchall()
    return [_row_to_digest_task(row) for row in rows]


def list_open_tasks_without_due_date(
    connection: Connection,
    *,
    user_id: str,
    limit: int,
) -> list[DigestTaskRecord]:
    rows = connection.execute(
        sa.select(
            tasks.c.id,
            tasks.c.title,
            tasks.c.due_date,
            tasks.c.completed_at,
            groups.c.name.label("group_name"),
            tasks.c.recurrence_frequency,
            tasks.c.recurrence_weekday,
            tasks.c.recurrence_day_of_month,
        )
        .select_from(tasks.join(groups, groups.c.id == tasks.c.group_id))
        .where(
            tasks.c.user_id == user_id,
            tasks.c.status == "open",
            tasks.c.deleted_at.is_(None),
            tasks.c.due_date.is_(None),
        )
        .order_by(tasks.c.created_at.desc(), tasks.c.id.asc())
        .limit(limit)
    ).fetchall()
    return [_row_to_digest_task(row) for row in rows]


def update_user_timezone(
    connection: Connection,
    *,
    user_id: str,
    timezone: str,
) -> UserRecord | None:
    connection.execute(
        users.update()
        .where(users.c.id == user_id)
        .values(timezone=timezone, updated_at=CURRENT_TIMESTAMP)
    )
    return get_user(connection, user_id)


def ensure_inbox_group(connection: Connection, *, user_id: str) -> GroupRecord:
    existing = connection.execute(
        sa.select(groups).where(
            groups.c.user_id == user_id,
            groups.c.system_key == "inbox",
        )
    ).first()
    if existing is None:
        group_id = str(uuid.uuid4())
        connection.execute(
            groups.insert().values(
                id=group_id,
                user_id=user_id,
                name="Inbox",
                description=None,
                is_system=True,
                system_key="inbox",
            )
        )
        existing = connection.execute(sa.select(groups).where(groups.c.id == group_id)).one()

    return _row_to_group(existing)


def get_session_context(
    connection: Connection,
    user_id: str,
    *,
    allowed_email: str | None = None,
) -> SessionContext | None:
    columns: list[sa.ColumnElement[object] | sa.Table] = [
        users,
        groups.c.id.label("inbox_group_id"),
    ]
    if allowed_email is not None:
        normalized_email = normalize_email(allowed_email)
        columns.append(
            sa.exists(
                sa.select(sa.literal(1)).where(
                    sa.func.lower(sa.func.trim(allowed_users.c.email)) == normalized_email
                )
            ).label("email_allowed")
        )

    row = connection.execute(
        sa.select(*columns)
        .outerjoin(
            groups,
            sa.and_(groups.c.user_id == users.c.id, groups.c.system_key == "inbox"),
        )
        .where(users.c.id == user_id)
    ).first()

    if row is None:
        if allowed_email is not None and not is_email_allowed(connection, email=allowed_email):
            raise EmailNotAllowedLookupError()
        return None

    if allowed_email is not None and not bool(row.email_allowed):
        raise EmailNotAllowedLookupError()

    user = _row_to_user(row)
    inbox_group_id = (
        str(row.inbox_group_id)
        if row.inbox_group_id is not None
        else ensure_inbox_group(connection, user_id=user_id).id
    )
    return SessionContext(user=user, inbox_group_id=inbox_group_id)


def get_group(connection: Connection, *, user_id: str, group_id: str) -> GroupRecord | None:
    row = connection.execute(
        sa.select(groups).where(groups.c.id == group_id, groups.c.user_id == user_id)
    ).first()
    if row is None:
        return None
    return _row_to_group(row)


def list_groups_with_counts(connection: Connection, *, user_id: str) -> list[GroupSummaryRecord]:
    open_task_count = (
        sa.select(
            tasks.c.group_id.label("group_id"),
            sa.func.count(tasks.c.id).label("open_task_count"),
        )
        .where(
            tasks.c.user_id == user_id,
            tasks.c.status == "open",
            tasks.c.deleted_at.is_(None),
        )
        .group_by(tasks.c.group_id)
        .subquery()
    )

    completed_task_count = (
        sa.select(
            tasks.c.group_id.label("group_id"),
            sa.func.count(tasks.c.id).label("completed_task_count"),
        )
        .where(
            tasks.c.user_id == user_id,
            tasks.c.status == "completed",
            tasks.c.deleted_at.is_(None),
        )
        .group_by(tasks.c.group_id)
        .subquery()
    )

    rows = connection.execute(
        sa.select(
            groups,
            sa.func.coalesce(open_task_count.c.open_task_count, 0).label("open_task_count"),
            sa.func.coalesce(completed_task_count.c.completed_task_count, 0).label(
                "completed_task_count"
            ),
        )
        .outerjoin(open_task_count, open_task_count.c.group_id == groups.c.id)
        .outerjoin(completed_task_count, completed_task_count.c.group_id == groups.c.id)
        .where(groups.c.user_id == user_id)
        .order_by(groups.c.is_system.desc(), sa.func.lower(groups.c.name))
    ).fetchall()
    return [_row_to_group_summary(row) for row in rows]


def create_group(
    connection: Connection,
    *,
    user_id: str,
    name: str,
    description: str | None,
) -> GroupRecord:
    group_id = str(uuid.uuid4())
    connection.execute(
        groups.insert().values(
            id=group_id,
            user_id=user_id,
            name=name,
            description=description,
            is_system=False,
            system_key=None,
        )
    )
    row = connection.execute(sa.select(groups).where(groups.c.id == group_id)).one()
    return _row_to_group(row)


def update_group(
    connection: Connection,
    *,
    user_id: str,
    group_id: str,
    values: dict[str, object],
) -> GroupRecord | None:
    update_values = {**values, "updated_at": CURRENT_TIMESTAMP}
    connection.execute(
        groups.update()
        .where(groups.c.id == group_id, groups.c.user_id == user_id)
        .values(**update_values)
    )
    return get_group(connection, user_id=user_id, group_id=group_id)


def delete_group(connection: Connection, *, user_id: str, group_id: str) -> None:
    result = connection.execute(
        groups.delete().where(groups.c.id == group_id, groups.c.user_id == user_id)
    )
    if int(result.rowcount or 0) == 0:
        raise LookupError("Group not found.")


def create_capture(
    connection: Connection,
    *,
    user_id: str,
    input_type: str,
    status: str,
    expires_at: datetime,
    source_text: str | None = None,
    transcript_text: str | None = None,
    transcript_edited_text: str | None = None,
    transcription_provider: str | None = None,
    transcription_latency_ms: int | None = None,
    error_code: str | None = None,
    client_capture_id: str | None = None,
    payload_fingerprint: str | None = None,
    ai_selection: dict[str, str] | None = None,
) -> CaptureRecord:
    capture_id = str(uuid.uuid4())
    connection.execute(
        captures.insert().values(
            id=capture_id,
            user_id=user_id,
            input_type=input_type,
            status=status,
            source_text=source_text,
            transcript_text=transcript_text,
            transcript_edited_text=transcript_edited_text,
            transcription_provider=transcription_provider,
            transcription_latency_ms=transcription_latency_ms,
            error_code=error_code,
            client_capture_id=client_capture_id,
            payload_fingerprint=payload_fingerprint,
            ai_selection=ai_selection,
            expires_at=expires_at,
        )
    )
    row = connection.execute(sa.select(captures).where(captures.c.id == capture_id)).one()
    return _row_to_capture(row)


def get_client_capture(
    connection: Connection, *, user_id: str, client_capture_id: str
) -> CaptureRecord | None:
    row = connection.execute(
        sa.select(captures).where(
            captures.c.user_id == user_id, captures.c.client_capture_id == client_capture_id
        )
    ).first()
    return _row_to_capture(row) if row else None


def get_capture(
    connection: Connection,
    *,
    user_id: str,
    capture_id: str,
) -> CaptureRecord | None:
    row = connection.execute(
        sa.select(captures).where(captures.c.id == capture_id, captures.c.user_id == user_id)
    ).first()
    if row is None:
        return None
    return _row_to_capture(row)


def update_capture(
    connection: Connection,
    *,
    user_id: str,
    capture_id: str,
    status: str | None = None,
    source_text: str | None = None,
    transcript_text: str | None = None,
    transcript_edited_text: str | None = None,
    transcription_provider: str | None = None,
    transcription_latency_ms: int | None = None,
    transcription_model: str | None = None,
    transcription_fallback_reason: str | None = None,
    transcription_request_count: int | None = None,
    transcription_cost_usd: float | None = None,
    audio_duration_ms: int | None = None,
    extraction_attempt_count: int | None = None,
    tasks_created_count: int | None = None,
    tasks_skipped_count: int | None = None,
    error_code: str | None = None,
    processing_finished: bool | None = None,
) -> CaptureRecord | None:
    updates = {
        "status": status,
        "source_text": source_text,
        "transcript_text": transcript_text,
        "transcript_edited_text": transcript_edited_text,
        "transcription_provider": transcription_provider,
        "transcription_latency_ms": transcription_latency_ms,
        "transcription_model": transcription_model,
        "transcription_fallback_reason": transcription_fallback_reason,
        "transcription_request_count": transcription_request_count,
        "transcription_cost_usd": transcription_cost_usd,
        "audio_duration_ms": audio_duration_ms,
        "extraction_attempt_count": extraction_attempt_count,
        "tasks_created_count": tasks_created_count,
        "tasks_skipped_count": tasks_skipped_count,
        "processing_finished": processing_finished,
    }
    values = {key: value for key, value in updates.items() if value is not None}
    values.update(updated_at=CURRENT_TIMESTAMP, error_code=error_code)

    connection.execute(
        captures.update()
        .where(captures.c.id == capture_id, captures.c.user_id == user_id)
        .values(**values)
    )
    return get_capture(connection, user_id=user_id, capture_id=capture_id)


def list_groups_with_recent_tasks(
    connection: Connection,
    *,
    user_id: str,
    limit_per_group: int = 5,
) -> list[GroupContextRecord]:
    ranked_recent_tasks = (
        sa.select(
            tasks.c.group_id.label("group_id"),
            tasks.c.title.label("recent_task_title"),
            sa.func.row_number()
            .over(
                partition_by=tasks.c.group_id,
                order_by=(tasks.c.created_at.desc(), tasks.c.id.desc()),
            )
            .label("recent_rank"),
        )
        .where(
            tasks.c.user_id == user_id,
            tasks.c.status == "open",
            tasks.c.deleted_at.is_(None),
        )
        .subquery()
    )

    rows = connection.execute(
        sa.select(
            groups.c.id,
            groups.c.user_id,
            groups.c.name,
            groups.c.description,
            groups.c.is_system,
            groups.c.system_key,
            ranked_recent_tasks.c.recent_task_title,
            ranked_recent_tasks.c.recent_rank,
        )
        .outerjoin(
            ranked_recent_tasks,
            sa.and_(
                ranked_recent_tasks.c.group_id == groups.c.id,
                ranked_recent_tasks.c.recent_rank <= limit_per_group,
            ),
        )
        .where(groups.c.user_id == user_id)
        .order_by(
            groups.c.is_system.desc(),
            sa.func.lower(groups.c.name),
            ranked_recent_tasks.c.recent_rank.asc(),
        )
    ).fetchall()

    grouped: dict[str, GroupContextRecord] = {}
    ordered_group_ids: list[str] = []
    for row in rows:
        group_id = str(row.id)
        if group_id not in grouped:
            grouped[group_id] = GroupContextRecord(
                id=group_id,
                user_id=str(row.user_id),
                name=row.name,
                description=row.description,
                is_system=bool(row.is_system),
                system_key=row.system_key,
                recent_task_titles=[],
            )
            ordered_group_ids.append(group_id)

        if row.recent_task_title is not None:
            grouped[group_id].recent_task_titles.append(row.recent_task_title)

    return [grouped[group_id] for group_id in ordered_group_ids]


def get_task(connection: Connection, *, user_id: str, task_id: str) -> TaskRecord | None:
    row = connection.execute(
        sa.select(tasks).where(tasks.c.id == task_id, tasks.c.user_id == user_id)
    ).first()
    if row is None:
        return None
    return _row_to_task(row)


def _task_list_conditions(
    *,
    user_id: str,
    group_id: str | None,
    status: str,
    include_deleted: bool,
    search_query: str | None,
    completed_start: datetime | None,
    completed_end: datetime | None,
    due_start: date | None = None,
    due_end: date | None = None,
    no_due_date: bool = False,
) -> list[object]:
    conditions = [tasks.c.user_id == user_id, tasks.c.status == status]
    if no_due_date:
        conditions.append(tasks.c.due_date.is_(None))
    else:
        if due_start is not None:
            conditions.append(tasks.c.due_date >= due_start)
        if due_end is not None:
            conditions.append(tasks.c.due_date <= due_end)
    if group_id is not None and group_id != "all":
        conditions.append(tasks.c.group_id == group_id)
    if not include_deleted:
        conditions.append(tasks.c.deleted_at.is_(None))
    if search_query:
        escaped_query = search_query.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
        pattern = f"%{escaped_query}%"
        conditions.append(
            sa.or_(
                tasks.c.title.ilike(pattern, escape="\\"),
                tasks.c.description.ilike(pattern, escape="\\"),
            )
        )
    if status == "completed" and completed_start is not None:
        conditions.append(tasks.c.completed_at >= completed_start)
    if status == "completed" and completed_end is not None:
        conditions.append(tasks.c.completed_at < completed_end)
    return conditions


def _task_cursor_condition(cursor: str | None) -> object | None:
    if not cursor:
        return None
    try:
        cursor_data = json.loads(base64.b64decode(cursor).decode("utf-8"))
        cursor_created_at = datetime.fromisoformat(cursor_data["created_at"])
        cursor_id = cursor_data["id"]
    except (json.JSONDecodeError, KeyError, ValueError):
        return None
    return sa.or_(
        tasks.c.created_at < cursor_created_at,
        sa.and_(tasks.c.created_at == cursor_created_at, tasks.c.id < cursor_id),
    )


def _encode_task_cursor(rows: list[object], has_more: bool) -> str | None:
    if not has_more or not rows:
        return None
    last_row = rows[-1]
    cursor_data = {"created_at": last_row.created_at.isoformat(), "id": str(last_row.id)}
    return base64.b64encode(json.dumps(cursor_data).encode("utf-8")).decode("utf-8")


def _subtask_counts(connection: Connection, *, user_id: str, task_ids: list[str]) -> dict[str, int]:
    if not task_ids:
        return {}
    count_rows = connection.execute(
        sa.select(
            subtasks.c.task_id,
            sa.func.count(subtasks.c.id).label("subtask_count"),
        )
        .where(subtasks.c.user_id == user_id, subtasks.c.task_id.in_(task_ids))
        .group_by(subtasks.c.task_id)
    ).fetchall()
    return {str(row.task_id): int(row.subtask_count) for row in count_rows}


def list_tasks(
    connection: Connection,
    *,
    user_id: str,
    group_id: str | None = None,
    status: str = "open",
    include_deleted: bool = False,
    limit: int = 50,
    cursor: str | None = None,
    search_query: str | None = None,
    completed_start: datetime | None = None,
    completed_end: datetime | None = None,
    due_start: date | None = None,
    due_end: date | None = None,
    no_due_date: bool = False,
) -> tuple[list[TaskWithGroupRecord], bool, str | None]:
    """Returns (task rows with groups, has_more, next_cursor).

    `due_start` and `due_end` are inclusive local dates. `no_due_date` keeps only undated tasks
    and ignores the due range."""
    conditions = _task_list_conditions(
        user_id=user_id,
        group_id=group_id,
        status=status,
        include_deleted=include_deleted,
        search_query=search_query,
        completed_start=completed_start,
        completed_end=completed_end,
        due_start=due_start,
        due_end=due_end,
        no_due_date=no_due_date,
    )
    cursor_condition = _task_cursor_condition(cursor)
    if cursor_condition is not None:
        conditions.append(cursor_condition)

    # Fetch limit+1 to determine if there are more results.
    # The inner join to groups keeps task/group data in the same statement snapshot.
    stmt = (
        sa.select(
            tasks,
            groups.c.id.label("joined_group_id"),
            groups.c.user_id.label("joined_group_user_id"),
            groups.c.name.label("joined_group_name"),
            groups.c.description.label("joined_group_description"),
            groups.c.is_system.label("joined_group_is_system"),
            groups.c.system_key.label("joined_group_system_key"),
        )
        .join(
            groups,
            sa.and_(groups.c.id == tasks.c.group_id, groups.c.user_id == tasks.c.user_id),
        )
        .where(*conditions)
        .order_by(tasks.c.created_at.desc(), tasks.c.id.desc())
        .limit(limit + 1)
    )
    rows = connection.execute(stmt).fetchall()

    has_more = len(rows) > limit
    if has_more:
        rows = rows[:limit]

    task_ids = [str(row.id) for row in rows]
    subtask_counts_by_task_id = _subtask_counts(connection, user_id=user_id, task_ids=task_ids)

    task_rows: list[TaskWithGroupRecord] = []
    for row in rows:
        task = _row_to_task(row)
        task.subtask_count = subtask_counts_by_task_id.get(task.id, 0)
        task_rows.append(TaskWithGroupRecord(task=task, group=_row_to_joined_group(row)))

    return task_rows, has_more, _encode_task_cursor(rows, has_more)


def get_open_task_in_series(
    connection: Connection,
    *,
    user_id: str,
    series_id: str,
    exclude_task_id: str | None = None,
) -> TaskRecord | None:
    conditions = [
        tasks.c.user_id == user_id,
        tasks.c.series_id == series_id,
        tasks.c.status == "open",
        tasks.c.deleted_at.is_(None),
    ]
    if exclude_task_id is not None:
        conditions.append(tasks.c.id != exclude_task_id)
    row = connection.execute(
        sa.select(tasks).where(*conditions).order_by(tasks.c.created_at.desc()).limit(1)
    ).first()
    if row is None:
        return None
    return _row_to_task(row)


def list_open_tasks_in_series(
    connection: Connection,
    *,
    user_id: str,
    series_id: str,
    exclude_task_id: str | None = None,
) -> list[TaskRecord]:
    conditions = [
        tasks.c.user_id == user_id,
        tasks.c.series_id == series_id,
        tasks.c.status == "open",
        tasks.c.deleted_at.is_(None),
    ]
    if exclude_task_id is not None:
        conditions.append(tasks.c.id != exclude_task_id)

    rows = connection.execute(
        sa.select(tasks).where(*conditions).order_by(tasks.c.created_at.desc(), tasks.c.id.desc())
    ).fetchall()
    return [_row_to_task(row) for row in rows]


def list_open_tasks_with_reminders(
    connection: Connection,
    *,
    user_id: str,
) -> list[TaskRecord]:
    rows = connection.execute(
        sa.select(tasks)
        .where(
            tasks.c.user_id == user_id,
            tasks.c.status == "open",
            tasks.c.deleted_at.is_(None),
            sa.or_(tasks.c.reminder_at.is_not(None), tasks.c.reminder_date.is_not(None)),
        )
        .order_by(tasks.c.reminder_at.asc().nulls_last(), tasks.c.reminder_date.asc().nulls_last())
    ).fetchall()
    return [_row_to_task(row) for row in rows]


def create_task(
    connection: Connection,
    *,
    user_id: str,
    group_id: str,
    capture_id: str | None,
    title: str,
    needs_review: bool,
    description: str | None = None,
    due_date: date | None = None,
    reminder_at: datetime | None = None,
    reminder_date: date | None = None,
    reminder_offset_minutes: int | None = None,
    recurrence_frequency: str | None = None,
    recurrence_interval: int | None = None,
    recurrence_weekday: int | None = None,
    recurrence_day_of_month: int | None = None,
    recurrence_month: int | None = None,
    series_id: str | None = None,
) -> TaskRecord:
    task_id = str(uuid.uuid4())
    connection.execute(
        tasks.insert().values(
            id=task_id,
            user_id=user_id,
            group_id=group_id,
            capture_id=capture_id,
            series_id=series_id,
            title=title,
            description=description,
            status="open",
            needs_review=needs_review,
            due_date=due_date,
            reminder_at=reminder_at,
            reminder_date=reminder_date,
            reminder_offset_minutes=reminder_offset_minutes,
            recurrence_frequency=recurrence_frequency,
            recurrence_interval=recurrence_interval,
            recurrence_weekday=recurrence_weekday,
            recurrence_day_of_month=recurrence_day_of_month,
            recurrence_month=recurrence_month,
        )
    )
    row = connection.execute(sa.select(tasks).where(tasks.c.id == task_id)).one()
    return _row_to_task(row)


def update_task(
    connection: Connection,
    *,
    user_id: str,
    task_id: str,
    values: dict[str, object],
) -> TaskRecord | None:
    update_values = {**values, "updated_at": CURRENT_TIMESTAMP}
    connection.execute(
        tasks.update()
        .where(tasks.c.id == task_id, tasks.c.user_id == user_id)
        .values(**update_values)
    )
    return get_task(connection, user_id=user_id, task_id=task_id)


def complete_task_if_open(
    connection: Connection,
    *,
    user_id: str,
    task_id: str,
    completed_at: datetime,
    series_id: str | None = None,
) -> TaskRecord | None:
    update_values: dict[str, object] = {
        "status": "completed",
        "completed_at": completed_at,
        "updated_at": CURRENT_TIMESTAMP,
    }
    if series_id is not None:
        update_values["series_id"] = series_id
    result = connection.execute(
        tasks.update()
        .where(
            tasks.c.id == task_id,
            tasks.c.user_id == user_id,
            tasks.c.status == "open",
            tasks.c.deleted_at.is_(None),
        )
        .values(**update_values)
    )
    if int(result.rowcount or 0) == 0:
        return None
    return get_task(connection, user_id=user_id, task_id=task_id)


def bulk_reassign_tasks(
    connection: Connection,
    *,
    user_id: str,
    source_group_id: str,
    destination_group_id: str,
) -> None:
    connection.execute(
        tasks.update()
        .where(
            tasks.c.user_id == user_id,
            tasks.c.group_id == source_group_id,
        )
        .values(
            group_id=destination_group_id,
            needs_review=False,
            updated_at=CURRENT_TIMESTAMP,
        )
    )


def list_subtasks(connection: Connection, *, user_id: str, task_id: str) -> list[SubtaskRecord]:
    rows = connection.execute(
        sa.select(subtasks)
        .where(subtasks.c.user_id == user_id, subtasks.c.task_id == task_id)
        .order_by(subtasks.c.created_at.asc(), subtasks.c.id.asc())
    ).fetchall()
    return [_row_to_subtask(row) for row in rows]


def get_subtask(
    connection: Connection,
    *,
    user_id: str,
    task_id: str,
    subtask_id: str,
) -> SubtaskRecord | None:
    row = connection.execute(
        sa.select(subtasks).where(
            subtasks.c.id == subtask_id,
            subtasks.c.user_id == user_id,
            subtasks.c.task_id == task_id,
        )
    ).first()
    if row is None:
        return None
    return _row_to_subtask(row)


def create_subtasks(
    connection: Connection,
    *,
    user_id: str,
    task_id: str,
    titles: list[str],
) -> None:
    # Postgres CURRENT_TIMESTAMP is the transaction start, so subtasks inserted together would
    # tie on created_at and come back in random ID order. One microsecond apart keeps the order
    # they were given.
    base = datetime.now(UTC)
    for index, title in enumerate(titles):
        create_subtask(
            connection,
            user_id=user_id,
            task_id=task_id,
            title=title,
            created_at=base + timedelta(microseconds=index),
        )


def create_subtask(
    connection: Connection,
    *,
    user_id: str,
    task_id: str,
    title: str,
    created_at: datetime | None = None,
) -> SubtaskRecord:
    subtask_id = str(uuid.uuid4())
    values: dict[str, object] = {
        "id": subtask_id,
        "task_id": task_id,
        "user_id": user_id,
        "title": title,
    }
    if created_at is not None:
        values["created_at"] = created_at
        values["updated_at"] = created_at
    connection.execute(subtasks.insert().values(**values))
    row = connection.execute(sa.select(subtasks).where(subtasks.c.id == subtask_id)).one()
    return _row_to_subtask(row)


def update_subtask(
    connection: Connection,
    *,
    user_id: str,
    task_id: str,
    subtask_id: str,
    values: dict[str, object],
) -> SubtaskRecord | None:
    update_values = {**values, "updated_at": CURRENT_TIMESTAMP}
    connection.execute(
        subtasks.update()
        .where(
            subtasks.c.id == subtask_id,
            subtasks.c.user_id == user_id,
            subtasks.c.task_id == task_id,
        )
        .values(**update_values)
    )
    return get_subtask(connection, user_id=user_id, task_id=task_id, subtask_id=subtask_id)


def delete_subtask(
    connection: Connection,
    *,
    user_id: str,
    task_id: str,
    subtask_id: str,
) -> None:
    connection.execute(
        subtasks.delete().where(
            subtasks.c.id == subtask_id,
            subtasks.c.user_id == user_id,
            subtasks.c.task_id == task_id,
        )
    )


def get_reminder_by_task_id(
    connection: Connection,
    *,
    user_id: str,
    task_id: str,
) -> ReminderRecord | None:
    row = connection.execute(
        sa.select(reminders).where(reminders.c.user_id == user_id, reminders.c.task_id == task_id)
    ).first()
    if row is None:
        return None
    return _row_to_reminder(row)


def get_reminder_by_id(connection: Connection, *, reminder_id: str) -> ReminderRecord | None:
    row = connection.execute(sa.select(reminders).where(reminders.c.id == reminder_id)).first()
    if row is None:
        return None
    return _row_to_reminder(row)


def get_digest_dispatch(
    connection: Connection,
    *,
    user_id: str,
    digest_type: Literal["daily", "weekly"],
    channel: Literal["email", "pushover", "apple"] = "email",
    period_start_date: date,
    period_end_date: date,
) -> DigestDispatchRecord | None:
    row = connection.execute(
        sa.select(digest_dispatches).where(
            digest_dispatches.c.user_id == user_id,
            digest_dispatches.c.digest_type == digest_type,
            digest_dispatches.c.channel == channel,
            digest_dispatches.c.period_start_date == period_start_date,
            digest_dispatches.c.period_end_date == period_end_date,
        )
    ).first()
    if row is None:
        return None
    return _row_to_digest_dispatch(row)


def upsert_digest_dispatch(
    connection: Connection,
    *,
    user_id: str,
    digest_type: Literal["daily", "weekly"],
    channel: Literal["email", "pushover", "apple"] = "email",
    period_start_date: date,
    period_end_date: date,
    status: Literal["sent", "failed", "skipped_empty"],
    idempotency_key: str,
    attempted_at: datetime,
    provider_message_id: str | None = None,
    last_error_code: str | None = None,
    retry_payload: dict[str, str] | None = None,
) -> DigestDispatchRecord:
    digest_dispatch_id = str(uuid.uuid4())
    values = {
        "id": digest_dispatch_id,
        "user_id": user_id,
        "digest_type": digest_type,
        "channel": channel,
        "period_start_date": period_start_date,
        "period_end_date": period_end_date,
        "status": status,
        "idempotency_key": idempotency_key,
        "provider_message_id": provider_message_id,
        "retry_payload": retry_payload,
        "last_error_code": last_error_code,
        "attempted_at": attempted_at,
    }

    if connection.dialect.name == "sqlite":
        insert_stmt = sa.dialects.sqlite.insert(digest_dispatches).values(**values)
    else:
        insert_stmt = sa.dialects.postgresql.insert(digest_dispatches).values(**values)

    statement = insert_stmt.on_conflict_do_update(
        index_elements=[
            digest_dispatches.c.user_id,
            digest_dispatches.c.digest_type,
            digest_dispatches.c.channel,
            digest_dispatches.c.period_start_date,
            digest_dispatches.c.period_end_date,
        ],
        set_={
            "retry_payload": retry_payload,
            "status": status,
            "idempotency_key": idempotency_key,
            "provider_message_id": provider_message_id,
            "last_error_code": last_error_code,
            "attempted_at": attempted_at,
            "updated_at": CURRENT_TIMESTAMP,
        },
    )
    connection.execute(statement)

    row = connection.execute(
        sa.select(digest_dispatches).where(
            digest_dispatches.c.user_id == user_id,
            digest_dispatches.c.digest_type == digest_type,
            digest_dispatches.c.channel == channel,
            digest_dispatches.c.period_start_date == period_start_date,
            digest_dispatches.c.period_end_date == period_end_date,
        )
    ).one()
    return _row_to_digest_dispatch(row)


def create_reminder(
    connection: Connection,
    *,
    user_id: str,
    task_id: str,
    scheduled_for: datetime,
) -> ReminderRecord:
    reminder_id = str(uuid.uuid4())
    idempotency_key = f"task:{task_id}:scheduled:{scheduled_for.isoformat()}"
    connection.execute(
        reminders.insert().values(
            id=reminder_id,
            user_id=user_id,
            task_id=task_id,
            scheduled_for=scheduled_for,
            next_attempt_at=scheduled_for,
            status="pending",
            idempotency_key=idempotency_key,
        )
    )
    row = connection.execute(sa.select(reminders).where(reminders.c.id == reminder_id)).one()
    return _row_to_reminder(row)


def requeue_expired_claims(
    connection: Connection,
    *,
    now: datetime,
) -> int:
    result = connection.execute(
        reminders.update()
        .where(
            reminders.c.status == "claimed",
            reminders.c.claim_expires_at.is_not(None),
            reminders.c.claim_expires_at <= now,
        )
        .values(
            status="pending",
            claim_token=None,
            claimed_at=None,
            claim_expires_at=None,
            updated_at=CURRENT_TIMESTAMP,
        )
    )
    return int(result.rowcount or 0)


def claim_due_reminders(
    connection: Connection,
    *,
    now: datetime,
    limit: int,
    claim_timeout_seconds: int,
) -> list[ReminderRecord]:
    claim_token = str(uuid.uuid4())
    claim_expires_at = now + timedelta(seconds=claim_timeout_seconds)

    if connection.dialect.name == "postgresql":
        connection.execute(
            sa.text(
                """
                WITH eligible AS (
                    SELECT r.id
                    FROM reminders AS r
                    JOIN tasks AS t
                      ON t.id = r.task_id
                     AND t.user_id = r.user_id
                    WHERE r.status = 'pending'
                      AND r.scheduled_for <= :now
                      AND COALESCE(r.next_attempt_at, r.scheduled_for) <= :now
                      AND t.status = 'open'
                      AND t.deleted_at IS NULL
                    ORDER BY r.scheduled_for ASC, r.id ASC
                    FOR UPDATE SKIP LOCKED
                    LIMIT :limit
                )
                UPDATE reminders AS r
                   SET status = 'claimed',
                       claim_token = :claim_token,
                       claimed_at = :now,
                       claim_expires_at = :claim_expires_at,
                       updated_at = CURRENT_TIMESTAMP
                  FROM eligible
                 WHERE r.id = eligible.id
                """
            ),
            {
                "now": now,
                "limit": limit,
                "claim_token": claim_token,
                "claim_expires_at": claim_expires_at,
            },
        )
    else:
        candidate_rows = connection.execute(
            sa.select(reminders.c.id)
            .select_from(reminders.join(tasks, tasks.c.id == reminders.c.task_id))
            .where(
                reminders.c.status == "pending",
                sa.func.coalesce(reminders.c.next_attempt_at, reminders.c.scheduled_for) <= now,
                tasks.c.status == "open",
                tasks.c.deleted_at.is_(None),
            )
            .order_by(reminders.c.scheduled_for.asc(), reminders.c.id.asc())
            .limit(limit)
        ).fetchall()
        candidate_ids = [str(row.id) for row in candidate_rows]
        if not candidate_ids:
            return []
        connection.execute(
            reminders.update()
            .where(reminders.c.id.in_(candidate_ids), reminders.c.status == "pending")
            .values(
                status="claimed",
                claim_token=claim_token,
                claimed_at=now,
                claim_expires_at=claim_expires_at,
                updated_at=CURRENT_TIMESTAMP,
            )
        )

    rows = connection.execute(
        sa.select(reminders)
        .where(reminders.c.claim_token == claim_token)
        .order_by(reminders.c.scheduled_for.asc(), reminders.c.id.asc())
    ).fetchall()
    return [_row_to_reminder(row) for row in rows]


def cancel_claimed_reminder(
    connection: Connection,
    *,
    reminder_id: str,
    claim_token: str,
) -> ReminderRecord | None:
    connection.execute(
        reminders.update()
        .where(
            reminders.c.id == reminder_id,
            reminders.c.status == "claimed",
            reminders.c.claim_token == claim_token,
        )
        .values(
            status="cancelled",
            claim_token=None,
            claimed_at=None,
            claim_expires_at=None,
            last_error_code=None,
            cancelled_at=CURRENT_TIMESTAMP,
            updated_at=CURRENT_TIMESTAMP,
        )
    )
    return get_reminder_by_id(connection, reminder_id=reminder_id)


def mark_reminder_sent(
    connection: Connection,
    *,
    reminder_id: str,
    claim_token: str,
    provider_message_id: str,
    sent_at: datetime,
) -> ReminderRecord | None:
    connection.execute(
        reminders.update()
        .where(
            reminders.c.id == reminder_id,
            reminders.c.status == "claimed",
            reminders.c.claim_token == claim_token,
        )
        .values(
            status="sent",
            claim_token=None,
            claimed_at=None,
            claim_expires_at=None,
            send_attempt_count=reminders.c.send_attempt_count + 1,
            last_error_code=None,
            provider_message_id=provider_message_id,
            sent_at=sent_at,
            updated_at=CURRENT_TIMESTAMP,
        )
    )
    return get_reminder_by_id(connection, reminder_id=reminder_id)


def requeue_claimed_reminder(
    connection: Connection,
    *,
    reminder_id: str,
    claim_token: str,
    error_code: str,
    next_attempt_at: datetime | None = None,
) -> ReminderRecord | None:
    connection.execute(
        reminders.update()
        .where(
            reminders.c.id == reminder_id,
            reminders.c.status == "claimed",
            reminders.c.claim_token == claim_token,
        )
        .values(
            status="pending",
            claim_token=None,
            claimed_at=None,
            claim_expires_at=None,
            send_attempt_count=reminders.c.send_attempt_count + 1,
            last_error_code=error_code,
            next_attempt_at=next_attempt_at or reminders.c.scheduled_for,
            updated_at=CURRENT_TIMESTAMP,
        )
    )
    return get_reminder_by_id(connection, reminder_id=reminder_id)


def fail_claimed_reminder(
    connection: Connection,
    *,
    reminder_id: str,
    claim_token: str,
    error_code: str,
) -> ReminderRecord | None:
    connection.execute(
        reminders.update()
        .where(
            reminders.c.id == reminder_id,
            reminders.c.status == "claimed",
            reminders.c.claim_token == claim_token,
        )
        .values(
            status="failed",
            claim_token=None,
            claimed_at=None,
            claim_expires_at=None,
            send_attempt_count=reminders.c.send_attempt_count + 1,
            last_error_code=error_code,
            updated_at=CURRENT_TIMESTAMP,
        )
    )
    return get_reminder_by_id(connection, reminder_id=reminder_id)


def delete_expired_captures(connection: Connection, *, now: datetime, limit: int) -> int:
    pending_review = sa.exists().where(
        extracted_tasks.c.capture_id == captures.c.id,
        extracted_tasks.c.user_id == captures.c.user_id,
        extracted_tasks.c.status == "pending",
    )
    expired = captures.c.expires_at <= now
    expired_text = (
        sa.select(captures.c.id)
        .where(
            expired,
            sa.or_(pending_review, captures.c.client_capture_id.is_not(None)),
            sa.or_(
                captures.c.transcript_text.is_not(None),
                captures.c.source_text.is_not(None),
                captures.c.transcript_edited_text.is_not(None),
            ),
        )
        .order_by(captures.c.expires_at, captures.c.id)
        .limit(limit)
    )
    connection.execute(
        captures.update()
        .where(captures.c.id.in_(expired_text))
        .values(
            transcript_text=None,
            transcript_edited_text=None,
            source_text=None,
        )
    )
    deletable = (
        sa.select(captures.c.id)
        .where(
            expired,
            ~pending_review,
            sa.or_(
                captures.c.client_capture_id.is_(None),
                captures.c.expires_at <= now - timedelta(days=30),
            ),
        )
        .order_by(captures.c.expires_at, captures.c.id)
        .limit(limit)
    )
    result = connection.execute(captures.delete().where(captures.c.id.in_(deletable)))
    return int(result.rowcount or 0)


def upsert_reminder(
    connection: Connection,
    *,
    user_id: str,
    task_id: str,
    scheduled_for: datetime,
    preserve_sent: bool = False,
) -> ReminderRecord:
    existing = get_reminder_by_task_id(connection, user_id=user_id, task_id=task_id)
    if existing is None:
        return create_reminder(
            connection,
            user_id=user_id,
            task_id=task_id,
            scheduled_for=scheduled_for,
        )

    if preserve_sent and existing.status == "sent":
        return existing

    idempotency_key = f"task:{task_id}:scheduled:{scheduled_for.isoformat()}"
    connection.execute(
        reminders.update()
        .where(reminders.c.id == existing.id, reminders.c.user_id == user_id)
        .values(
            scheduled_for=scheduled_for,
            next_attempt_at=scheduled_for,
            status="pending",
            idempotency_key=idempotency_key,
            claim_token=None,
            claimed_at=None,
            claim_expires_at=None,
            send_attempt_count=0,
            last_error_code=None,
            provider_message_id=None,
            sent_at=None,
            cancelled_at=None,
            updated_at=CURRENT_TIMESTAMP,
        )
    )
    row = connection.execute(sa.select(reminders).where(reminders.c.id == existing.id)).one()
    return _row_to_reminder(row)


def create_extracted_task(
    connection: Connection,
    *,
    user_id: str,
    capture_id: str,
    title: str,
    description: str | None,
    group_id: str,
    group_name: str | None,
    due_date: date | None,
    reminder_at: datetime | None,
    recurrence_frequency: str | None,
    recurrence_weekday: int | None,
    recurrence_day_of_month: int | None,
    recurrence_month: int | None,
    top_confidence: float,
    needs_review: bool,
    subtask_titles: list[str] | None = None,
    reminder_date: date | None = None,
) -> ExtractedTaskRecord:
    extracted_task_id = str(uuid.uuid4())
    connection.execute(
        extracted_tasks.insert().values(
            id=extracted_task_id,
            user_id=user_id,
            capture_id=capture_id,
            title=title,
            description=description,
            group_id=group_id,
            group_name=group_name,
            due_date=due_date,
            reminder_at=reminder_at,
            reminder_date=reminder_date,
            recurrence_frequency=recurrence_frequency,
            recurrence_weekday=recurrence_weekday,
            recurrence_day_of_month=recurrence_day_of_month,
            recurrence_month=recurrence_month,
            top_confidence=top_confidence,
            needs_review=needs_review,
            subtask_titles=subtask_titles or [],
            status="pending",
        )
    )
    row = connection.execute(
        sa.select(extracted_tasks).where(extracted_tasks.c.id == extracted_task_id)
    ).one()
    return _row_to_extracted_task(row)


def get_extracted_task(
    connection: Connection,
    *,
    user_id: str,
    extracted_task_id: str,
    for_update: bool = False,
) -> ExtractedTaskRecord | None:
    statement = sa.select(extracted_tasks).where(
        extracted_tasks.c.id == extracted_task_id,
        extracted_tasks.c.user_id == user_id,
    )
    if for_update:
        statement = statement.with_for_update()
    row = connection.execute(statement).first()
    if row is None:
        return None
    return _row_to_extracted_task(row)


def list_extracted_tasks(
    connection: Connection,
    *,
    user_id: str,
    capture_id: str | None = None,
    status: str | None = None,
) -> list[ExtractedTaskRecord]:
    conditions = [extracted_tasks.c.user_id == user_id]
    if capture_id is not None:
        conditions.append(extracted_tasks.c.capture_id == capture_id)
    if status is not None:
        conditions.append(extracted_tasks.c.status == status)

    rows = connection.execute(
        sa.select(extracted_tasks)
        .where(*conditions)
        .order_by(extracted_tasks.c.created_at.asc(), extracted_tasks.c.id.asc())
    ).fetchall()
    return [_row_to_extracted_task(row) for row in rows]


def update_extracted_task_status(
    connection: Connection,
    *,
    user_id: str,
    extracted_task_id: str,
    status: str,
) -> ExtractedTaskRecord | None:
    conditions = [
        extracted_tasks.c.id == extracted_task_id,
        extracted_tasks.c.user_id == user_id,
    ]
    if status in {"approved", "discarded"}:
        conditions.append(extracted_tasks.c.status == "pending")
    connection.execute(
        extracted_tasks.update()
        .where(*conditions)
        .values(status=status, updated_at=CURRENT_TIMESTAMP)
    )
    return get_extracted_task(connection, user_id=user_id, extracted_task_id=extracted_task_id)


def update_extracted_task_due_date(
    connection: Connection,
    *,
    user_id: str,
    extracted_task_id: str,
    due_date: date | None,
) -> ExtractedTaskRecord | None:
    """Update the due_date of an extracted task.

    Args:
        connection: Database connection.
        user_id: User ID for ownership verification.
        extracted_task_id: Extracted task ID.
        due_date: New due_date value (None to clear).

    Returns:
        Updated extracted task record or None if not found.
    """
    connection.execute(
        extracted_tasks.update()
        .where(
            extracted_tasks.c.id == extracted_task_id,
            extracted_tasks.c.user_id == user_id,
        )
        .values(due_date=due_date, updated_at=CURRENT_TIMESTAMP)
    )
    return get_extracted_task(connection, user_id=user_id, extracted_task_id=extracted_task_id)


def update_extracted_task(
    connection: Connection,
    *,
    user_id: str,
    extracted_task_id: str,
    values: dict[str, object],
) -> ExtractedTaskRecord | None:
    """Update an extracted task with a partial set of fields.

    The caller is responsible for validating that `values` only contains supported fields and
    that those values are valid for the extracted-task -> task approval pipeline.

    Args:
        connection: Database connection.
        user_id: User ID for ownership verification.
        extracted_task_id: Extracted task ID.
        values: A dict of fields to update. Keys not present are left unchanged. Values may be
            explicitly set to None to clear nullable fields.

    Returns:
        Updated extracted task record or None if not found.
    """
    if not values:
        return get_extracted_task(connection, user_id=user_id, extracted_task_id=extracted_task_id)

    update_values = dict(values)
    update_values["updated_at"] = CURRENT_TIMESTAMP

    connection.execute(
        extracted_tasks.update()
        .where(
            extracted_tasks.c.id == extracted_task_id,
            extracted_tasks.c.user_id == user_id,
        )
        .values(**update_values)
    )
    return get_extracted_task(connection, user_id=user_id, extracted_task_id=extracted_task_id)


def delete_extracted_tasks_by_capture(
    connection: Connection,
    *,
    user_id: str,
    capture_id: str,
    status: str | None = None,
    only_ids: list[str] | None = None,
) -> int:
    """Delete extracted tasks for a capture.

    Args:
        connection: Database connection.
        user_id: User ID.
        capture_id: Capture ID.
        status: Optional status filter. If provided, only tasks with this status are deleted.
                If None, only pending tasks are deleted (for re-extraction safety).

    Returns:
        Number of deleted rows.
    """
    conditions = [
        extracted_tasks.c.user_id == user_id,
        extracted_tasks.c.capture_id == capture_id,
    ]
    if status is not None:
        conditions.append(extracted_tasks.c.status == status)
    else:
        # Default: only delete pending tasks (safety measure for re-extraction)
        conditions.append(extracted_tasks.c.status == "pending")

    if only_ids is not None:
        conditions.append(extracted_tasks.c.id.in_(only_ids))
    result = connection.execute(extracted_tasks.delete().where(*conditions))
    return int(result.rowcount or 0)


def delete_expired_extracted_tasks(
    connection: Connection,
    *,
    now: datetime,
    limit: int,
) -> int:
    """Delete expired extracted tasks that have been approved or discarded.

    Pending tasks are never automatically deleted - they persist until user action.

    Args:
        connection: Database connection.
        now: Current datetime.
        limit: Maximum number of rows to delete.

    Returns:
        Number of deleted rows.
    """
    cutoff = now - timedelta(days=7)
    rows = connection.execute(
        sa.select(extracted_tasks.c.id)
        .where(
            extracted_tasks.c.created_at <= cutoff,
            extracted_tasks.c.status.in_(["approved", "discarded"]),
        )
        .order_by(extracted_tasks.c.created_at.asc(), extracted_tasks.c.id.asc())
        .limit(limit)
    ).fetchall()
    extracted_task_ids = [str(row.id) for row in rows]
    if not extracted_task_ids:
        return 0

    result = connection.execute(
        extracted_tasks.delete().where(extracted_tasks.c.id.in_(extracted_task_ids))
    )
    return int(result.rowcount or 0)


def cancel_reminder(
    connection: Connection,
    *,
    user_id: str,
    task_id: str,
) -> ReminderRecord | None:
    existing = get_reminder_by_task_id(connection, user_id=user_id, task_id=task_id)
    if existing is None:
        return None

    connection.execute(
        reminders.update()
        .where(reminders.c.id == existing.id, reminders.c.user_id == user_id)
        .values(
            status="cancelled",
            claim_token=None,
            claimed_at=None,
            claim_expires_at=None,
            cancelled_at=CURRENT_TIMESTAMP,
            updated_at=CURRENT_TIMESTAMP,
        )
    )
    row = connection.execute(sa.select(reminders).where(reminders.c.id == existing.id)).one()
    return _row_to_reminder(row)


def delete_expired_rate_limit_counters(
    connection: Connection,
    *,
    now: datetime,
    limit: int,
) -> int:
    rows = connection.execute(
        sa.select(
            rate_limit_counters.c.scope,
            rate_limit_counters.c.subject_key,
            rate_limit_counters.c.window_start,
            rate_limit_counters.c.window_seconds,
        )
        .where(rate_limit_counters.c.expires_at <= now)
        .order_by(rate_limit_counters.c.expires_at.asc())
        .limit(limit)
    ).fetchall()
    if not rows:
        return 0

    conditions = [
        sa.tuple_(
            rate_limit_counters.c.scope,
            rate_limit_counters.c.subject_key,
            rate_limit_counters.c.window_start,
            rate_limit_counters.c.window_seconds,
        ).in_(
            [
                (
                    row.scope,
                    row.subject_key,
                    row.window_start,
                    row.window_seconds,
                )
                for row in rows
            ]
        )
    ]
    result = connection.execute(rate_limit_counters.delete().where(*conditions))
    return int(result.rowcount or 0)


def increment_rate_limit_counter(
    connection: Connection,
    *,
    scope: str,
    subject_key: str,
    window_start: datetime,
    window_seconds: int,
    expires_at: datetime,
) -> int:
    values = {
        "scope": scope,
        "subject_key": subject_key,
        "window_start": window_start,
        "window_seconds": window_seconds,
        "request_count": 1,
        "expires_at": expires_at,
    }
    dialect_name = connection.dialect.name

    if dialect_name == "sqlite":
        insert_stmt = sa.dialects.sqlite.insert(rate_limit_counters).values(**values)
    else:
        insert_stmt = sa.dialects.postgresql.insert(rate_limit_counters).values(**values)

    statement = insert_stmt.on_conflict_do_update(
        index_elements=[
            rate_limit_counters.c.scope,
            rate_limit_counters.c.subject_key,
            rate_limit_counters.c.window_start,
            rate_limit_counters.c.window_seconds,
        ],
        set_={
            "request_count": rate_limit_counters.c.request_count + 1,
            "expires_at": expires_at,
            "updated_at": CURRENT_TIMESTAMP,
        },
    )
    connection.execute(statement)

    row = connection.execute(
        sa.select(rate_limit_counters.c.request_count).where(
            rate_limit_counters.c.scope == scope,
            rate_limit_counters.c.subject_key == subject_key,
            rate_limit_counters.c.window_start == window_start,
            rate_limit_counters.c.window_seconds == window_seconds,
        )
    ).one()
    return int(row.request_count)
