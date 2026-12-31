from __future__ import annotations

from dataclasses import asdict
from datetime import date, datetime
from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, File, Form, Request, UploadFile, status
from pydantic import BaseModel, Field, field_validator

from app.core.dependencies import (
    SettingsDep,
    get_capture_service,
    get_current_session_context,
    get_staging_service,
    require_csrf,
)
from app.core.errors import InvalidCaptureError
from app.core.input_safety import (
    MAX_TASK_DESCRIPTION_CHARS,
    MAX_TITLE_CHARS,
    MAX_TRANSCRIPT_CHARS,
    validate_multiline_text,
    validate_optional_plain_text,
    validate_plain_text,
)
from app.db.repositories import SessionContext
from app.services.capture import (
    CaptureService,
    LocalSpeechEngine,
    ReviewCaptureResult,
    SubmitCaptureResult,
)
from app.services.staging import StagingService

router = APIRouter()

CaptureServiceDep = Annotated[CaptureService, Depends(get_capture_service)]
StagingServiceDep = Annotated[StagingService, Depends(get_staging_service)]
RequiredSessionContextDep = Annotated[SessionContext, Depends(require_csrf)]
AuthenticatedSessionContextDep = Annotated[SessionContext, Depends(get_current_session_context)]


class TextCaptureRequest(BaseModel):
    text: str
    client_capture_id: UUID | None = None
    recorded_at: datetime | None = None
    recorded_timezone: str | None = Field(default=None, max_length=80)
    retry_failed: bool = False
    # Set when an on-device recognizer produced this text from a recording.
    local_engine: LocalSpeechEngine | None = None

    @field_validator("text")
    @classmethod
    def _validate_text(cls, value: str) -> str:
        return validate_multiline_text(
            value,
            field_name="Text capture",
            max_length=MAX_TRANSCRIPT_CHARS,
        )


class SubmitCaptureRequest(BaseModel):
    transcript_text: str

    @field_validator("transcript_text")
    @classmethod
    def _validate_transcript_text(cls, value: str) -> str:
        return validate_multiline_text(
            value,
            field_name="Transcript",
            max_length=MAX_TRANSCRIPT_CHARS,
        )


class ExtractedTaskResponse(BaseModel):
    id: str
    capture_id: str
    title: str
    description: str | None = None
    group_id: str
    group_name: str | None
    due_date: str | None
    reminder_at: str | None
    reminder_date: str | None
    recurrence_frequency: str | None
    recurrence_weekday: int | None
    recurrence_day_of_month: int | None
    recurrence_month: int | None
    top_confidence: float
    needs_review: bool
    status: str
    subtask_titles: list[str]
    created_at: str
    updated_at: str


class CaptureAlertResponse(BaseModel):
    title: str
    body: str
    subtitle: str | None = None


class TranscriptionSourceResponse(BaseModel):
    provider: str
    model: str | None = None
    fallback_reason: str | None = None


class CaptureReviewResponse(BaseModel):
    capture_id: str
    status: str
    transcript_text: str
    # Pending staged tasks from auto-extraction, so the client can render review without a
    # second round trip.
    extracted_tasks: list[ExtractedTaskResponse] = Field(default_factory=list)
    # Local notification wording for the iPhone app. Null for every other client.
    alert: CaptureAlertResponse | None = None
    # The speech engine actually used. Null for typed captures.
    transcription: TranscriptionSourceResponse | None = None


class SkippedCaptureItemResponse(BaseModel):
    code: str
    message: str
    title: str | None = None


class SubmitCaptureResponse(BaseModel):
    capture_id: str
    status: str
    tasks_created_count: int
    tasks_flagged_for_review_count: int
    tasks_skipped_count: int
    zero_actionable: bool
    skipped_items: list[SkippedCaptureItemResponse]


class ReExtractRequest(BaseModel):
    transcript_text: str

    @field_validator("transcript_text")
    @classmethod
    def _validate_reextract_text(cls, value: str) -> str:
        return validate_multiline_text(
            value,
            field_name="Transcript",
            max_length=MAX_TRANSCRIPT_CHARS,
        )


class UpdateExtractedTaskRequest(BaseModel):
    title: str | None = None
    description: str | None = None
    group_id: str | None = None
    due_date: date | None = None
    reminder_at: datetime | None = None  # ISO datetime string (with timezone) or null
    reminder_date: date | None = None
    recurrence_frequency: Literal["daily", "weekly", "monthly", "yearly"] | None = None
    recurrence_weekday: int | None = None  # 0-6 for weekly
    recurrence_day_of_month: int | None = None  # 1-31 for monthly
    recurrence_month: int | None = None  # 1-12 for yearly
    subtask_titles: list[str] | None = None

    @field_validator("title")
    @classmethod
    def _validate_title(cls, value: str | None) -> str | None:
        if value is None:
            return None
        return validate_plain_text(value, field_name="Title", max_length=MAX_TITLE_CHARS)

    @field_validator("subtask_titles")
    @classmethod
    def _validate_subtask_titles(cls, value: list[str] | None) -> list[str] | None:
        if value is None:
            return None
        return [
            validate_plain_text(title, field_name="Subtask title", max_length=MAX_TITLE_CHARS)
            for title in value
        ]

    @field_validator("description")
    @classmethod
    def _validate_description(cls, value: str | None) -> str | None:
        return validate_optional_plain_text(
            value,
            field_name="Description",
            max_length=MAX_TASK_DESCRIPTION_CHARS,
        )


@router.post("/voice", response_model=CaptureReviewResponse, status_code=status.HTTP_201_CREATED)
async def create_voice_capture(
    audio: Annotated[UploadFile, File(...)],
    request: Request,
    session_context: RequiredSessionContextDep,
    capture_service: CaptureServiceDep,
    settings: SettingsDep,
    client_capture_id: Annotated[UUID | None, Form()] = None,
    recorded_at: Annotated[datetime | None, Form()] = None,
    recorded_timezone: Annotated[str | None, Form(max_length=80)] = None,
    retry_failed: Annotated[bool, Form()] = False,
) -> CaptureReviewResponse:
    content = await audio.read(settings.max_audio_upload_bytes + 1)
    if client_capture_id is not None:
        if recorded_at is None or recorded_timezone is None or audio.content_type != "audio/mp4":
            raise InvalidCaptureError("Recording metadata or format is invalid.")
        result = await capture_service.create_ios_capture(
            user_id=session_context.user.id,
            client_id=str(client_capture_id),
            recorded_at=recorded_at,
            timezone=recorded_timezone,
            retry_failed=retry_failed,
            audio=content,
        )
        return _build_review_response(result)
    result = await capture_service.create_voice_capture(
        user_id=session_context.user.id,
        audio_bytes=content,
        filename=audio.filename or "capture.webm",
        content_type=audio.content_type or "application/octet-stream",
        request_id=getattr(request.state, "request_id", None),
    )
    return _build_review_response(result)


@router.post("/text", response_model=CaptureReviewResponse, status_code=status.HTTP_201_CREATED)
async def create_text_capture(
    payload: TextCaptureRequest,
    session_context: RequiredSessionContextDep,
    capture_service: CaptureServiceDep,
) -> CaptureReviewResponse:
    if payload.client_capture_id is not None:
        if payload.recorded_at is None or payload.recorded_timezone is None:
            raise InvalidCaptureError("Recording date and timezone are required.")
        result = await capture_service.create_ios_capture(
            user_id=session_context.user.id,
            client_id=str(payload.client_capture_id),
            recorded_at=payload.recorded_at,
            timezone=payload.recorded_timezone,
            retry_failed=payload.retry_failed,
            text=payload.text,
            local_engine=payload.local_engine,
        )
        return _build_review_response(result)
    if payload.local_engine is not None:
        # Without a client ID a retry could stage the same recording twice.
        raise InvalidCaptureError("On-device recordings need a capture ID.")
    result = await capture_service.create_text_capture(
        user_id=session_context.user.id,
        text=payload.text,
    )
    return _build_review_response(result)


@router.post("/{capture_id}/submit", response_model=SubmitCaptureResponse)
async def submit_capture(
    capture_id: str,
    payload: SubmitCaptureRequest,
    session_context: RequiredSessionContextDep,
    capture_service: CaptureServiceDep,
) -> SubmitCaptureResponse:
    result = await capture_service.submit_capture(
        user_id=session_context.user.id,
        capture_id=capture_id,
        transcript_text=payload.transcript_text,
    )
    return _build_submit_response(result)


def _build_review_response(result: ReviewCaptureResult) -> CaptureReviewResponse:
    return CaptureReviewResponse(
        capture_id=result.capture_id,
        status=result.status,
        transcript_text=result.transcript_text,
        extracted_tasks=[_build_extracted_task_response(task) for task in result.extracted_tasks],
        alert=CaptureAlertResponse(**asdict(result.alert)) if result.alert else None,
        transcription=(
            TranscriptionSourceResponse(**asdict(result.transcription))
            if result.transcription
            else None
        ),
    )


def _build_submit_response(result: SubmitCaptureResult) -> SubmitCaptureResponse:
    return SubmitCaptureResponse(
        capture_id=result.capture_id,
        status=result.status,
        tasks_created_count=result.tasks_created_count,
        tasks_flagged_for_review_count=result.tasks_flagged_for_review_count,
        tasks_skipped_count=result.tasks_skipped_count,
        zero_actionable=result.zero_actionable,
        skipped_items=[
            SkippedCaptureItemResponse(code=item.code, message=item.message, title=item.title)
            for item in result.skipped_items
        ],
    )


def _build_extracted_task_response(task) -> ExtractedTaskResponse:
    return ExtractedTaskResponse(
        id=task.id,
        capture_id=task.capture_id,
        title=task.title,
        description=task.description,
        group_id=task.group_id,
        group_name=task.group_name,
        due_date=task.due_date.isoformat() if task.due_date else None,
        reminder_at=task.reminder_at.isoformat() if task.reminder_at else None,
        reminder_date=task.reminder_date.isoformat() if task.reminder_date else None,
        recurrence_frequency=task.recurrence_frequency,
        recurrence_weekday=task.recurrence_weekday,
        recurrence_day_of_month=task.recurrence_day_of_month,
        recurrence_month=task.recurrence_month,
        top_confidence=task.top_confidence,
        needs_review=task.needs_review,
        status=task.status,
        subtask_titles=task.subtask_titles,
        created_at=task.created_at.isoformat(),
        updated_at=task.updated_at.isoformat(),
    )


@router.get("/{capture_id}/extracted-tasks", response_model=list[ExtractedTaskResponse])
async def list_extracted_tasks(
    capture_id: str,
    session_context: AuthenticatedSessionContextDep,
    staging_service: StagingServiceDep,
) -> list[ExtractedTaskResponse]:
    extracted_tasks = await staging_service.list_extracted_tasks(
        user_id=session_context.user.id,
        capture_id=capture_id,
        status="pending",
    )
    return [_build_extracted_task_response(task) for task in extracted_tasks]


@router.post(
    "/{capture_id}/extracted-tasks/{task_id}/approve", response_model=ExtractedTaskResponse
)
async def approve_extracted_task(
    capture_id: str,
    task_id: str,
    session_context: RequiredSessionContextDep,
    staging_service: StagingServiceDep,
) -> ExtractedTaskResponse:
    await staging_service.approve_task(
        user_id=session_context.user.id,
        capture_id=capture_id,
        extracted_task_id=task_id,
    )
    # Fetch the approved extracted task to return the full response
    approved_task = await staging_service.get_extracted_task(
        user_id=session_context.user.id,
        extracted_task_id=task_id,
    )
    return _build_extracted_task_response(approved_task)


@router.post("/{capture_id}/extracted-tasks/{task_id}/discard", status_code=status.HTTP_200_OK)
async def discard_extracted_task(
    capture_id: str,
    task_id: str,
    session_context: RequiredSessionContextDep,
    staging_service: StagingServiceDep,
) -> dict[str, bool]:
    await staging_service.discard_task(
        user_id=session_context.user.id,
        capture_id=capture_id,
        extracted_task_id=task_id,
    )
    return {"discarded": True}


@router.patch("/{capture_id}/extracted-tasks/{task_id}", response_model=ExtractedTaskResponse)
async def update_extracted_task(
    capture_id: str,
    task_id: str,
    payload: UpdateExtractedTaskRequest,
    session_context: RequiredSessionContextDep,
    staging_service: StagingServiceDep,
) -> ExtractedTaskResponse:
    """Update an extracted task with multiple field updates."""
    updated_task = await staging_service.update_extracted_task(
        user_id=session_context.user.id,
        user_timezone=session_context.user.timezone,
        capture_id=capture_id,
        extracted_task_id=task_id,
        updates=payload.model_dump(exclude_unset=True),
    )
    return _build_extracted_task_response(updated_task)


@router.post(
    "/{capture_id}/extracted-tasks/approve-all", response_model=list[ExtractedTaskResponse]
)
async def approve_all_extracted_tasks(
    capture_id: str,
    session_context: RequiredSessionContextDep,
    staging_service: StagingServiceDep,
) -> list[ExtractedTaskResponse]:
    await staging_service.approve_all(
        user_id=session_context.user.id,
        capture_id=capture_id,
    )
    # Fetch all approved extracted tasks to return the full responses
    approved_tasks = await staging_service.list_extracted_tasks(
        user_id=session_context.user.id,
        capture_id=capture_id,
        status="approved",
    )
    return [_build_extracted_task_response(task) for task in approved_tasks]


@router.post("/{capture_id}/extracted-tasks/discard-all", status_code=status.HTTP_200_OK)
async def discard_all_extracted_tasks(
    capture_id: str,
    session_context: RequiredSessionContextDep,
    staging_service: StagingServiceDep,
) -> dict[str, int]:
    count = await staging_service.discard_all(
        user_id=session_context.user.id,
        capture_id=capture_id,
    )
    return {"discarded_count": count}


@router.post("/{capture_id}/re-extract", response_model=list[ExtractedTaskResponse])
async def re_extract_capture(
    capture_id: str,
    payload: ReExtractRequest,
    session_context: RequiredSessionContextDep,
    capture_service: CaptureServiceDep,
) -> list[ExtractedTaskResponse]:
    result = await capture_service.re_extract_capture(
        user_id=session_context.user.id,
        capture_id=capture_id,
        transcript_text=payload.transcript_text,
    )
    return [_build_extracted_task_response(task) for task in result.extracted_tasks]


class CompleteCaptureRequest(BaseModel):
    pass


@router.post("/{capture_id}/complete", status_code=status.HTTP_200_OK)
async def complete_capture(
    capture_id: str,
    session_context: RequiredSessionContextDep,
    capture_service: CaptureServiceDep,
) -> dict[str, str]:
    """Mark a capture as completed after all staging tasks are resolved.

    This endpoint transitions the capture status to 'completed', indicating
    that the user has finished reviewing and resolving all extracted tasks.
    """
    await capture_service.complete_capture(
        user_id=session_context.user.id,
        capture_id=capture_id,
    )
    return {"status": "completed"}


@router.get("/pending-tasks", response_model=list[ExtractedTaskResponse])
async def list_pending_tasks(
    session_context: AuthenticatedSessionContextDep,
    staging_service: StagingServiceDep,
) -> list[ExtractedTaskResponse]:
    """List all pending extracted tasks for the current user.

    This endpoint returns pending tasks across ALL captures, enabling a persistent
    pending list that accumulates over time until the user approves or discards each task.
    """
    extracted_tasks = await staging_service.list_extracted_tasks(
        user_id=session_context.user.id,
        status="pending",
    )
    return [_build_extracted_task_response(task) for task in extracted_tasks]
