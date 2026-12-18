from __future__ import annotations

import asyncio
import hashlib
import html
import logging
from dataclasses import asdict, dataclass
from datetime import UTC, date, datetime, time, timedelta
from typing import Literal
from urllib.parse import urlencode
from zoneinfo import ZoneInfo

import httpx

from app.core.action_locks import ActionLockBusyError, user_action_lock
from app.core.concurrency import run_blocking
from app.core.errors import ConfigurationError
from app.core.settings import Settings
from app.db.engine import internal_job_connection_scope
from app.db.repositories import (
    DigestTaskRecord,
    UserRecord,
    cancel_claimed_reminder,
    claim_due_reminders,
    delete_expired_captures,
    fail_claimed_reminder,
    get_digest_dispatch,
    get_group,
    get_notification_preferences,
    get_reminder_by_id,
    get_task,
    get_user,
    list_completed_tasks_between,
    list_open_tasks_due_between_dates,
    list_open_tasks_due_on_date,
    list_open_tasks_overdue_before_date,
    list_open_tasks_without_due_date,
    list_subtasks,
    list_users,
    mark_reminder_sent,
    requeue_claimed_reminder,
    requeue_expired_claims,
    update_notification_preferences,
    upsert_digest_dispatch,
)
from app.db.schema import digest_dispatches
from app.services.agent_access import AgentAccessService
from app.services.apple_push import ApplePush, ApplePushError, get_installation, remove_installation
from app.services.digest_email import Section, render, summarize
from app.services.model_preferences import load_selection
from app.services.pushover import PushoverDeliveryError, PushoverService
from app.services.pushover_formatting import (
    build_daily_digest_message,
    build_task_reminder_message,
    build_weekly_digest_message,
)

logger = logging.getLogger("gust.api")

INTERNAL_JOB_SECRET_HEADER = "X-Internal-Job-Secret"
DIGEST_TIMEZONE = ZoneInfo("America/New_York")
UNDATED_DIGEST_TASK_LIMIT = 5
DIGEST_LOGO_PATH = "/icons/icon-192.png"
COLOR_RED = "#F54927"
COLOR_ORANGE = "#F5B027"
COLOR_YELLOW = "#FDC745"
COLOR_GREEN = "#4F7942"
COLOR_BLUE = "#4682B4"
COLOR_PURPLE = "#A684FF"

DigestMode = Literal["daily", "weekly", "task"]
DigestDispatchStatus = Literal["sent", "failed", "skipped_empty"]


@dataclass
class DigestPeriod:
    start_date: date
    end_date: date
    completed_start_utc: datetime | None = None
    completed_end_utc: datetime | None = None


@dataclass
class ReminderSendResult:
    provider_message_id: str


@dataclass
class ReminderRunSummary:
    mode: DigestMode
    users_processed: int = 0
    sent: int = 0
    skipped_empty: int = 0
    failed: int = 0
    captures_deleted: int = 0
    mcp_audit_events_deleted: int = 0
    attempted: int = 0
    retried: int = 0
    skipped: int = 0

    def to_dict(self) -> dict[str, int | str]:
        return asdict(self)


class ReminderDeliveryError(Exception):
    def __init__(self, *, error_code: str, retryable: bool) -> None:
        super().__init__(error_code)
        self.error_code = error_code
        self.retryable = retryable


class ResendReminderService:
    def __init__(self, settings: Settings) -> None:
        self.settings = settings

    def ensure_configured(self) -> None:
        if not self.settings.resend_api_key or not self.settings.resend_from_email:
            raise ConfigurationError("Resend reminder configuration is missing.")

    async def send_digest(
        self,
        *,
        to_email: str,
        subject: str,
        text_body: str,
        html_body: str,
        idempotency_key: str,
    ) -> ReminderSendResult:
        self.ensure_configured()

        timeout = httpx.Timeout(self.settings.reminder_request_timeout_seconds)
        payload = {
            "from": self.settings.resend_from_email,
            "to": [to_email],
            "subject": subject,
            "text": text_body,
            "html": html_body,
        }
        headers = {
            "Authorization": f"Bearer {self.settings.resend_api_key}",
            "Content-Type": "application/json",
            "Idempotency-Key": idempotency_key,
        }

        try:
            async with httpx.AsyncClient(timeout=timeout) as client:
                response = await client.post(
                    self.settings.resend_api_url,
                    headers=headers,
                    json=payload,
                )
        except httpx.HTTPError as exc:
            raise ReminderDeliveryError(
                error_code="digest_transport_error",
                retryable=True,
            ) from exc

        if response.status_code >= 500:
            raise ReminderDeliveryError(
                error_code="digest_provider_unavailable",
                retryable=True,
            )
        if response.status_code in {408, 409, 425, 429}:
            raise ReminderDeliveryError(
                error_code="digest_provider_retryable",
                retryable=True,
            )
        if response.status_code >= 400:
            raise ReminderDeliveryError(
                error_code="digest_provider_rejected",
                retryable=False,
            )

        try:
            body = response.json()
        except ValueError as exc:
            raise ReminderDeliveryError(
                error_code="digest_provider_invalid_json",
                retryable=False,
            ) from exc

        provider_message_id = body.get("id") if isinstance(body, dict) else None
        if not provider_message_id or not str(provider_message_id).strip():
            raise ReminderDeliveryError(
                error_code="digest_provider_missing_id",
                retryable=False,
            )

        return ReminderSendResult(provider_message_id=str(provider_message_id))


class ReminderWorkerService:
    def __init__(
        self,
        *,
        settings: Settings,
        reminder_delivery_service: ResendReminderService,
        pushover_service: PushoverService | None = None,
    ) -> None:
        self.settings = settings
        self.reminder_delivery_service = reminder_delivery_service
        self.pushover_service = pushover_service or PushoverService(settings)

    async def run_due_work(self, *, mode: DigestMode) -> ReminderRunSummary:
        now_utc = datetime.now(UTC)
        summary = ReminderRunSummary(mode=mode)

        if mode == "task":
            return await self._run_task_reminders(summary=summary, now_utc=now_utc)

        with internal_job_connection_scope(self.settings.database_url) as connection:
            summary.captures_deleted = delete_expired_captures(
                connection,
                now=now_utc,
                limit=self.settings.reminder_batch_size,
            )
            users = list_users(connection)
        summary.mcp_audit_events_deleted = self._purge_mcp_audit_events(now_utc=now_utc)

        self.reminder_delivery_service.ensure_configured()

        period = self._resolve_period(mode=mode, now_utc=now_utc)
        summary.users_processed = len(users)

        for user in users:
            outcome = await self._process_user_digest(
                mode=mode,
                period=period,
                user=user,
                now_utc=now_utc,
            )
            if outcome == "sent":
                summary.sent += 1
            elif outcome == "skipped_empty":
                summary.skipped_empty += 1
            elif outcome == "failed":
                summary.failed += 1

        return summary

    async def run_scheduled(self, now: datetime | None = None) -> dict[str, object]:
        """One bounded cron tick. Keep the old task-only behavior before cutover."""
        now = now or datetime.now(UTC)
        task_summary = ReminderRunSummary(mode="task")
        if not self.settings.combined_worker_enabled:
            return {
                "task": (
                    await self._run_task_reminders(summary=task_summary, now_utc=now)
                ).to_dict()
            }
        outcomes: dict[str, object] = {}

        async def task_job():
            return (await self._run_task_reminders(summary=task_summary, now_utc=now)).to_dict()

        jobs = [("task", task_job, 120)]
        for mode in eligible_digests(now):
            jobs.append((mode, lambda selected=mode: self._run_scheduled_digest(selected, now), 60))
        jobs.append(
            ("retry_payload_expiry", lambda: run_blocking(self._expire_retry_payloads, now), 15)
        )
        elapsed_hour = now.astimezone(DIGEST_TIMEZONE).hour
        if 4 <= elapsed_hour < 5:
            jobs.append(("retention", lambda: run_blocking(self._run_retention_sync, now), 20))
        for name, job, budget in jobs:
            try:
                outcomes[name] = await asyncio.wait_for(job(), timeout=budget)
            except Exception as exc:
                logger.error(
                    "scheduled_job_failed", extra={"job": name, "error_type": type(exc).__name__}
                )
                outcomes[name] = {"failed": True}
        return outcomes

    def _expire_retry_payloads(self, now: datetime) -> dict[str, int]:
        with internal_job_connection_scope(self.settings.database_url) as connection:
            result = connection.execute(
                digest_dispatches.update()
                .where(
                    digest_dispatches.c.retry_payload.is_not(None),
                    digest_dispatches.c.attempted_at < now - timedelta(hours=3),
                )
                .values(retry_payload=None)
            )
            return {"expired": int(result.rowcount or 0)}

    def _run_retention_sync(self, now: datetime) -> dict[str, int]:
        with internal_job_connection_scope(self.settings.database_url) as connection:
            deleted = delete_expired_captures(
                connection, now=now, limit=self.settings.reminder_batch_size
            )
        return {
            "captures_deleted": deleted,
            "audit_events_deleted": self._purge_mcp_audit_events(now_utc=now),
        }

    def _list_users_sync(self) -> list[UserRecord]:
        with internal_job_connection_scope(self.settings.database_url) as connection:
            return list_users(connection)

    def _digest_channels_needed_sync(
        self,
        mode: Literal["daily", "weekly"],
        user: UserRecord,
        period: DigestPeriod,
        apple_ok: bool,
    ) -> tuple[bool, bool]:
        with internal_job_connection_scope(self.settings.database_url) as connection:
            preferences = get_notification_preferences(connection, user_id=user.id)
            installation = get_installation(connection, user.id) if apple_ok else None
            email_on = (
                preferences.email_daily_enabled
                if mode == "daily"
                else preferences.email_weekly_enabled
            )
            apple_on = bool(
                installation
                and (installation.daily_alerts if mode == "daily" else installation.weekly_alerts)
            )
            email_needed = False
            if email_on:
                prev_email = get_digest_dispatch(
                    connection,
                    user_id=user.id,
                    digest_type=mode,
                    period_start_date=period.start_date,
                    period_end_date=period.end_date,
                    channel="email",
                )
                email_needed = prev_email is None or (
                    prev_email.status == "failed" and prev_email.retry_payload is not None
                )
            apple_needed = False
            if apple_on:
                prev_apple = get_digest_dispatch(
                    connection,
                    user_id=user.id,
                    digest_type=mode,
                    period_start_date=period.start_date,
                    period_end_date=period.end_date,
                    channel="apple",
                )
                apple_needed = prev_apple is None or (
                    prev_apple.status == "failed" and prev_apple.last_error_code == "retryable"
                )
            return email_needed, apple_needed

    async def _run_scheduled_digest(
        self, mode: Literal["daily", "weekly"], now: datetime
    ) -> dict[str, object]:
        period = self._resolve_period(mode=mode, now_utc=now)
        apple = ApplePush(self.settings)
        users = await run_blocking(self._list_users_sync)
        summary = {"users_processed": 0, "sent": 0, "failed": 0}
        for user in users:
            try:
                email_needed, apple_needed = await run_blocking(
                    self._digest_channels_needed_sync, mode, user, period, apple.available
                )
                if not email_needed and not apple_needed:
                    continue
                async with user_action_lock(
                    database_url=self.settings.database_url,
                    user_id=user.id,
                    action=f"digest_{mode}",
                ):
                    results = await self._deliver_ios_digest(mode, period, user, now, apple)
                    summary["sent"] += results.count("sent")
                    summary["failed"] += results.count("failed")
                    summary["users_processed"] += 1
            except ActionLockBusyError:
                continue
            except Exception as exc:
                logger.error(
                    "digest_account_failed", extra={"error_type": type(exc).__name__, "mode": mode}
                )
                summary["failed"] += 1
        return summary

    def _ios_digest_sections(self, connection, user, mode, period, now) -> list[Section]:
        if mode == "daily":
            sections = [
                Section(
                    "Due today",
                    list_open_tasks_due_on_date(
                        connection,
                        user_id=user.id,
                        due_date=period.start_date,
                    ),
                ),
                Section(
                    "Overdue",
                    list_open_tasks_overdue_before_date(
                        connection,
                        user_id=user.id,
                        due_date=period.start_date,
                    ),
                ),
            ]
        else:
            assert period.completed_start_utc is not None
            sections = [
                Section(
                    "Completed",
                    list_completed_tasks_between(
                        connection,
                        user_id=user.id,
                        completed_start=period.completed_start_utc,
                        completed_end=now,
                    ),
                ),
                Section(
                    "Still open this week",
                    list_open_tasks_due_between_dates(
                        connection,
                        user_id=user.id,
                        due_date_start=period.start_date,
                        due_date_end=period.end_date,
                    ),
                ),
            ]
        sections.append(
            Section(
                "No date",
                list_open_tasks_without_due_date(
                    connection,
                    user_id=user.id,
                    limit=UNDATED_DIGEST_TASK_LIMIT,
                ),
            )
        )
        return sections

    def _load_ios_digest_context_sync(self, mode, period, user, now, apple_available: bool):
        with internal_job_connection_scope(self.settings.database_url) as connection:
            preferences = get_notification_preferences(connection, user_id=user.id)
            installation = get_installation(connection, user.id) if apple_available else None
            email_on = (
                preferences.email_daily_enabled
                if mode == "daily"
                else preferences.email_weekly_enabled
            )
            apple_on = bool(
                installation
                and (installation.daily_alerts if mode == "daily" else installation.weekly_alerts)
            )
            if not email_on and not apple_on:
                return email_on, apple_on, installation, []
            sections = self._ios_digest_sections(connection, user, mode, period, now)
            return email_on, apple_on, installation, sections

    async def _deliver_ios_digest(
        self, mode, period, user, now, apple: ApplePush | None = None
    ) -> list[str]:
        apple = apple or ApplePush(self.settings)
        email_on, apple_on, installation, sections = await run_blocking(
            self._load_ios_digest_context_sync, mode, period, user, now, apple.available
        )
        if not email_on and not apple_on:
            return []
        results: list[str] = []
        if email_on:
            try:
                results.append(await self._deliver_digest_email(mode, user, period, sections, now))
            except Exception as exc:
                logger.error(
                    "digest_email_channel_failed",
                    extra={"error_type": type(exc).__name__, "mode": mode},
                )
                results.append("failed")
        if apple_on:
            try:
                results.append(
                    await self._deliver_apple_digest(
                        apple, installation, mode, user, period, sections, now
                    )
                )
            except Exception as exc:
                logger.error(
                    "digest_apple_channel_failed",
                    extra={"error_type": type(exc).__name__, "mode": mode},
                )
                results.append("failed")
        return results

    def _previous_dispatch(self, mode, user, period, channel):
        with internal_job_connection_scope(self.settings.database_url) as connection:
            return get_digest_dispatch(
                connection,
                user_id=user.id,
                digest_type=mode,
                period_start_date=period.start_date,
                period_end_date=period.end_date,
                channel=channel,
            )

    @staticmethod
    def _dispatch_key(mode, user, period, channel) -> str:
        return (
            f"digest:{mode}:user:{user.id}:start:{period.start_date.isoformat()}"
            f":end:{period.end_date.isoformat()}:channel:{channel}"
        )

    def _email_enabled_sync(self, mode: Literal["daily", "weekly"], user_id: str) -> bool:
        with internal_job_connection_scope(self.settings.database_url) as connection:
            prefs = get_notification_preferences(connection, user_id=user_id)
            return prefs.email_daily_enabled if mode == "daily" else prefs.email_weekly_enabled

    async def _deliver_digest_email(self, mode, user, period, sections, now) -> str:
        previous = await run_blocking(self._previous_dispatch, mode, user, period, "email")
        if previous and (previous.status != "failed" or previous.retry_payload is None):
            return "skipped"
        key = self._dispatch_key(mode, user, period, "email")
        if not any(section.tasks for section in sections) and not previous:
            await run_blocking(
                self._save_ios_dispatch,
                mode,
                user,
                period,
                "email",
                key,
                now,
                status="skipped_empty",
            )
            return "skipped"
        self.reminder_delivery_service.ensure_configured()
        payload = previous.retry_payload if previous else None
        if payload is None:
            selection = await run_blocking(load_selection, self.settings, user.id)
            highlights = await summarize(self.settings, selection.email_summary, sections)
            heading = "Daily brief" if mode == "daily" else "This week so far"
            label = (
                period.start_date.isoformat()
                if mode == "daily"
                else (f"{period.start_date.isoformat()} – {period.end_date.isoformat()} · Eastern")
            )
            text, markup = render(
                heading=heading, date_label=label, sections=sections, highlights=highlights
            )
            payload = {
                "to_email": user.email,
                "subject": f"Gust · {heading} · {label}",
                "text_body": text,
                "html_body": markup,
            }
            await run_blocking(
                self._save_ios_dispatch,
                mode,
                user,
                period,
                "email",
                key,
                now,
                retry_payload=payload,
            )
        enabled = await run_blocking(self._email_enabled_sync, mode, user.id)
        if not enabled or user.email != payload["to_email"]:
            await run_blocking(
                self._save_ios_dispatch,
                mode,
                user,
                period,
                "email",
                key,
                now,
                code="digest_preference_changed",
            )
            return "skipped"
        try:
            result = await self.reminder_delivery_service.send_digest(
                **payload, idempotency_key=key
            )
        except ReminderDeliveryError as exc:
            await run_blocking(
                self._save_ios_dispatch,
                mode,
                user,
                period,
                "email",
                key,
                now,
                code=exc.error_code,
                retry_payload=payload if exc.retryable else None,
            )
            return "failed"
        await run_blocking(
            self._save_ios_dispatch,
            mode,
            user,
            period,
            "email",
            key,
            now,
            status="sent",
            provider_id=result.provider_message_id,
        )
        return "sent"

    async def _deliver_apple_digest(
        self, apple, installation, mode, user, period, sections, now
    ) -> str:
        previous = await run_blocking(self._previous_dispatch, mode, user, period, "apple")
        if previous and (previous.status != "failed" or previous.last_error_code != "retryable"):
            return "skipped"
        key = self._dispatch_key(mode, user, period, "apple")
        count = sum(len(section.tasks) for section in sections)
        if count == 0:
            await run_blocking(
                self._save_ios_dispatch,
                mode,
                user,
                period,
                "apple",
                key,
                now,
                status="skipped_empty",
            )
            return "skipped"
        heading = "Daily brief" if mode == "daily" else "Weekly summary"
        try:
            provider_id = await apple.send(
                installation=installation,
                body=f"{heading} · {count} {'task' if count == 1 else 'tasks'}",
                collapse_id=hashlib.sha256(key.encode()).hexdigest(),
                expires_at=now + timedelta(minutes=30),
            )
        except ApplePushError as exc:
            if exc.invalid_token:
                await run_blocking(self._remove_installation_sync, user.id, installation.token)
            await run_blocking(
                self._save_ios_dispatch,
                mode,
                user,
                period,
                "apple",
                key,
                now,
                code="retryable" if exc.retryable else exc.code,
            )
            return "failed"
        await run_blocking(
            self._save_ios_dispatch,
            mode,
            user,
            period,
            "apple",
            key,
            now,
            status="sent",
            provider_id=provider_id,
        )
        return "sent"

    def _remove_installation_sync(self, user_id: str, token: str) -> None:
        with internal_job_connection_scope(self.settings.database_url) as connection:
            remove_installation(connection, user_id, token=token)

    def _save_ios_dispatch(
        self,
        mode,
        user,
        period,
        channel,
        key,
        now,
        *,
        status="failed",
        code=None,
        provider_id=None,
        retry_payload=None,
    ):
        with internal_job_connection_scope(self.settings.database_url) as connection:
            upsert_digest_dispatch(
                connection,
                user_id=user.id,
                digest_type=mode,
                period_start_date=period.start_date,
                period_end_date=period.end_date,
                channel=channel,
                idempotency_key=key,
                attempted_at=now,
                status=status,
                last_error_code=code,
                provider_message_id=provider_id,
                retry_payload=retry_payload,
            )

    def _purge_mcp_audit_events(self, *, now_utc: datetime) -> int:
        # Retention cleanup must never stop the digests that follow it.
        try:
            return AgentAccessService(settings=self.settings).purge_expired_audit_events(
                now=now_utc
            )
        except Exception:
            logger.exception(
                "mcp_audit_purge_failed",
                extra={"event": "mcp_audit_purge_failed"},
            )
            return 0

    async def _run_task_reminders(  # noqa: C901
        self,
        *,
        summary: ReminderRunSummary,
        now_utc: datetime,
    ) -> ReminderRunSummary:
        apple_push = ApplePush(self.settings)
        if not self.pushover_service.is_enabled and not apple_push.available:
            return summary
        claimed = await run_blocking(self._claim_due_reminders_sync, now_utc)
        apns_client: httpx.AsyncClient | None = None
        if apple_push.available and claimed:
            apns_client = httpx.AsyncClient(
                http2=True, timeout=8, transport=apple_push.transport, follow_redirects=False
            )
        try:
            for reminder in claimed:
                summary.attempted += 1
                if apple_push.available and await self._deliver_apple_task(
                    apple_push, reminder, now_utc, summary, client=apns_client
                ):
                    continue
                with internal_job_connection_scope(self.settings.database_url) as connection:
                    preferences = get_notification_preferences(connection, user_id=reminder.user_id)
                    task = get_task(connection, user_id=reminder.user_id, task_id=reminder.task_id)
                    user = get_user(connection, reminder.user_id)
                    if (
                        task is None
                        or not self.pushover_service.is_enabled
                        or not preferences.pushover_enabled
                        or not preferences.pushover_task_reminders_enabled
                        or not preferences.pushover_user_key_encrypted
                        or user is None
                    ):
                        cancel_claimed_reminder(
                            connection,
                            reminder_id=reminder.id,
                            claim_token=reminder.claim_token or "",
                        )
                        summary.skipped += 1
                        continue
                    if task.reminder_at is not None and now_utc > task.reminder_at:
                        cancel_claimed_reminder(
                            connection,
                            reminder_id=reminder.id,
                            claim_token=reminder.claim_token or "",
                        )
                        summary.skipped += 1
                        continue
                    if (
                        task.reminder_date is not None
                        and now_utc.astimezone(ZoneInfo(user.timezone)).date() > task.reminder_date
                    ):
                        cancel_claimed_reminder(
                            connection,
                            reminder_id=reminder.id,
                            claim_token=reminder.claim_token or "",
                        )
                        summary.skipped += 1
                        continue
                    encrypted_key = preferences.pushover_user_key_encrypted
                    group = get_group(
                        connection,
                        user_id=reminder.user_id,
                        group_id=task.group_id,
                    )
                    if group is None:
                        cancel_claimed_reminder(
                            connection,
                            reminder_id=reminder.id,
                            claim_token=reminder.claim_token or "",
                        )
                        summary.skipped += 1
                        continue
                    task_subtasks = list_subtasks(
                        connection,
                        user_id=reminder.user_id,
                        task_id=reminder.task_id,
                    )
                try:
                    user_key = self.pushover_service.decrypt_user_key(encrypted_key)
                    task_query = urlencode({"group": "all", "task": reminder.task_id})
                    task_url = (
                        f"{(self.settings.frontend_app_url or '').rstrip('/')}/tasks?{task_query}"
                    )
                    result = await self.pushover_service.send(
                        user_key=user_key,
                        title="Gust task reminder",
                        message=build_task_reminder_message(
                            task=task,
                            group_name=group.name,
                            subtasks=task_subtasks,
                            timezone=user.timezone,
                        ),
                        url=task_url,
                        ttl_seconds=6 * 60 * 60 if task.reminder_at is not None else 24 * 60 * 60,
                        html_enabled=True,
                    )
                except ConfigurationError:
                    with internal_job_connection_scope(self.settings.database_url) as connection:
                        fail_claimed_reminder(
                            connection,
                            reminder_id=reminder.id,
                            claim_token=reminder.claim_token or "",
                            error_code="pushover_not_configured",
                        )
                    summary.failed += 1
                    continue
                except PushoverDeliveryError as exc:
                    with internal_job_connection_scope(self.settings.database_url) as connection:
                        if exc.retryable and reminder.send_attempt_count < 2:
                            delay_minutes = 5 if reminder.send_attempt_count == 0 else 15
                            requeue_claimed_reminder(
                                connection,
                                reminder_id=reminder.id,
                                claim_token=reminder.claim_token or "",
                                error_code=exc.error_code,
                                next_attempt_at=now_utc + timedelta(minutes=delay_minutes),
                            )
                            summary.retried += 1
                        else:
                            fail_claimed_reminder(
                                connection,
                                reminder_id=reminder.id,
                                claim_token=reminder.claim_token or "",
                                error_code=exc.error_code,
                            )
                            if exc.invalid_user_key:
                                update_notification_preferences(
                                    connection,
                                    user_id=reminder.user_id,
                                    values={"pushover_connection_error_code": "reconnect_required"},
                                )
                            summary.failed += 1
                    continue
                with internal_job_connection_scope(self.settings.database_url) as connection:
                    mark_reminder_sent(
                        connection,
                        reminder_id=reminder.id,
                        claim_token=reminder.claim_token or "",
                        provider_message_id=result.request_id,
                        sent_at=now_utc,
                    )
                summary.sent += 1
        finally:
            if apns_client is not None:
                await apns_client.aclose()
        return summary

    def _claim_due_reminders_sync(self, now_utc: datetime):
        with internal_job_connection_scope(self.settings.database_url) as connection:
            requeue_expired_claims(connection, now=now_utc)
            return claim_due_reminders(
                connection,
                now=now_utc,
                limit=self.settings.reminder_batch_size,
                claim_timeout_seconds=self.settings.reminder_claim_timeout_seconds,
            )

    def _prepare_apple_task_sync(self, reminder, claim: str, now: datetime):
        with internal_job_connection_scope(self.settings.database_url) as connection:
            installation = get_installation(connection, reminder.user_id)
            if installation is None:
                return "no_installation", None, None, None
            current = get_reminder_by_id(connection, reminder_id=reminder.id)
            if current is None or current.claim_token != claim or current.status != "claimed":
                return "already_handled", None, None, None
            task = get_task(connection, user_id=reminder.user_id, task_id=reminder.task_id)
            user = get_user(connection, reminder.user_id)
            reminder_at = None
            if task is not None and task.reminder_at is not None:
                reminder_at = (
                    task.reminder_at.replace(tzinfo=UTC)
                    if task.reminder_at.tzinfo is None
                    else task.reminder_at
                )
            if (
                not installation.task_alerts
                or task is None
                or user is None
                or task.status != "open"
                or task.deleted_at is not None
                or (reminder_at is None and task.reminder_date is None)
                or (reminder_at is not None and now > reminder_at)
                or (
                    task.reminder_date is not None
                    and task.reminder_date < now.astimezone(ZoneInfo(user.timezone)).date()
                )
            ):
                cancel_claimed_reminder(connection, reminder_id=reminder.id, claim_token=claim)
                return "skipped", None, None, None
            return "send", installation, task, reminder_at

    def _finish_apple_task_error_sync(
        self, reminder, installation, claim: str, now: datetime, exc: ApplePushError
    ) -> str:
        with internal_job_connection_scope(self.settings.database_url) as connection:
            if exc.invalid_token:
                remove_installation(connection, reminder.user_id, token=installation.token)
            if exc.retryable and reminder.send_attempt_count < 2:
                requeue_claimed_reminder(
                    connection,
                    reminder_id=reminder.id,
                    claim_token=claim,
                    error_code=exc.code,
                    next_attempt_at=now + timedelta(minutes=5),
                )
                return "retried"
            fail_claimed_reminder(
                connection, reminder_id=reminder.id, claim_token=claim, error_code=exc.code
            )
            return "failed"

    def _mark_apple_task_sent_sync(
        self, reminder_id: str, claim: str, accepted_id: str | None, now: datetime
    ) -> None:
        with internal_job_connection_scope(self.settings.database_url) as connection:
            mark_reminder_sent(
                connection,
                reminder_id=reminder_id,
                claim_token=claim,
                provider_message_id=accepted_id,
                sent_at=now,
            )

    async def _deliver_apple_task(
        self, push, reminder, now, summary, *, client: httpx.AsyncClient | None = None
    ) -> bool:
        claim = reminder.claim_token or ""
        state, installation, task, reminder_at = await run_blocking(
            self._prepare_apple_task_sync, reminder, claim, now
        )
        if state == "no_installation":
            return False
        if state == "already_handled":
            return True
        if state == "skipped":
            summary.skipped += 1
            return True
        try:
            accepted_id = await push.send(
                installation=installation,
                body=task.title[:180]
                if installation.show_task_title
                else "You have a task reminder.",
                collapse_id=reminder.id,
                expires_at=min(
                    reminder_at or now + timedelta(minutes=30),
                    now + timedelta(minutes=30),
                ),
                task_id=task.id,
                client=client,
            )
        except ApplePushError as exc:
            outcome = await run_blocking(
                self._finish_apple_task_error_sync, reminder, installation, claim, now, exc
            )
            if outcome == "retried":
                summary.retried += 1
            else:
                summary.failed += 1
            return True
        await run_blocking(self._mark_apple_task_sent_sync, reminder.id, claim, accepted_id, now)
        summary.sent += 1
        return True

    async def _process_user_digest(  # noqa: C901
        self,
        *,
        mode: DigestMode,
        period: DigestPeriod,
        user: UserRecord,
        now_utc: datetime,
    ) -> Literal["sent", "failed", "skipped_empty", "already_processed"]:
        email_idempotency_key = (
            f"digest:{mode}:user:{user.id}:"
            f"start:{period.start_date.isoformat()}:end:{period.end_date.isoformat()}:channel:email"
        )
        push_idempotency_key = email_idempotency_key.rsplit(":", 1)[0] + ":pushover"

        with internal_job_connection_scope(self.settings.database_url) as connection:
            preferences = get_notification_preferences(connection, user_id=user.id)
            email_enabled = (
                preferences.email_daily_enabled
                if mode == "daily"
                else preferences.email_weekly_enabled
            )
            push_enabled = (
                self.pushover_service.is_enabled
                and preferences.pushover_enabled
                and preferences.pushover_user_key_encrypted is not None
                and (
                    preferences.pushover_daily_digest_enabled
                    if mode == "daily"
                    else preferences.pushover_weekly_digest_enabled
                )
            )
            email_dispatch = get_digest_dispatch(
                connection,
                user_id=user.id,
                digest_type=mode,
                period_start_date=period.start_date,
                period_end_date=period.end_date,
                channel="email",
            )
            push_dispatch = get_digest_dispatch(
                connection,
                user_id=user.id,
                digest_type=mode,
                period_start_date=period.start_date,
                period_end_date=period.end_date,
                channel="pushover",
            )
        if not email_enabled and not push_enabled:
            return "already_processed"
        email_pending = email_enabled and (
            email_dispatch is None or email_dispatch.status not in {"sent", "skipped_empty"}
        )
        push_pending = push_enabled and (
            push_dispatch is None or push_dispatch.status not in {"sent", "skipped_empty"}
        )
        if not email_pending and not push_pending:
            return "already_processed"

        if mode == "daily":
            with internal_job_connection_scope(self.settings.database_url) as connection:
                due_today = list_open_tasks_due_on_date(
                    connection,
                    user_id=user.id,
                    due_date=period.start_date,
                )
                overdue = list_open_tasks_overdue_before_date(
                    connection,
                    user_id=user.id,
                    due_date=period.start_date,
                )
                undated_open = list_open_tasks_without_due_date(
                    connection,
                    user_id=user.id,
                    limit=UNDATED_DIGEST_TASK_LIMIT,
                )

            if not due_today and not overdue and not undated_open:
                if email_pending:
                    self._upsert_dispatch(
                        user=user,
                        mode=mode,
                        period=period,
                        status="skipped_empty",
                        idempotency_key=email_idempotency_key,
                        attempted_at=now_utc,
                        provider_message_id=None,
                        last_error_code=None,
                    )
                if push_pending:
                    self._upsert_dispatch(
                        user=user,
                        mode=mode,
                        period=period,
                        channel="pushover",
                        status="skipped_empty",
                        idempotency_key=push_idempotency_key,
                        attempted_at=now_utc,
                        provider_message_id=None,
                        last_error_code=None,
                    )
                return "skipped_empty"

            subject = f"Gust Daily Brief - {period.start_date.isoformat()} (Eastern)"
            text_body = self._build_daily_text_body(
                user=user,
                period=period,
                due_today=due_today,
                overdue=overdue,
                undated_open=undated_open,
            )
            html_body = self._build_daily_html_body(
                user=user,
                period=period,
                due_today=due_today,
                overdue=overdue,
                undated_open=undated_open,
            )
            push_body = build_daily_digest_message(
                digest_date=period.start_date,
                due_today=due_today,
                overdue=overdue,
                undated_open=undated_open,
            )
        else:
            assert period.completed_start_utc is not None
            assert period.completed_end_utc is not None

            with internal_job_connection_scope(self.settings.database_url) as connection:
                completed = list_completed_tasks_between(
                    connection,
                    user_id=user.id,
                    completed_start=period.completed_start_utc,
                    completed_end=period.completed_end_utc,
                )
                due_uncompleted = list_open_tasks_due_between_dates(
                    connection,
                    user_id=user.id,
                    due_date_start=period.start_date,
                    due_date_end=period.end_date,
                )
                undated_open = list_open_tasks_without_due_date(
                    connection,
                    user_id=user.id,
                    limit=UNDATED_DIGEST_TASK_LIMIT,
                )

            if not completed and not due_uncompleted and not undated_open:
                if email_pending:
                    self._upsert_dispatch(
                        user=user,
                        mode=mode,
                        period=period,
                        status="skipped_empty",
                        idempotency_key=email_idempotency_key,
                        attempted_at=now_utc,
                        provider_message_id=None,
                        last_error_code=None,
                    )
                if push_pending:
                    self._upsert_dispatch(
                        user=user,
                        mode=mode,
                        period=period,
                        channel="pushover",
                        status="skipped_empty",
                        idempotency_key=push_idempotency_key,
                        attempted_at=now_utc,
                        provider_message_id=None,
                        last_error_code=None,
                    )
                return "skipped_empty"

            subject = (
                "Gust Weekly Summary - "
                f"{period.start_date.isoformat()} to {period.end_date.isoformat()} (Eastern)"
            )
            text_body = self._build_weekly_text_body(
                user=user,
                period=period,
                completed=completed,
                due_uncompleted=due_uncompleted,
                undated_open=undated_open,
            )
            html_body = self._build_weekly_html_body(
                user=user,
                period=period,
                completed=completed,
                due_uncompleted=due_uncompleted,
                undated_open=undated_open,
            )
            push_body = build_weekly_digest_message(
                start_date=period.start_date,
                end_date=period.end_date,
                completed=completed,
                due_uncompleted=due_uncompleted,
                undated_open=undated_open,
            )

        email_result: ReminderSendResult | None = None
        delivery_failed = False
        try:
            if email_pending:
                email_result = await self.reminder_delivery_service.send_digest(
                    to_email=user.email,
                    subject=subject,
                    text_body=text_body,
                    html_body=html_body,
                    idempotency_key=email_idempotency_key,
                )
        except ReminderDeliveryError as exc:
            logger.warning(
                "digest_delivery_failed",
                extra={
                    "event": "digest_delivery_failed",
                    "user_id": user.id,
                    "digest_type": mode,
                    "error_code": exc.error_code,
                },
            )
            self._upsert_dispatch(
                user=user,
                mode=mode,
                period=period,
                status="failed",
                idempotency_key=email_idempotency_key,
                attempted_at=now_utc,
                provider_message_id=None,
                last_error_code=exc.error_code,
            )
            delivery_failed = True

        if email_result is not None:
            self._upsert_dispatch(
                user=user,
                mode=mode,
                period=period,
                channel="email",
                status="sent",
                idempotency_key=email_idempotency_key,
                attempted_at=now_utc,
                provider_message_id=email_result.provider_message_id,
                last_error_code=None,
            )
        if push_pending:
            try:
                push_result = await self.pushover_service.send(
                    user_key=self.pushover_service.decrypt_user_key(
                        preferences.pushover_user_key_encrypted or ""
                    ),
                    title="Gust Daily Brief" if mode == "daily" else "Gust Weekly Summary",
                    message=push_body,
                    url=self._frontend_tasks_url() or "https://gust.app/tasks",
                    ttl_seconds=24 * 60 * 60 if mode == "daily" else 7 * 24 * 60 * 60,
                    html_enabled=True,
                )
                self._upsert_dispatch(
                    user=user,
                    mode=mode,
                    period=period,
                    channel="pushover",
                    status="sent",
                    idempotency_key=push_idempotency_key,
                    attempted_at=now_utc,
                    provider_message_id=push_result.request_id,
                    last_error_code=None,
                )
            except PushoverDeliveryError as exc:
                self._upsert_dispatch(
                    user=user,
                    mode=mode,
                    period=period,
                    channel="pushover",
                    status="failed",
                    idempotency_key=push_idempotency_key,
                    attempted_at=now_utc,
                    provider_message_id=None,
                    last_error_code=exc.error_code,
                )
                delivery_failed = True
        if delivery_failed:
            return "failed"
        logger.info(
            "digest_sent",
            extra={
                "event": "digest_sent",
                "user_id": user.id,
                "digest_type": mode,
            },
        )
        return "sent"

    def _upsert_dispatch(
        self,
        *,
        user: UserRecord,
        mode: DigestMode,
        period: DigestPeriod,
        channel: Literal["email", "pushover"] = "email",
        status: DigestDispatchStatus,
        idempotency_key: str,
        attempted_at: datetime,
        provider_message_id: str | None,
        last_error_code: str | None,
    ) -> None:
        with internal_job_connection_scope(self.settings.database_url) as connection:
            upsert_digest_dispatch(
                connection,
                user_id=user.id,
                digest_type=mode,
                channel=channel,
                period_start_date=period.start_date,
                period_end_date=period.end_date,
                status=status,
                idempotency_key=idempotency_key,
                attempted_at=attempted_at,
                provider_message_id=provider_message_id,
                last_error_code=last_error_code,
            )

    def _resolve_period(self, *, mode: DigestMode, now_utc: datetime) -> DigestPeriod:
        now_local = now_utc.astimezone(DIGEST_TIMEZONE)
        today_local = now_local.date()
        if mode == "daily":
            return DigestPeriod(start_date=today_local, end_date=today_local)

        # Monday-start week in fixed Eastern timezone.
        week_start = today_local - timedelta(days=today_local.weekday())
        week_end = week_start + timedelta(days=6)
        completed_start_local = datetime.combine(week_start, time.min, tzinfo=DIGEST_TIMEZONE)
        completed_end_local = datetime.combine(week_end, time.max, tzinfo=DIGEST_TIMEZONE)
        return DigestPeriod(
            start_date=week_start,
            end_date=week_end,
            completed_start_utc=completed_start_local.astimezone(UTC),
            completed_end_utc=completed_end_local.astimezone(UTC),
        )

    def _build_daily_text_body(
        self,
        *,
        user: UserRecord,
        period: DigestPeriod,
        due_today: list[DigestTaskRecord],
        overdue: list[DigestTaskRecord],
        undated_open: list[DigestTaskRecord],
    ) -> str:
        lines = [
            "Gust Daily Brief",
            f"Date (Eastern): {period.start_date.isoformat()}",
            f"User: {user.email}",
            "",
            "Due today:",
        ]
        lines.extend(self._format_task_lines(due_today, include_completed_at=False))
        lines.append("")
        lines.append("Overdue (still open):")
        lines.extend(self._format_task_lines(overdue, include_completed_at=False))
        lines.append("")
        lines.append("Pending without a due date:")
        lines.extend(self._format_task_title_only_lines(undated_open))
        tasks_url = self._frontend_tasks_url()
        home_url = self._frontend_home_url()
        if tasks_url:
            lines.extend(["", f"Open Gust: {tasks_url}"])
        if home_url:
            lines.append(f"On the web: {home_url}")
        return "\n".join(lines)

    def _build_weekly_text_body(
        self,
        *,
        user: UserRecord,
        period: DigestPeriod,
        completed: list[DigestTaskRecord],
        due_uncompleted: list[DigestTaskRecord],
        undated_open: list[DigestTaskRecord],
    ) -> str:
        lines = [
            "Gust Weekly Summary",
            (f"Week (Eastern): {period.start_date.isoformat()} to {period.end_date.isoformat()}"),
            f"User: {user.email}",
            "",
            "Completed this week:",
        ]
        lines.extend(self._format_task_lines(completed, include_completed_at=True))
        lines.append("")
        lines.append("Due this week and not completed:")
        lines.extend(self._format_task_lines(due_uncompleted, include_completed_at=False))
        lines.append("")
        lines.append("Pending without a due date:")
        lines.extend(self._format_task_title_only_lines(undated_open))
        tasks_url = self._frontend_tasks_url()
        home_url = self._frontend_home_url()
        if tasks_url:
            lines.extend(["", f"Open Gust: {tasks_url}"])
        if home_url:
            lines.append(f"On the web: {home_url}")
        return "\n".join(lines)

    def _build_daily_html_body(
        self,
        *,
        user: UserRecord,
        period: DigestPeriod,
        due_today: list[DigestTaskRecord],
        overdue: list[DigestTaskRecord],
        undated_open: list[DigestTaskRecord],
    ) -> str:
        sections = [
            self._build_html_section(
                section_id="due-today",
                title="Due today",
                body=self._format_task_html_list(due_today, include_completed_at=False),
                icon=self._icon_calendar(color=COLOR_BLUE),
                accent_color="#EAF3FA",
            ),
            self._build_html_section(
                section_id="overdue-open",
                title="Overdue (still open)",
                body=self._format_task_html_list(overdue, include_completed_at=False),
                icon=self._icon_alert_triangle(color=COLOR_RED),
                accent_color="#FFECE8",
            ),
            self._build_html_section(
                section_id="pending-undated",
                title="Pending without a due date",
                body=self._format_task_title_only_html_list(undated_open),
                icon=self._icon_inbox(color=COLOR_ORANGE),
                accent_color="#FFF7E7",
            ),
        ]
        return self._build_html_email(
            heading="Gust Daily Brief",
            subheading=f"Date (Eastern): {period.start_date.isoformat()}",
            user=user,
            sections=sections,
        )

    def _build_weekly_html_body(
        self,
        *,
        user: UserRecord,
        period: DigestPeriod,
        completed: list[DigestTaskRecord],
        due_uncompleted: list[DigestTaskRecord],
        undated_open: list[DigestTaskRecord],
    ) -> str:
        sections = [
            self._build_html_section(
                section_id="completed-weekly",
                title="Completed this week",
                body=self._format_task_html_list(completed, include_completed_at=True),
                icon=self._icon_check_circle(color=COLOR_GREEN),
                accent_color="#ECF4E9",
            ),
            self._build_html_section(
                section_id="due-uncompleted-weekly",
                title="Due this week and not completed",
                body=self._format_task_html_list(due_uncompleted, include_completed_at=False),
                icon=self._icon_calendar(color=COLOR_BLUE),
                accent_color="#EAF3FA",
            ),
            self._build_html_section(
                section_id="pending-undated-weekly",
                title="Pending without a due date",
                body=self._format_task_title_only_html_list(undated_open),
                icon=self._icon_inbox(color=COLOR_ORANGE),
                accent_color="#FFF7E7",
            ),
        ]
        return self._build_html_email(
            heading="Gust Weekly Summary",
            subheading=(
                f"Week (Eastern): {period.start_date.isoformat()} to {period.end_date.isoformat()}"
            ),
            user=user,
            sections=sections,
        )

    def _build_html_email(
        self,
        *,
        heading: str,
        subheading: str,
        user: UserRecord,
        sections: list[str],
    ) -> str:
        home_url = self._frontend_home_url()
        tasks_url = self._frontend_tasks_url()
        logo_url = self._frontend_logo_url()
        user_icon = self._icon_user(color="#FFFFFF")
        body_left_indent_px = 0
        subheading_html = html.escape(subheading)
        if ": " in subheading:
            label, detail = subheading.split(": ", 1)
            subheading_html = (
                f"{html.escape(label)}: "
                f'<span style="color:{COLOR_PURPLE};font-weight:700;">{html.escape(detail)}</span>'
            )

        brand_open = (
            f'<a href="{html.escape(home_url)}" style="text-decoration:none;color:#111827;">'
            if home_url
            else '<span style="color:#111827;">'
        )
        brand_close = "</a>" if home_url else "</span>"
        logo_html = ""
        if logo_url:
            logo_html = (
                f'<img src="{html.escape(logo_url)}" alt="Gust" width="40" height="40" '
                'style="display:block;width:40px;height:40px;border:0;outline:none;'
                'text-decoration:none;border-radius:12px;" />'
            )

        cta_html = ""
        if tasks_url:
            cta_html = (
                f'<tr><td style="padding:0 0 20px {body_left_indent_px}px;">'
                f'<a href="{html.escape(tasks_url)}" '
                'style="display:inline-block;background:#A684FF;'
                "background-image:radial-gradient(circle at top, rgba(186,158,255,0.92), "
                "rgba(132,85,239,0.82));color:#ffffff;text-decoration:none;font-weight:700;"
                'font-size:14px;line-height:14px;padding:12px 16px;border-radius:12px;">'
                "Open Gust</a>"
                "</td></tr>"
            )

        footer_html = ""
        if home_url:
            escaped_home = html.escape(home_url)
            footer_html = (
                f'<tr><td style="padding:0 0 20px {body_left_indent_px}px;color:#6b7280;'
                'font-size:12px;line-height:18px;">'
                f'Gust on the web: <a href="{escaped_home}" '
                f'style="color:{COLOR_PURPLE};text-decoration:none;">'
                f"{escaped_home}</a>"
                "</td></tr>"
            )

        return "".join(
            [
                "<!doctype html>",
                '<html><body style="margin:0;padding:0;background:#ffffff;">',
                '<table role="presentation" width="100%" cellpadding="0" cellspacing="0" ',
                'style="background:#ffffff;margin:0;padding:20px 16px;font-family:Arial,Helvetica,',
                'sans-serif;">',
                "<tr><td>",
                '<table role="presentation" width="100%" cellpadding="0" cellspacing="0">',
                '<tr><td style="padding:0 0 4px 0;">',
                '<table role="presentation" width="100%" cellpadding="0" cellspacing="0"><tr>'
                '<td style="width:52px;vertical-align:middle;padding-right:10px;">',
                f"{brand_open}{logo_html}{brand_close}",
                '</td><td style="vertical-align:middle;">',
                f'{brand_open}<div style="font-size:22px;line-height:28px;font-weight:700;">',
                f"{html.escape(heading)}</div>",
                '<div style="font-size:13px;line-height:20px;color:#4b5563;margin-top:4px;">',
                f"{subheading_html}</div>{brand_close}",
                "</td></tr></table></td></tr>",
                f'<tr><td style="padding:0 0 12px {body_left_indent_px}px;">',
                '<table role="presentation" cellpadding="0" cellspacing="0" '
                'style="background:#111111;border-radius:10px;" data-user-row="true"><tr><td '
                'style="padding:8px 10px;color:#ffffff;font-size:13px;line-height:18px;">',
                f"{user_icon} <strong>User:</strong> {html.escape(user.email)}",
                "</td></tr></table></td></tr>",
                f'<tr><td style="padding:0 0 0 {body_left_indent_px}px;">',
                "".join(sections),
                "</td></tr>",
                cta_html,
                footer_html,
                "</table></td></tr></table></body></html>",
            ]
        )

    def _build_html_section(
        self,
        *,
        section_id: str,
        title: str,
        body: str,
        icon: str,
        accent_color: str,
    ) -> str:
        return (
            f'<table role="presentation" width="100%" cellpadding="0" cellspacing="0" '
            f'style="background:#ffffff;border-radius:14px;margin:0 0 12px 0;" '
            f'data-section="{html.escape(section_id)}">'
            '<tr><td style="padding:10px 0;">'
            '<table role="presentation" width="100%" cellpadding="0" cellspacing="0"><tr>'
            f'<td style="background:{html.escape(accent_color)};border-radius:10px;'
            'font-size:15px;line-height:20px;font-weight:700;color:#1f2937;padding:8px 10px;">'
            f"{icon} {html.escape(title)}</td></tr></table>"
            '<div style="height:8px;line-height:8px;">&nbsp;</div>'
            f"{body}"
            "</td></tr></table>"
        )

    def _format_task_lines(
        self,
        tasks: list[DigestTaskRecord],
        *,
        include_completed_at: bool,
    ) -> list[str]:
        if not tasks:
            return ["- None"]

        lines: list[str] = []
        for task in tasks:
            detail_parts = [
                f"group: {task.group_name}",
                f"due: {task.due_date.isoformat() if task.due_date else 'none'}",
                f"recurrence: {self._format_recurrence(task)}",
            ]
            if include_completed_at and task.completed_at is not None:
                completed_local = task.completed_at.astimezone(DIGEST_TIMEZONE)
                detail_parts.append(f"completed: {completed_local.strftime('%Y-%m-%d %H:%M %Z')}")
            lines.append(f"- {task.title} ({'; '.join(detail_parts)})")
        return lines

    def _format_task_title_only_lines(self, tasks: list[DigestTaskRecord]) -> list[str]:
        if not tasks:
            return ["- None"]
        return [f"- {task.title}" for task in tasks]

    def _format_task_html_list(
        self,
        tasks: list[DigestTaskRecord],
        *,
        include_completed_at: bool,
    ) -> str:
        if not tasks:
            return '<p style="margin:0;color:#6b7280;font-size:13px;line-height:18px;">None</p>'

        grouped_tasks: dict[str, list[DigestTaskRecord]] = {}
        for task in tasks:
            group_label = self._task_group_label(task)
            grouped_tasks.setdefault(group_label, []).append(task)

        cards: list[str] = []
        for group_label in sorted(grouped_tasks, key=str.casefold):
            task_rows = "".join(
                self._build_group_task_row(task, include_completed_at=include_completed_at)
                for task in sorted(grouped_tasks[group_label], key=self._task_sort_key)
            )
            cards.append(
                '<table role="presentation" width="100%" cellpadding="0" cellspacing="0" '
                'style="background:#f8fafc;border-radius:12px;'
                'margin:0 0 10px 0;" data-group-card="true"><tr><td style="padding:10px 10px;">'
                f'<div style="font-size:12px;line-height:16px;font-weight:700;'
                f"letter-spacing:0.02em;text-transform:uppercase;color:{COLOR_PURPLE};"
                'margin-bottom:8px;">'
                f"{html.escape(group_label)}</div>"
                f"{task_rows}"
                "</td></tr></table>"
            )
        return "".join(cards)

    def _format_task_title_only_html_list(self, tasks: list[DigestTaskRecord]) -> str:
        if not tasks:
            return '<p style="margin:0;color:#6b7280;font-size:12px;line-height:17px;">None</p>'

        items = [
            '<li style="margin:0 0 4px 16px;color:#4b5563;font-size:12px;line-height:17px;">'
            f"{html.escape(task.title)}</li>"
            for task in tasks
        ]
        return (
            f'<ul style="margin:0;padding:0;" data-flat-pending-list="true">{"".join(items)}</ul>'
        )

    def _build_group_task_row(self, task: DigestTaskRecord, *, include_completed_at: bool) -> str:
        recurrence = self._format_recurrence(task)
        chips = [
            self._build_metadata_chip(
                label=f"Due: {task.due_date.isoformat() if task.due_date else 'none'}",
                background="#EAF3FA",
                color=COLOR_BLUE,
            ),
            self._build_metadata_chip(
                label=f"Group: {self._task_group_label(task)}",
                background="#F2EDFF",
                color=COLOR_PURPLE,
            ),
            self._build_metadata_chip(
                label=f"Recurrence: {recurrence}",
                background="#FFF7E7",
                color=COLOR_ORANGE,
            ),
        ]
        if include_completed_at and task.completed_at is not None:
            completed_local = task.completed_at.astimezone(DIGEST_TIMEZONE)
            chips.append(
                self._build_metadata_chip(
                    label=f"Completed: {completed_local.strftime('%Y-%m-%d %H:%M %Z')}",
                    background="#ECF4E9",
                    color=COLOR_GREEN,
                )
            )

        return (
            '<div data-task-row="true" style="padding:8px 0;border-top:1px solid #e5e7eb;">'
            f'<div style="font-size:14px;line-height:19px;font-weight:700;color:#111827;">'
            f"{html.escape(task.title)}</div>"
            '<div style="margin-top:4px;">'
            f"{''.join(chips)}"
            "</div></div>"
        )

    def _build_metadata_chip(self, *, label: str, background: str, color: str) -> str:
        return (
            f'<span style="display:inline-block;background:{background};color:{color};'
            "border-radius:999px;padding:2px 8px;margin:0 6px 6px 0;font-size:11px;"
            f'line-height:15px;font-weight:600;">{html.escape(label)}</span>'
        )

    def _task_sort_key(self, task: DigestTaskRecord) -> tuple[date, str]:
        due_sort = task.due_date if task.due_date is not None else date.max
        return (due_sort, task.title.casefold())

    def _task_group_label(self, task: DigestTaskRecord) -> str:
        group_name = task.group_name.strip() if task.group_name else ""
        return group_name if group_name else "Other"

    def _icon_calendar(self, *, color: str) -> str:
        return self._icon_svg(name="calendar", color=color, data_lucide="calendar")

    def _icon_alert_triangle(self, *, color: str) -> str:
        return self._icon_svg(
            name="triangle-alert",
            color=color,
            data_lucide="triangle-alert",
        )

    def _icon_inbox(self, *, color: str) -> str:
        return self._icon_svg(name="inbox", color=color, data_lucide="inbox")

    def _icon_user(self, *, color: str) -> str:
        return self._icon_svg(name="user", color=color, data_lucide="user")

    def _icon_check_circle(self, *, color: str) -> str:
        return self._icon_svg(
            name="circle-check",
            color=color,
            data_lucide="circle-check",
        )

    def _icon_svg(self, *, name: str, color: str, data_lucide: str) -> str:
        color_hex = color if color.startswith("#") else f"#{color}"
        stroke_color = html.escape(color_hex)
        glyph_by_name = {
            "calendar": (
                '<rect x="3" y="4" width="18" height="18" rx="2" ry="2"></rect>'
                '<line x1="16" y1="2" x2="16" y2="6"></line>'
                '<line x1="8" y1="2" x2="8" y2="6"></line>'
                '<line x1="3" y1="10" x2="21" y2="10"></line>'
            ),
            "triangle-alert": (
                '<path d="M10.29 3.86 1.82 18a2 2 0 0 0 1.71 3h16.94a2 2 0 0 0 1.71-3L13.71 '
                '3.86a2 2 0 0 0-3.42 0Z"></path>'
                '<line x1="12" y1="9" x2="12" y2="13"></line>'
                '<line x1="12" y1="17" x2="12.01" y2="17"></line>'
            ),
            "inbox": (
                '<polyline points="22 12 16 12 14 15 10 15 8 12 2 12"></polyline>'
                '<path d="M5.45 5.11 2 12v6a2 2 0 0 0 2 2h16a2 2 0 0 0 2-2v-6l-3.45-6.89'
                'A2 2 0 0 0 16.76 4H7.24a2 2 0 0 0-1.79 1.11z"></path>'
            ),
            "user": (
                '<path d="M20 21a8 8 0 0 0-16 0"></path><circle cx="12" cy="7" r="4"></circle>'
            ),
            "circle-check": (
                '<circle cx="12" cy="12" r="10"></circle><path d="m9 12 2 2 4-4"></path>'
            ),
        }
        glyph = glyph_by_name.get(name, '<circle cx="12" cy="12" r="9"></circle>')
        return (
            f'<span data-lucide="{html.escape(data_lucide)}" '
            'style="display:inline-block;vertical-align:-2px;margin-right:6px;line-height:0;">'
            '<svg xmlns="http://www.w3.org/2000/svg" width="14" height="14" viewBox="0 0 24 24" '
            f'fill="none" stroke="{stroke_color}" stroke-width="2" stroke-linecap="round" '
            f'stroke-linejoin="round" aria-hidden="true">{glyph}</svg>'
            "</span>"
        )

    def _frontend_home_url(self) -> str | None:
        if not self.settings.frontend_app_url:
            return None
        return self.settings.frontend_app_url.rstrip("/")

    def _frontend_tasks_url(self) -> str | None:
        home_url = self._frontend_home_url()
        if not home_url:
            return None
        return f"{home_url}/tasks"

    def _frontend_logo_url(self) -> str | None:
        home_url = self._frontend_home_url()
        if not home_url:
            return None
        return f"{home_url}{DIGEST_LOGO_PATH}"

    def _format_recurrence(self, task: DigestTaskRecord) -> str:
        if task.recurrence_frequency is None:
            return "none"
        if task.recurrence_frequency == "daily":
            return "daily"
        if task.recurrence_frequency == "weekly":
            if task.recurrence_weekday is None:
                return "weekly"
            weekday_names = [
                "Sunday",
                "Monday",
                "Tuesday",
                "Wednesday",
                "Thursday",
                "Friday",
                "Saturday",
            ]
            return f"weekly ({weekday_names[task.recurrence_weekday]})"
        if task.recurrence_frequency == "monthly":
            if task.recurrence_day_of_month is None:
                return "monthly"
            return f"monthly (day {task.recurrence_day_of_month})"
        return task.recurrence_frequency


def eligible_digests(now: datetime) -> list[Literal["daily", "weekly"]]:
    eastern = now.astimezone(DIGEST_TIMEZONE)
    minutes = eastern.hour * 60 + eastern.minute
    modes: list[Literal["daily", "weekly"]] = []
    if 8 * 60 + 30 <= minutes < 10 * 60 + 30:
        modes.append("daily")
    if eastern.weekday() == 6 and 9 * 60 <= minutes < 11 * 60:
        modes.append("weekly")
    return modes
