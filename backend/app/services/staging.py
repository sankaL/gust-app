"""Staging service for managing extracted tasks before approval."""

from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import UTC, date, datetime
from zoneinfo import ZoneInfo

from app.core.concurrency import blocking
from app.core.errors import (
    ExtractedTaskNotFoundError,
    ExtractedTaskStateConflictError,
    GroupNotFoundError,
    InvalidTaskError,
)
from app.core.input_safety import MAX_TITLE_CHARS, validate_plain_text
from app.core.settings import Settings
from app.core.timing import timed_stage
from app.db.engine import user_connection_scope
from app.db.repositories import (
    ExtractedTaskRecord,
    GroupContextRecord,
    GroupRecord,
    TaskRecord,
    create_extracted_task,
    create_subtasks,
    create_task,
    delete_extracted_tasks_by_capture,
    get_extracted_task,
    get_group,
    get_user,
    list_extracted_tasks,
    update_extracted_task,
    update_extracted_task_due_date,
    update_extracted_task_status,
)
from app.services.extraction_models import ExtractedTaskCandidate, ExtractorPayload
from app.services.task_rules import (
    RecurrenceInput,
    normalize_task_description,
    normalize_task_fields,
)
from app.services.task_service import TaskService

logger = logging.getLogger("gust.api")

_EXTRACTED_TASK_UPDATE_FIELDS = {
    "title",
    "description",
    "group_id",
    "due_date",
    "reminder_at",
    "reminder_date",
    "recurrence_frequency",
    "recurrence_weekday",
    "recurrence_day_of_month",
    "recurrence_month",
    "subtask_titles",
}
_RECURRENCE_FIELDS = {
    "recurrence_frequency",
    "recurrence_weekday",
    "recurrence_day_of_month",
    "recurrence_month",
}
_RECURRENCE_FREQUENCIES = {"daily", "weekly", "monthly", "yearly"}


@dataclass
class StagingResult:
    extracted_tasks: list[ExtractedTaskRecord]


@dataclass
class ApproveResult:
    task: TaskRecord
    extracted_task_id: str


class StagingService:
    def __init__(self, *, settings: Settings) -> None:
        self.settings = settings

    @blocking
    def store_extracted_tasks(
        self,
        *,
        user_id: str,
        capture_id: str,
        extracted_payload: ExtractorPayload,
        groups: list[GroupContextRecord],
        inbox_group: GroupRecord,
        user_timezone: str,
        replace_pending: bool = False,
        ios_routing: bool = False,
    ) -> StagingResult:
        """Store extracted tasks in staging table.

        Args:
            user_id: User ID.
            capture_id: Capture ID.
            extracted_payload: Extracted tasks from extraction service.
            groups: User's groups for context.
            inbox_group: User's inbox group.
            user_timezone: User's timezone.

        Returns:
            StagingResult with list of created extracted tasks.
        """
        groups_by_id = {group.id: group for group in groups}
        groups_by_name = {group.name.lower(): group for group in groups}

        extracted_tasks: list[ExtractedTaskRecord] = []

        with user_connection_scope(self.settings.database_url, user_id=user_id) as connection:
            previous = (
                list_extracted_tasks(
                    connection,
                    user_id=user_id,
                    capture_id=capture_id,
                )
                if replace_pending
                else []
            )
            resolved = {row.title.casefold().strip() for row in previous if row.status != "pending"}
            had_candidate_error = False
            for candidate in extracted_payload.tasks:
                if candidate.title.casefold().strip() in resolved:
                    continue
                try:
                    # Resolve group
                    resolved_group = self._resolve_candidate_group(
                        candidate=candidate,
                        inbox_group=inbox_group,
                        groups_by_id=groups_by_id,
                        groups_by_name=groups_by_name,
                        allow_alternative_fallback=not ios_routing,
                    )

                    # Determine if needs review based on confidence
                    if ios_routing:
                        resolved_group, needs_review = self._ios_group(
                            candidate, resolved_group, inbox_group
                        )
                    else:
                        needs_review = candidate.top_confidence < 0.7

                    # Normalize task fields
                    recurrence_input = None
                    if candidate.recurrence is not None:
                        recurrence_input = RecurrenceInput(
                            frequency=candidate.recurrence.frequency,
                            weekday=candidate.recurrence.weekday,
                            day_of_month=candidate.recurrence.day_of_month,
                            month=candidate.recurrence.month,
                        )

                    try:
                        normalized = normalize_task_fields(
                            title=candidate.title,
                            due_date=candidate.due_date,
                            reminder_at=candidate.reminder_at,
                            reminder_date=candidate.reminder_date,
                            recurrence=recurrence_input,
                            user_timezone=user_timezone,
                            # Lenient: accept AI-extracted tasks with imperfect datetime/recurrence
                            assume_utc_for_naive=True,
                            default_due_date_for_recurrence=True,
                        )
                    except ValueError:
                        # Skip invalid tasks
                        had_candidate_error = True
                        logger.warning(
                            "staging_task_normalization_failed",
                            extra={
                                "event": "staging_task_normalization_failed",
                                "user_id": user_id,
                                "capture_id": capture_id,
                            },
                        )
                        continue

                    if self._has_past_reminder(normalized, user_timezone=user_timezone):
                        needs_review = True
                        normalized.reminder_at = None
                        normalized.reminder_date = None

                    # Collect subtask titles from the candidate
                    subtask_titles = [s.title for s in candidate.subtasks if s.title.strip()]

                    # Create extracted task
                    extracted_task = create_extracted_task(
                        connection,
                        user_id=user_id,
                        capture_id=capture_id,
                        title=normalized.title,
                        description=normalize_task_description(
                            candidate.description, title=normalized.title
                        ),
                        group_id=resolved_group.id if resolved_group else inbox_group.id,
                        group_name=resolved_group.name if resolved_group else inbox_group.name,
                        due_date=normalized.due_date,
                        reminder_at=normalized.reminder_at,
                        reminder_date=normalized.reminder_date,
                        recurrence_frequency=normalized.recurrence_frequency,
                        recurrence_weekday=normalized.recurrence_weekday,
                        recurrence_day_of_month=normalized.recurrence_day_of_month,
                        recurrence_month=normalized.recurrence_month,
                        top_confidence=candidate.top_confidence,
                        needs_review=needs_review,
                        subtask_titles=subtask_titles or None,
                    )
                    extracted_tasks.append(extracted_task)

                except Exception as exc:
                    had_candidate_error = True
                    logger.warning(
                        "staging_task_creation_failed",
                        extra={
                            "event": "staging_task_creation_failed",
                            "user_id": user_id,
                            "capture_id": capture_id,
                            "error_type": type(exc).__name__,
                        },
                    )
                    continue

            if replace_pending and (extracted_tasks or not had_candidate_error):
                old_pending = [row.id for row in previous if row.status == "pending"]
                if old_pending:
                    delete_extracted_tasks_by_capture(
                        connection,
                        user_id=user_id,
                        capture_id=capture_id,
                        only_ids=old_pending,
                    )

        logger.info(
            "staging_tasks_stored",
            extra={
                "event": "staging_tasks_stored",
                "user_id": user_id,
                "capture_id": capture_id,
                "tasks_stored": len(extracted_tasks),
            },
        )

        return StagingResult(extracted_tasks=extracted_tasks)

    @staticmethod
    def _has_past_reminder(normalized, *, user_timezone: str) -> bool:
        now = datetime.now(UTC)
        if normalized.reminder_at is not None:
            return normalized.reminder_at <= now
        return (
            normalized.reminder_date is not None
            and normalized.reminder_date < now.astimezone(ZoneInfo(user_timezone)).date()
        )

    @blocking
    def approve_task(
        self,
        *,
        user_id: str,
        capture_id: str,
        extracted_task_id: str,
    ) -> ApproveResult:
        """Approve a single extracted task and create final task.

        Args:
            user_id: User ID.
            capture_id: Capture ID.
            extracted_task_id: Extracted task ID.

        Returns:
            ApproveResult with created task and extracted task ID.

        Raises:
            ExtractedTaskNotFoundError: If extracted task cannot be resolved for this user/capture.
            ExtractedTaskStateConflictError: If extracted task has already been processed.
        """
        with (
            timed_stage("db.staging.approve"),
            user_connection_scope(self.settings.database_url, user_id=user_id) as connection,
        ):
            extracted_task = get_extracted_task(
                connection, user_id=user_id, extracted_task_id=extracted_task_id, for_update=True
            )
            if extracted_task is None:
                raise ExtractedTaskNotFoundError()
            if extracted_task.capture_id != capture_id:
                raise ExtractedTaskNotFoundError()
            if extracted_task.status != "pending":
                raise ExtractedTaskStateConflictError()
            user = get_user(connection, user_id)
            if user is None:
                raise ExtractedTaskNotFoundError()

            task = self._approve_pending_task_in_connection(
                connection,
                user_id=user_id,
                capture_id=capture_id,
                extracted_task=extracted_task,
                user_timezone=user.timezone,
            )

        logger.info(
            "staging_task_approved",
            extra={
                "event": "staging_task_approved",
                "user_id": user_id,
                "capture_id": capture_id,
                "extracted_task_id": extracted_task_id,
                "task_id": task.id,
            },
        )

        return ApproveResult(task=task, extracted_task_id=extracted_task_id)

    @blocking
    def discard_task(
        self,
        *,
        user_id: str,
        capture_id: str,
        extracted_task_id: str,
    ) -> None:
        """Discard a single extracted task.

        Args:
            user_id: User ID.
            capture_id: Capture ID.
            extracted_task_id: Extracted task ID.

        Raises:
            ExtractedTaskNotFoundError: If extracted task cannot be resolved for this user/capture.
            ExtractedTaskStateConflictError: If extracted task has already been processed.
        """
        with (
            timed_stage("db.staging.discard"),
            user_connection_scope(self.settings.database_url, user_id=user_id) as connection,
        ):
            extracted_task = get_extracted_task(
                connection,
                user_id=user_id,
                extracted_task_id=extracted_task_id,
                for_update=True,
            )
            if extracted_task is None:
                raise ExtractedTaskNotFoundError()
            if extracted_task.capture_id != capture_id:
                raise ExtractedTaskNotFoundError()
            if extracted_task.status != "pending":
                raise ExtractedTaskStateConflictError()

            update_extracted_task_status(
                connection,
                user_id=user_id,
                extracted_task_id=extracted_task_id,
                status="discarded",
            )

        logger.info(
            "staging_task_discarded",
            extra={
                "event": "staging_task_discarded",
                "user_id": user_id,
                "capture_id": capture_id,
                "extracted_task_id": extracted_task_id,
            },
        )

    @blocking
    def update_task_due_date(
        self,
        *,
        user_id: str,
        capture_id: str,
        extracted_task_id: str,
        due_date: date | None,
    ) -> ExtractedTaskRecord:
        """Update the due date of an extracted task.

        Args:
            user_id: User ID.
            capture_id: Capture ID.
            extracted_task_id: Extracted task ID.
            due_date: Due date or None to clear.

        Returns:
            Updated extracted task record.

        Raises:
            ExtractedTaskNotFoundError: If extracted task cannot be found.
        """
        with user_connection_scope(self.settings.database_url, user_id=user_id) as connection:
            extracted_task = get_extracted_task(
                connection,
                user_id=user_id,
                extracted_task_id=extracted_task_id,
                for_update=True,
            )
            if extracted_task is None:
                raise ExtractedTaskNotFoundError()
            if extracted_task.capture_id != capture_id:
                raise ExtractedTaskNotFoundError()
            if extracted_task.status != "pending":
                raise ExtractedTaskStateConflictError()

            updated_task = update_extracted_task_due_date(
                connection,
                user_id=user_id,
                extracted_task_id=extracted_task_id,
                due_date=due_date,
            )

        logger.info(
            "staging_task_due_date_updated",
            extra={
                "event": "staging_task_due_date_updated",
                "user_id": user_id,
                "capture_id": capture_id,
                "extracted_task_id": extracted_task_id,
                "due_date": due_date,
            },
        )

        return updated_task

    @blocking
    def update_extracted_task(
        self,
        *,
        user_id: str,
        user_timezone: str,
        capture_id: str,
        extracted_task_id: str,
        updates: dict[str, object],
    ) -> ExtractedTaskRecord:
        """Update an extracted task with a partial set of fields.

        Args:
            user_id: User ID.
            user_timezone: User timezone (used for validation rules).
            capture_id: Capture ID.
            extracted_task_id: Extracted task ID.
            updates: A dict of fields to update. Keys not present are left unchanged. Values may be
                explicitly set to None to clear nullable fields.

        Returns:
            Updated extracted task record.

        Raises:
            ExtractedTaskNotFoundError: If extracted task cannot be found.
        """
        unknown_fields = set(updates) - _EXTRACTED_TASK_UPDATE_FIELDS
        if unknown_fields:
            raise InvalidTaskError("Extracted task update contains unsupported fields.")

        with user_connection_scope(self.settings.database_url, user_id=user_id) as connection:
            extracted_task = self._pending_extracted_task(
                connection,
                user_id=user_id,
                capture_id=capture_id,
                extracted_task_id=extracted_task_id,
            )
            values = self._normalize_extracted_task_updates(
                connection, user_id=user_id, extracted_task=extracted_task, updates=updates
            )

            updated_task = update_extracted_task(
                connection,
                user_id=user_id,
                extracted_task_id=extracted_task_id,
                values=values,
            )
            assert updated_task is not None

        logger.info(
            "staging_task_updated",
            extra={
                "event": "staging_task_updated",
                "user_id": user_id,
                "capture_id": capture_id,
                "extracted_task_id": extracted_task_id,
                "updated_fields": sorted(values.keys()),
            },
        )

        return updated_task

    def _pending_extracted_task(
        self, connection, *, user_id: str, capture_id: str, extracted_task_id: str
    ) -> ExtractedTaskRecord:
        task = get_extracted_task(connection, user_id=user_id, extracted_task_id=extracted_task_id)
        if task is None or task.capture_id != capture_id:
            raise ExtractedTaskNotFoundError()
        if task.status != "pending":
            raise ExtractedTaskStateConflictError()
        return task

    def _normalize_extracted_task_updates(
        self,
        connection,
        *,
        user_id: str,
        extracted_task: ExtractedTaskRecord,
        updates: dict[str, object],
    ) -> dict[str, object]:
        values = dict(updates)
        self._normalize_updated_title(values)
        if "description" in values:
            values["description"] = normalize_task_description(
                values["description"], title=str(values.get("title", extracted_task.title))
            )
        self._normalize_updated_group(connection, user_id=user_id, values=values)
        self._normalize_updated_subtasks(values)
        self._validate_updated_schedule(values, extracted_task)
        if _RECURRENCE_FIELDS & values.keys():
            self._normalize_updated_recurrence(values, extracted_task)
        return values

    def _normalize_updated_title(self, values: dict[str, object]) -> None:
        if "title" not in values:
            return
        title = values["title"]
        if not isinstance(title, str):
            raise InvalidTaskError("Title must be a string.")
        try:
            values["title"] = validate_plain_text(
                title, field_name="Title", max_length=MAX_TITLE_CHARS
            )
        except ValueError as exc:
            raise InvalidTaskError(str(exc)) from exc

    def _normalize_updated_group(
        self, connection, *, user_id: str, values: dict[str, object]
    ) -> None:
        if "group_id" not in values:
            return
        group_id = values["group_id"]
        if not isinstance(group_id, str) or not group_id.strip():
            raise InvalidTaskError("group_id is required.")
        group = get_group(connection, user_id=user_id, group_id=group_id)
        if group is None:
            raise GroupNotFoundError("Destination group could not be found.")
        values["group_name"] = group.name

    def _normalize_updated_subtasks(self, values: dict[str, object]) -> None:
        if "subtask_titles" not in values:
            return
        titles = values["subtask_titles"]
        if titles is None:
            values["subtask_titles"] = []
            return
        if not isinstance(titles, list):
            raise InvalidTaskError("subtask_titles must be a list.")
        values["subtask_titles"] = [self._normalize_subtask_title(title) for title in titles]

    def _normalize_subtask_title(self, title: object) -> str:
        if not isinstance(title, str):
            raise InvalidTaskError("Subtask title must be a string.")
        try:
            return validate_plain_text(
                title, field_name="Subtask title", max_length=MAX_TITLE_CHARS
            )
        except ValueError as exc:
            raise InvalidTaskError(str(exc)) from exc

    def _validate_updated_schedule(
        self, values: dict[str, object], extracted_task: ExtractedTaskRecord
    ) -> None:
        reminder_at: datetime | None = values.get("reminder_at", extracted_task.reminder_at)
        reminder_date: date | None = values.get("reminder_date", extracted_task.reminder_date)
        if reminder_at is not None and reminder_date is not None:
            raise InvalidTaskError(
                "Choose either a date-only reminder or a date-and-time reminder."
            )
        if (
            "reminder_at" in values
            and reminder_at is not None
            and (not isinstance(reminder_at, datetime) or reminder_at.tzinfo is None)
        ):
            raise InvalidTaskError("reminder_at must be an ISO datetime with timezone.")

    def _normalize_updated_recurrence(
        self, values: dict[str, object], extracted_task: ExtractedTaskRecord
    ) -> None:
        existing = extracted_task.recurrence_frequency
        existing_frequency = existing if existing in _RECURRENCE_FREQUENCIES else None
        frequency = values.get("recurrence_frequency", existing_frequency)
        weekday = values.get("recurrence_weekday", extracted_task.recurrence_weekday)
        day = values.get("recurrence_day_of_month", extracted_task.recurrence_day_of_month)
        month = values.get("recurrence_month", extracted_task.recurrence_month)
        weekday, day, month = self._validated_recurrence_parts(
            frequency=frequency, weekday=weekday, day=day, month=month
        )
        values.update(
            recurrence_frequency=frequency,
            recurrence_weekday=weekday,
            recurrence_day_of_month=day,
            recurrence_month=month,
        )

    def _validated_recurrence_parts(self, *, frequency, weekday, day, month):
        if frequency is None or frequency == "daily":
            return None, None, None
        if frequency == "weekly":
            return self._weekly_parts(weekday)
        if frequency == "monthly":
            return self._monthly_parts(day)
        if frequency == "yearly":
            return self._yearly_parts(month, day)
        raise InvalidTaskError(
            "recurrence_frequency must be one of daily, weekly, monthly, yearly, or null."
        )

    def _weekly_parts(self, weekday):
        if weekday is None or not isinstance(weekday, int):
            raise InvalidTaskError("Weekly recurrence requires a weekday (0-6).")
        if not 0 <= weekday <= 6:
            raise InvalidTaskError("Weekly recurrence weekday must be between 0 and 6.")
        return weekday, None, None

    def _monthly_parts(self, day):
        if day is None or not isinstance(day, int):
            raise InvalidTaskError("Monthly recurrence requires a day of month (1-31).")
        if not 1 <= day <= 31:
            raise InvalidTaskError("Monthly recurrence day must be between 1 and 31.")
        return None, day, None

    def _yearly_parts(self, month, day):
        if month is None or not isinstance(month, int):
            raise InvalidTaskError("Yearly recurrence requires a month (1-12).")
        if not 1 <= month <= 12:
            raise InvalidTaskError("Yearly recurrence month must be between 1 and 12.")
        if day is None or not isinstance(day, int):
            raise InvalidTaskError("Yearly recurrence requires a day of month (1-31).")
        if not 1 <= day <= 31:
            raise InvalidTaskError("Yearly recurrence day must be between 1 and 31.")
        return None, day, month

    async def approve_all(
        self,
        *,
        user_id: str,
        capture_id: str,
    ) -> list[ApproveResult]:
        """Approve all pending extracted tasks for a capture.

        Args:
            user_id: User ID.
            capture_id: Capture ID.

        Returns:
            List of ApproveResult with created tasks.
        """
        with timed_stage("db.staging.approve_all"):
            pending_tasks = await self.list_extracted_tasks(
                user_id=user_id, capture_id=capture_id, status="pending"
            )

            results: list[ApproveResult] = []
            for extracted_task in pending_tasks:
                try:
                    result = await self.approve_task(
                        user_id=user_id,
                        capture_id=capture_id,
                        extracted_task_id=extracted_task.id,
                    )
                    results.append(result)
                except Exception as exc:
                    logger.warning(
                        "staging_approve_all_task_failed",
                        extra={
                            "event": "staging_approve_all_task_failed",
                            "user_id": user_id,
                            "capture_id": capture_id,
                            "extracted_task_id": extracted_task.id,
                            "error_type": type(exc).__name__,
                        },
                    )
                    continue

        logger.info(
            "staging_approve_all_completed",
            extra={
                "event": "staging_approve_all_completed",
                "user_id": user_id,
                "capture_id": capture_id,
                "tasks_approved": len(results),
                "tasks_failed": len(pending_tasks) - len(results),
            },
        )

        return results

    @blocking
    def discard_all(
        self,
        *,
        user_id: str,
        capture_id: str,
    ) -> int:
        """Discard all pending extracted tasks for a capture.

        Args:
            user_id: User ID.
            capture_id: Capture ID.

        Returns:
            Number of tasks discarded.
        """
        with (
            timed_stage("db.staging.discard_all"),
            user_connection_scope(self.settings.database_url, user_id=user_id) as connection,
        ):
            pending_tasks = list_extracted_tasks(
                connection, user_id=user_id, capture_id=capture_id, status="pending"
            )

            for extracted_task in pending_tasks:
                update_extracted_task_status(
                    connection,
                    user_id=user_id,
                    extracted_task_id=extracted_task.id,
                    status="discarded",
                )

        logger.info(
            "staging_discard_all_completed",
            extra={
                "event": "staging_discard_all_completed",
                "user_id": user_id,
                "capture_id": capture_id,
                "tasks_discarded": len(pending_tasks),
            },
        )

        return len(pending_tasks)

    @blocking
    def list_extracted_tasks(
        self,
        *,
        user_id: str,
        capture_id: str | None = None,
        status: str | None = None,
    ) -> list[ExtractedTaskRecord]:
        """List extracted tasks for a user.

        Args:
            user_id: User ID.
            capture_id: Optional capture ID filter.
            status: Optional status filter.

        Returns:
            List of extracted tasks.
        """
        with (
            timed_stage("db.staging.list"),
            user_connection_scope(self.settings.database_url, user_id=user_id) as connection,
        ):
            return list_extracted_tasks(
                connection,
                user_id=user_id,
                capture_id=capture_id,
                status=status,
            )

    @blocking
    def get_extracted_task(
        self,
        *,
        user_id: str,
        extracted_task_id: str,
    ) -> ExtractedTaskRecord | None:
        """Get a single extracted task by ID.

        Args:
            user_id: User ID.
            extracted_task_id: Extracted task ID.

        Returns:
            Extracted task record or None if not found.
        """
        with user_connection_scope(self.settings.database_url, user_id=user_id) as connection:
            return get_extracted_task(
                connection,
                user_id=user_id,
                extracted_task_id=extracted_task_id,
            )

    def _approve_pending_task_in_connection(
        self,
        connection,
        *,
        user_id: str,
        capture_id: str,
        extracted_task: ExtractedTaskRecord,
        user_timezone: str,
    ) -> TaskRecord:
        if extracted_task.capture_id != capture_id:
            raise ExtractedTaskNotFoundError()
        if extracted_task.status != "pending":
            raise ExtractedTaskStateConflictError()

        task = create_task(
            connection,
            user_id=user_id,
            group_id=extracted_task.group_id,
            capture_id=capture_id,
            title=extracted_task.title,
            needs_review=extracted_task.needs_review,
            description=extracted_task.description,
            due_date=extracted_task.due_date,
            reminder_at=extracted_task.reminder_at,
            reminder_date=extracted_task.reminder_date,
            recurrence_frequency=extracted_task.recurrence_frequency,
            recurrence_weekday=extracted_task.recurrence_weekday,
            recurrence_day_of_month=extracted_task.recurrence_day_of_month,
            recurrence_month=extracted_task.recurrence_month,
        )
        TaskService._sync_task_reminder(
            connection,
            settings=self.settings,
            user_id=user_id,
            task=task,
            user_timezone=user_timezone,
            now=datetime.now(UTC),
        )

        if extracted_task.subtask_titles:
            create_subtasks(
                connection,
                user_id=user_id,
                task_id=task.id,
                titles=extracted_task.subtask_titles,
            )

        update_extracted_task_status(
            connection,
            user_id=user_id,
            extracted_task_id=extracted_task.id,
            status="approved",
        )

        return task

    async def re_extract(
        self,
        *,
        user_id: str,
        capture_id: str,
        transcript_text: str,
        extraction_service,
        groups: list[GroupContextRecord],
        inbox_group: GroupRecord,
        user_timezone: str,
    ) -> StagingResult:
        """Re-extract tasks from edited transcript.

        Args:
            user_id: User ID.
            capture_id: Capture ID.
            transcript_text: Edited transcript text.
            extraction_service: Extraction service instance.
            groups: User's groups for context.
            inbox_group: User's inbox group.
            user_timezone: User's timezone.

        Returns:
            StagingResult with new extracted tasks.
        """
        # Delete existing extracted tasks for this capture
        await self._delete_extracted_tasks(user_id=user_id, capture_id=capture_id)

        # Run extraction
        from zoneinfo import ZoneInfo

        from app.services.extraction import ExtractionRequest

        extraction_request = ExtractionRequest(
            transcript_text=transcript_text,
            user_timezone=user_timezone,
            current_local_date=datetime.now(ZoneInfo(user_timezone)).date(),
            groups=[self._group_context_payload(group) for group in groups],
        )

        raw_payload = await extraction_service.extract(request=extraction_request)
        extractor_payload = ExtractorPayload.model_validate(raw_payload)

        # Store new extracted tasks
        return await self.store_extracted_tasks(
            user_id=user_id,
            capture_id=capture_id,
            extracted_payload=extractor_payload,
            groups=groups,
            inbox_group=inbox_group,
            user_timezone=user_timezone,
        )

    @blocking
    def _delete_extracted_tasks(self, *, user_id: str, capture_id: str) -> None:
        with user_connection_scope(self.settings.database_url, user_id=user_id) as connection:
            delete_extracted_tasks_by_capture(connection, user_id=user_id, capture_id=capture_id)

    def _resolve_candidate_group(
        self,
        *,
        candidate: ExtractedTaskCandidate,
        inbox_group: GroupRecord,
        groups_by_id: dict[str, GroupContextRecord],
        groups_by_name: dict[str, GroupContextRecord],
        allow_alternative_fallback: bool = True,
    ) -> GroupContextRecord | None:
        """Resolve the best group for a candidate.

        Args:
            candidate: Extracted task candidate.
            inbox_group: User's inbox group.
            groups_by_id: Groups indexed by ID.
            groups_by_name: Groups indexed by lowercase name.

        Returns:
            Resolved group or None if should use inbox.
        """
        # Try group_id first
        if candidate.group_id and candidate.group_id in groups_by_id:
            return groups_by_id[candidate.group_id]

        # Try group_name
        if candidate.group_name:
            group = groups_by_name.get(candidate.group_name.strip().lower())
            if group is not None:
                return group

        if not allow_alternative_fallback:
            return None

        # Check alternative groups
        for alt in candidate.alternative_groups:
            if alt.group_id and alt.group_id in groups_by_id:
                return groups_by_id[alt.group_id]
            if alt.group_name:
                group = groups_by_name.get(alt.group_name.strip().lower())
                if group is not None:
                    return group

        return None

    @staticmethod
    def _ios_group(
        candidate: ExtractedTaskCandidate,
        group: GroupRecord | None,
        inbox: GroupRecord,
    ) -> tuple[GroupRecord, bool]:
        confidence = candidate.top_confidence
        tied = any(
            alt.confidence >= 0.5 and abs(confidence - alt.confidence) <= 0.100000001
            for alt in candidate.alternative_groups
        )
        if group is None or confidence < 0.5 or tied:
            return inbox, True
        return group, confidence < 0.8

    def _has_tie(self, candidate: ExtractedTaskCandidate) -> bool:
        """Check if there's a tie in group confidence.

        Args:
            candidate: Extracted task candidate.

        Returns:
            True if there's a tie, False otherwise.
        """
        if not candidate.alternative_groups:
            return False

        top_confidence = candidate.top_confidence
        for alt in candidate.alternative_groups:
            if abs(alt.confidence - top_confidence) < 0.01:
                return True

        return False

    def _group_context_payload(self, group: GroupContextRecord) -> dict[str, object]:
        """Convert group context to extraction payload format.

        Args:
            group: Group context record.

        Returns:
            Dictionary for extraction payload.
        """
        return {
            "id": group.id,
            "name": group.name,
            "description": group.description,
            "recent_task_titles": group.recent_task_titles,
        }
