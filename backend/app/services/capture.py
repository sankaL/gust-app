from __future__ import annotations

import asyncio
import hashlib
import logging
from collections.abc import Awaitable
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta
from typing import Literal, Protocol, TypeVar
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from pydantic import ValidationError

from app.core.action_locks import ActionLockBusyError, user_action_lock
from app.core.concurrency import blocking
from app.core.errors import (
    AIServiceQuotaExceededError,
    CaptureNotFoundError,
    CaptureStateConflictError,
    ConfigurationError,
    ExtractionFailedError,
    InvalidCaptureError,
    InvalidConfigurationError,
    RateLimitExceededError,
    TranscriptionFailedError,
    TranscriptionNoSpeechError,
    TranscriptionProviderInvalidResponseError,
    TranscriptionProviderRejectedError,
    TranscriptionProviderUnavailableError,
    TranscriptionTimeoutError,
)
from app.core.input_safety import (
    sanitize_for_log,
    validate_audio_content_type,
    validate_audio_size,
    validate_multiline_text,
    validate_upload_filename,
)
from app.core.settings import Settings
from app.core.timing import timed_stage
from app.db.engine import user_connection_scope
from app.db.repositories import (
    CaptureRecord,
    ExtractedTaskRecord,
    GroupContextRecord,
    GroupRecord,
    create_capture,
    create_subtasks,
    create_task,
    ensure_inbox_group,
    get_capture,
    get_client_capture,
    get_user,
    list_extracted_tasks,
    list_groups_with_recent_tasks,
    update_capture,
)
from app.services.apple_push import get_installation
from app.services.cloud_transcription import (
    CloudVoiceContext,
    TranscriptionClient,
    transcribe_in_cloud,
)
from app.services.extraction import (
    ClaudeExtractionService,
    ExtractionProviderAccountError,
    ExtractionRequest,
    ExtractionServiceError,
    ExtractorMalformedResponseError,
)
from app.services.extraction_guardrails import (
    GuardedIntent,
    build_fallback_title,
    detect_guarded_intents,
    find_missing_guarded_intents,
)
from app.services.extraction_models import (
    ExtractedTaskCandidate,
    ExtractorPayload,
)
from app.services.model_preferences import (
    ModelSelection,
    default_selection,
    load_selection,
    load_selection_in_connection,
    options,
    parse_stored_selection,
)
from app.services.openrouter_models import (
    DECISION_MODELS,
    GPT_TERRA_MODEL,
    MUSE_MODEL,
    OpenRouterChatExtractionService,
    categorize,
)
from app.services.push_messages import PushMessage, capture_ready
from app.services.staging import StagingService
from app.services.task_rules import (
    RecurrenceInput,
    normalize_task_description,
    normalize_task_fields,
)
from app.services.task_service import TaskService
from app.services.transcription import (
    ElevenLabsTranscriptionService,
    TranscriptionResult,
    TranscriptionServiceError,
)
from app.services.voice_settings import load_voice_settings_in_connection

logger = logging.getLogger("gust.api")

_T = TypeVar("_T")

# Extraction failures only an administrator can fix; never swallowed during auto-extraction.
_ADMIN_ACTION_EXTRACTION_ERRORS = (
    ExtractionProviderAccountError,
    ConfigurationError,
    InvalidConfigurationError,
)


# Recognizers that run on the user's own device. Gust receives their text, never the audio.
LocalSpeechEngine = Literal["apple_speech", "tinyasr"]


class ExtractionClient(Protocol):
    async def extract(
        self,
        *,
        request: ExtractionRequest,
    ) -> dict[str, object]: ...


@dataclass
class TranscriptionSource:
    """The engine that produced a voice transcript, for display."""

    provider: str
    model: str | None
    fallback_reason: str | None


def _transcription_source(capture: CaptureRecord) -> TranscriptionSource | None:
    if capture.transcription_provider is None:
        return None
    return TranscriptionSource(
        provider=capture.transcription_provider,
        model=capture.transcription_model,
        fallback_reason=capture.transcription_fallback_reason,
    )


@dataclass
class ReviewCaptureResult:
    capture_id: str
    status: str
    transcript_text: str
    extracted_tasks: list[ExtractedTaskRecord] = field(default_factory=list)
    # Wording for the alert the iPhone app shows when the capture finishes in the background.
    alert: PushMessage | None = None
    transcription: TranscriptionSource | None = None


@dataclass
class _ExtractionContext:
    timezone: str
    inbox_group: GroupRecord
    groups: list[GroupContextRecord]


@dataclass
class SkippedTaskItem:
    code: str
    message: str
    title: str | None


@dataclass
class SubmitCaptureResult:
    capture_id: str
    status: str
    tasks_created_count: int
    tasks_flagged_for_review_count: int
    tasks_skipped_count: int
    zero_actionable: bool
    skipped_items: list[SkippedTaskItem]


@dataclass
class PreparedTask:
    title: str
    description: str | None
    group_id: str
    needs_review: bool
    due_date: date | None
    reminder_at: datetime | None
    reminder_date: date | None
    reminder_offset_minutes: int | None
    series_id: str | None
    recurrence_frequency: str | None
    recurrence_interval: int | None
    recurrence_weekday: int | None
    recurrence_day_of_month: int | None
    recurrence_month: int | None
    subtasks: list[str]


class CandidateValidationError(Exception):
    def __init__(self, code: str, message: str, title: str | None) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.title = title


class CaptureService:
    def __init__(
        self,
        *,
        settings: Settings,
        transcription_service: TranscriptionClient,
        extraction_service: ExtractionClient,
        staging_service: StagingService,
        elevenlabs_service: TranscriptionClient | None = None,
    ) -> None:
        self.settings = settings
        self.transcription_service = transcription_service
        self.elevenlabs_service = elevenlabs_service or ElevenLabsTranscriptionService(settings)
        self.extraction_service = extraction_service
        self.staging_service = staging_service
        self.last_extraction_attempt_count = 0

    async def create_voice_capture(
        self,
        *,
        user_id: str,
        audio_bytes: bytes,
        filename: str,
        content_type: str,
        request_id: str | None = None,
    ) -> ReviewCaptureResult:
        try:
            validate_audio_size(audio_bytes, max_bytes=self.settings.max_audio_upload_bytes)
            validated_content_type = validate_audio_content_type(
                content_type,
                allowed_content_types=self.settings.allowed_audio_content_types,
            )
            validated_filename = validate_upload_filename(filename)
        except ValueError as exc:
            raise InvalidCaptureError(str(exc)) from exc

        try:
            async with self._capture_lock(user_id=user_id, action="capture_voice"):
                logger.info(
                    "voice_transcription_started",
                    extra={
                        "event": "voice_transcription_started",
                        "user_id": user_id,
                        "request_id": request_id,
                        "audio_filename_extension": self._filename_extension(validated_filename),
                        "content_type": sanitize_for_log(validated_content_type, max_length=80),
                        "audio_size_bytes": len(audio_bytes),
                    },
                )
                # Creating the capture row and loading groups/timezone don't depend on the
                # transcript, so both run while the provider transcribes.
                capture_create = asyncio.ensure_future(
                    asyncio.to_thread(
                        self._create_capture,
                        user_id=user_id,
                        input_type="voice",
                        status="pending_transcription",
                    )
                )
                context_load = asyncio.ensure_future(self._load_extraction_context_async(user_id))
                try:
                    voice_context = await self._load_cloud_voice_context(user_id)
                    transcription = await self._transcribe_audio(
                        context=voice_context,
                        audio_bytes=audio_bytes,
                        filename=validated_filename,
                        content_type=validated_content_type,
                    )
                except BaseException as exc:
                    capture_result, _ = await asyncio.gather(
                        capture_create, context_load, return_exceptions=True
                    )
                    if not isinstance(exc, Exception):
                        raise
                    if isinstance(capture_result, BaseException):
                        raise capture_result from exc
                    failure_reason, public_error = self._resolve_transcription_failure(exc)
                    self._log_voice_transcription_failure(
                        capture_id=capture_result.id,
                        user_id=user_id,
                        request_id=request_id,
                        filename=validated_filename,
                        content_type=validated_content_type,
                        audio_size_bytes=len(audio_bytes),
                        failure_reason=failure_reason,
                        error=exc,
                    )
                    await self._mark_capture_failure(
                        capture_id=capture_result.id,
                        user_id=user_id,
                        status="transcription_failed",
                        error_code=failure_reason,
                    )
                    raise public_error from exc

                try:
                    capture = await capture_create
                except BaseException:
                    await asyncio.gather(context_load, return_exceptions=True)
                    raise
                transcript_text = self._normalize_transcript_text(transcription.transcript_text)
                context = await self._settled_extraction_context(
                    context_load, user_id=user_id, capture_id=capture.id
                )

                # Persist the transcript while the model extracts; staging rows are written only
                # after both finish.
                saved, extracted = await asyncio.gather(
                    asyncio.to_thread(
                        self._save_transcript,
                        user_id=user_id,
                        capture_id=capture.id,
                        transcript_text=transcript_text,
                        transcription=transcription,
                    ),
                    self._extract_for_staging(
                        user_id=user_id,
                        capture_id=capture.id,
                        transcript_text=transcript_text,
                        context=context,
                    ),
                    return_exceptions=True,
                )
                _raise_if_base_exception(saved, extracted)
                if isinstance(saved, Exception):
                    raise saved
                updated = saved
                logger.info(
                    "capture_transcribed",
                    extra={
                        "event": "capture_transcribed",
                        "capture_id": updated.id,
                        "user_id": user_id,
                        "request_id": request_id,
                    },
                )
                extracted_tasks = await self._finish_auto_extraction(
                    user_id=user_id,
                    capture_id=updated.id,
                    extracted=extracted,
                    context=context,
                )
        except ActionLockBusyError as exc:
            raise RateLimitExceededError(
                message="Another capture is already processing. Please wait a moment and retry."
            ) from exc

        return ReviewCaptureResult(
            capture_id=updated.id,
            status=updated.status,
            transcript_text=updated.transcript_text or "",
            extracted_tasks=extracted_tasks,
            transcription=_transcription_source(updated),
        )

    @blocking
    def _load_cloud_voice_context(
        self, user_id: str, selection: ModelSelection | None = None
    ) -> CloudVoiceContext:
        with user_connection_scope(self.settings.database_url, user_id=user_id) as connection:
            voice, hints = load_voice_settings_in_connection(connection, user_id)
            chosen = selection or load_selection_in_connection(connection, self.settings, user_id)
        return CloudVoiceContext(selection=chosen, voice=voice, hints=hints)

    async def _transcribe_audio(
        self,
        *,
        context: CloudVoiceContext,
        audio_bytes: bytes,
        filename: str,
        content_type: str,
        capture_id: str | None = None,
    ) -> TranscriptionResult:
        with timed_stage("capture.transcription"):
            return await transcribe_in_cloud(
                settings=self.settings,
                openrouter=self.transcription_service,
                elevenlabs=self.elevenlabs_service,
                context=context,
                audio_bytes=audio_bytes,
                filename=filename,
                content_type=content_type,
                capture_id=capture_id,
            )

    def _prepare_ios_input(
        self,
        *,
        recorded_at: datetime,
        timezone: str,
        audio: bytes | None,
        text: str | None,
    ) -> tuple[date, str | None, str]:
        if (audio is None) == (text is None):
            raise InvalidCaptureError()
        normalized_text: str | None = None
        if text is not None:
            normalized_text = self._normalize_transcript_text(text)
            if not normalized_text:
                raise InvalidCaptureError("Text capture cannot be empty.")
        recorded_date = self._recording_date(recorded_at, timezone)
        if audio is not None:
            try:
                validate_audio_size(audio, max_bytes=self.settings.max_audio_upload_bytes)
                validate_audio_content_type(
                    "audio/mp4", allowed_content_types=self.settings.allowed_audio_content_types
                )
            except ValueError as exc:
                raise InvalidCaptureError(str(exc)) from exc
        fingerprint = hashlib.sha256(
            f"{recorded_at.isoformat()}|{timezone}|{'text' if audio is None else 'audio'}|".encode()
            + (audio if audio is not None else (normalized_text or "").encode())
        ).hexdigest()
        return recorded_date, normalized_text, fingerprint

    async def create_ios_capture(
        self,
        *,
        user_id: str,
        client_id: str,
        recorded_at: datetime,
        timezone: str,
        retry_failed: bool,
        audio: bytes | None = None,
        text: str | None = None,
        local_engine: LocalSpeechEngine | None = None,
    ) -> ReviewCaptureResult:
        """Reserve the owner's client ID before any paid work and recover by stage.

        `local_engine` marks text that a recognizer on the user's device heard, so the capture
        keeps its voice origin without counting as a cloud transcription.
        """
        recorded_date, text, fingerprint = self._prepare_ios_input(
            recorded_at=recorded_at, timezone=timezone, audio=audio, text=text
        )
        try:
            async with self._capture_lock(user_id=user_id, action="capture_ios"):
                capture, reserved = await self._reserve_ios_capture(
                    user_id=user_id,
                    client_id=client_id,
                    fingerprint=fingerprint,
                    text=text,
                    local_engine=local_engine,
                )
                source = _transcription_source(capture)
                proposals = await self.staging_service.list_extracted_tasks(
                    user_id=user_id, capture_id=capture.id, status="pending"
                )
                if (
                    capture.processing_finished
                    or proposals
                    or capture.status in {"completed", "submitted"}
                ):
                    alert = None
                    if capture.status == "ready_for_review":
                        alert = await self._capture_alert(user_id, proposals, timezone)
                    return ReviewCaptureResult(
                        capture.id,
                        capture.status,
                        capture.transcript_text or "",
                        proposals,
                        alert,
                        source,
                    )
                if not retry_failed and capture.status in {
                    "transcription_failed",
                    "extraction_failed",
                }:
                    return ReviewCaptureResult(
                        capture.id,
                        capture.status,
                        capture.transcript_text or "",
                        transcription=source,
                    )
                if not reserved and not retry_failed and capture.status == "pending_transcription":
                    return ReviewCaptureResult(capture.id, "transcription_failed", "", [])
                selection = parse_stored_selection(capture.ai_selection, self.settings)
                if retry_failed:
                    selection = await self._refresh_unavailable_selection(user_id, selection)
                return await self._process_ios_capture(
                    capture, selection, audio, text, recorded_date, timezone
                )
        except ActionLockBusyError as exc:
            raise RateLimitExceededError(
                message="Another recording is processing. Try again shortly."
            ) from exc

    @staticmethod
    def _recording_date(recorded_at: datetime, timezone: str) -> date:
        try:
            zone = ZoneInfo(timezone)
        except (ValueError, ZoneInfoNotFoundError) as exc:
            raise InvalidCaptureError("Invalid recording timezone.") from exc
        now = datetime.now(UTC)
        if recorded_at.tzinfo is None or not now - timedelta(
            days=30
        ) <= recorded_at <= now + timedelta(minutes=5):
            raise InvalidCaptureError("Recording date is outside the 30-day retry window.")
        return recorded_at.astimezone(zone).date()

    @blocking
    def _reserve_ios_capture(
        self,
        *,
        user_id: str,
        client_id: str,
        fingerprint: str,
        text: str | None,
        local_engine: LocalSpeechEngine | None,
    ) -> tuple[CaptureRecord, bool]:
        available = options(self.settings)
        with user_connection_scope(self.settings.database_url, user_id=user_id) as connection:
            existing = get_client_capture(connection, user_id=user_id, client_capture_id=client_id)
            if existing is not None:
                if existing.payload_fingerprint != fingerprint:
                    raise CaptureStateConflictError(
                        "The saved capture differs from the original upload."
                    )
                return existing, False
            selection = load_selection_in_connection(connection, self.settings, user_id)
            if text is None and selection.dictation not in available["dictation"]:
                raise InvalidConfigurationError("The selected dictation provider is unavailable.")
            if selection.extraction not in available["extraction"]:
                raise InvalidConfigurationError("The selected extraction model is unavailable.")
            capture = create_capture(
                connection,
                user_id=user_id,
                client_capture_id=client_id,
                payload_fingerprint=fingerprint,
                ai_selection=selection.model_dump(),
                input_type="voice" if text is None or local_engine is not None else "text",
                transcription_provider=local_engine,
                status="ready_for_review" if text is not None else "pending_transcription",
                transcript_text=text,
                expires_at=datetime.now(UTC) + timedelta(days=self.settings.capture_retention_days),
            )
            return capture, True

    @blocking
    def _refresh_unavailable_selection(
        self, user_id: str, stored: ModelSelection
    ) -> ModelSelection:
        available = options(self.settings)
        if (
            stored.dictation in available["dictation"]
            and stored.extraction in available["extraction"]
            and stored.categorization in available["categorization"]
        ):
            return stored
        current = load_selection(self.settings, user_id)
        defaults = default_selection(self.settings)

        def _pick(job: str, stored_val: str, current_val: str, default_val: str) -> str:
            if stored_val in available[job]:
                return stored_val
            if current_val in available[job]:
                return current_val
            return default_val

        return ModelSelection(
            dictation=_pick("dictation", stored.dictation, current.dictation, defaults.dictation),
            extraction=_pick(
                "extraction", stored.extraction, current.extraction, defaults.extraction
            ),
            categorization=_pick(
                "categorization",
                stored.categorization,
                current.categorization,
                defaults.categorization,
            ),
            email_summary=stored.email_summary,
        )

    async def _process_ios_capture(
        self,
        capture: CaptureRecord,
        selection: ModelSelection,
        audio: bytes | None,
        text: str | None,
        recorded_date: date,
        timezone: str,
    ) -> ReviewCaptureResult:
        user_id = capture.user_id
        transcript = capture.transcript_edited_text or capture.transcript_text or text
        available = options(self.settings)
        if transcript is None:
            if audio is None or selection.dictation not in available["dictation"]:
                raise InvalidConfigurationError("The selected dictation provider is unavailable.")
            try:
                result = await self._transcribe_audio(
                    context=await self._load_cloud_voice_context(user_id, selection),
                    audio_bytes=audio,
                    filename="capture.m4a",
                    content_type="audio/mp4",
                    capture_id=capture.id,
                )
                transcript = self._normalize_transcript_text(result.transcript_text)
                capture = await asyncio.to_thread(
                    self._save_transcript,
                    user_id=user_id,
                    capture_id=capture.id,
                    transcript_text=transcript,
                    transcription=result,
                )
            except Exception as exc:
                reason, public_error = self._resolve_transcription_failure(exc)
                await self._mark_capture_failure(
                    user_id=user_id,
                    capture_id=capture.id,
                    status="transcription_failed",
                    error_code=reason,
                )
                raise public_error from exc
        if selection.extraction not in available["extraction"]:
            raise InvalidConfigurationError("The selected extraction model is unavailable.")
        context = await self._load_extraction_context_async(user_id)
        extractor = self._extraction_capture_service(selection)
        extracted = await extractor._extract_for_staging_safely(
            user_id=user_id,
            capture_id=capture.id,
            transcript_text=transcript,
            context=context,
            recorded_date=recorded_date,
            recorded_timezone=timezone,
        )
        if extracted is None or isinstance(extracted, Exception):
            error_code = (
                getattr(extracted, "code", None)
                or getattr(extracted, "failure_reason", None)
                or "extraction_failed"
            )
            logger.warning(
                "ios_capture_extraction_failed",
                extra={
                    "event": "ios_capture_extraction_failed",
                    "capture_id": capture.id,
                    "error_code": str(error_code),
                    "error_type": type(extracted).__name__ if extracted is not None else "None",
                },
            )
            await self._mark_capture_failure(
                user_id=user_id,
                capture_id=capture.id,
                status="extraction_failed",
                error_code=str(error_code),
            )
            return ReviewCaptureResult(
                capture.id,
                "extraction_failed",
                transcript,
                transcription=_transcription_source(capture),
            )
        decision_model = DECISION_MODELS.get(selection.categorization)
        if decision_model is not None:
            await categorize(
                self.settings,
                extracted,
                [self._group_context_payload(group) for group in context.groups],
                context.inbox_group.id,
                model=decision_model,
            )
        staged = await self._store_staged_tasks(
            user_id=user_id,
            capture_id=capture.id,
            extractor_payload=extracted,
            ios_routing=True,
            context=context,
            user_timezone_override=timezone,
        )
        await self._finish_ios_capture(capture)
        alert = await self._capture_alert(user_id, staged, timezone)
        return ReviewCaptureResult(
            capture.id,
            "ready_for_review",
            transcript,
            staged,
            alert,
            _transcription_source(capture),
        )

    def _extraction_capture_service(self, selection: ModelSelection) -> CaptureService:
        if selection.extraction == "claude" or not isinstance(
            self.extraction_service, ClaudeExtractionService
        ):
            return self
        model = GPT_TERRA_MODEL if selection.extraction == "gpt_terra" else MUSE_MODEL
        return CaptureService(
            settings=self.settings,
            transcription_service=self.transcription_service,
            elevenlabs_service=self.elevenlabs_service,
            extraction_service=OpenRouterChatExtractionService(self.settings, model=model),
            staging_service=self.staging_service,
        )

    @blocking
    def _finish_ios_capture(self, capture: CaptureRecord) -> None:
        with user_connection_scope(
            self.settings.database_url, user_id=capture.user_id
        ) as connection:
            update_capture(
                connection,
                user_id=capture.user_id,
                capture_id=capture.id,
                status="ready_for_review",
                processing_finished=True,
            )

    @blocking
    def _capture_alert(
        self, user_id: str, proposals: list[ExtractedTaskRecord], timezone: str
    ) -> PushMessage:
        with user_connection_scope(self.settings.database_url, user_id=user_id) as connection:
            installation = get_installation(connection, user_id)
        return capture_ready(
            proposals,
            timezone=timezone,
            now=datetime.now(UTC),
            show_details=bool(installation and installation.show_task_title),
        )

    async def create_text_capture(self, *, user_id: str, text: str) -> ReviewCaptureResult:
        normalized = self._normalize_transcript_text(text)
        if not normalized:
            raise InvalidCaptureError("Text capture cannot be empty.")

        try:
            async with self._capture_lock(user_id=user_id, action="capture_text"):
                capture, context = await self._with_extraction_context(
                    asyncio.to_thread(
                        self._create_capture,
                        user_id=user_id,
                        input_type="text",
                        status="ready_for_review",
                        source_text=normalized,
                        transcript_text=normalized,
                    ),
                    user_id=user_id,
                )
                extracted_tasks = await self._finish_auto_extraction(
                    user_id=user_id,
                    capture_id=capture.id,
                    extracted=await self._extract_for_staging_safely(
                        user_id=user_id,
                        capture_id=capture.id,
                        transcript_text=normalized,
                        context=context,
                    ),
                    context=context,
                )
        except ActionLockBusyError as exc:
            raise RateLimitExceededError(
                message="Another capture is already processing. Please wait a moment and retry."
            ) from exc

        return ReviewCaptureResult(
            capture_id=capture.id,
            status=capture.status,
            transcript_text=capture.transcript_text or normalized,
            extracted_tasks=extracted_tasks,
        )

    async def submit_capture(
        self,
        *,
        user_id: str,
        capture_id: str,
        transcript_text: str,
    ) -> SubmitCaptureResult:
        normalized_transcript = self._normalize_transcript_text(transcript_text)
        if not normalized_transcript:
            raise InvalidCaptureError("Transcript cannot be empty.")

        user, inbox_group, groups = await self._load_submission_context(
            user_id=user_id, capture_id=capture_id
        )

        extraction_request = ExtractionRequest(
            transcript_text=normalized_transcript,
            user_timezone=user.timezone,
            current_local_date=datetime.now(ZoneInfo(user.timezone)).date(),
            groups=[self._group_context_payload(group) for group in groups],
        )

        extractor_payload, extraction_attempt_count = await self._extract_submission_payload(
            user_id=user_id,
            capture_id=capture_id,
            transcript=normalized_transcript,
            request=extraction_request,
            inbox_group=inbox_group,
        )
        prepared_tasks, skipped_items = self._prepare_candidates(
            candidates=extractor_payload.tasks,
            inbox_group=inbox_group,
            groups=groups,
            user_timezone=user.timezone,
        )
        final_capture, created_count, flagged_count = await self._store_submission(
            user_id=user_id,
            capture_id=capture_id,
            transcript=normalized_transcript,
            extraction_attempt_count=extraction_attempt_count,
            prepared_tasks=prepared_tasks,
            skipped_count=len(skipped_items),
            user_timezone=user.timezone,
        )

        assert final_capture is not None
        return SubmitCaptureResult(
            capture_id=capture_id,
            status=final_capture.status,
            tasks_created_count=created_count,
            tasks_flagged_for_review_count=flagged_count,
            tasks_skipped_count=len(skipped_items),
            zero_actionable=created_count == 0,
            skipped_items=skipped_items,
        )

    @blocking
    def _load_submission_context(self, *, user_id: str, capture_id: str):
        with user_connection_scope(self.settings.database_url, user_id=user_id) as connection:
            capture = get_capture(connection, user_id=user_id, capture_id=capture_id)
            if capture is None:
                raise CaptureNotFoundError()
            if capture.status not in {"ready_for_review", "extraction_failed"}:
                raise CaptureStateConflictError()
            user = get_user(connection, user_id)
            if user is None:
                raise CaptureNotFoundError("Authenticated user could not be resolved.")
            inbox_group = ensure_inbox_group(connection, user_id=user_id)
            groups = list_groups_with_recent_tasks(connection, user_id=user_id)
        return user, inbox_group, groups

    async def _extract_submission_payload(
        self,
        *,
        user_id: str,
        capture_id: str,
        transcript: str,
        request: ExtractionRequest,
        inbox_group: GroupRecord,
    ) -> tuple[ExtractorPayload, int]:
        try:
            async with self._capture_lock(user_id=user_id, action="capture_submit"):
                return await self._extract_submission_with_failure_mapping(
                    user_id=user_id,
                    capture_id=capture_id,
                    transcript=transcript,
                    request=request,
                    inbox_group=inbox_group,
                )
        except ActionLockBusyError as exc:
            raise RateLimitExceededError(
                message="Another capture is already processing. Please wait a moment and retry."
            ) from exc

    async def _extract_submission_with_failure_mapping(
        self,
        *,
        user_id: str,
        capture_id: str,
        transcript: str,
        request: ExtractionRequest,
        inbox_group: GroupRecord,
    ) -> tuple[ExtractorPayload, int]:
        try:
            with timed_stage("capture.extraction"):
                return await self._extract_payload_with_guardrails(
                    transcript_text=transcript,
                    extraction_request=request,
                    inbox_group=inbox_group,
                )
        except ExtractionProviderAccountError as exc:
            error_code, public_error = self._resolve_admin_action_extraction_failure(exc)
            await self._record_submission_failure(user_id, capture_id, transcript, error_code)
            raise public_error from exc
        except (ExtractorMalformedResponseError, ValidationError) as exc:
            await self._record_submission_failure(
                user_id, capture_id, transcript, "extractor_payload_invalid"
            )
            raise ExtractionFailedError() from exc
        except ExtractionServiceError as exc:
            await self._record_submission_failure(
                user_id, capture_id, transcript, "extraction_provider_error"
            )
            raise ExtractionFailedError() from exc
        except Exception as exc:
            await self._record_submission_failure(
                user_id, capture_id, transcript, self._error_code_for_exception(exc)
            )
            raise self._map_extraction_error(exc) from exc

    async def _record_submission_failure(
        self, user_id: str, capture_id: str, transcript: str, error_code: str
    ) -> None:
        await self._mark_capture_failure(
            capture_id=capture_id,
            user_id=user_id,
            status="extraction_failed",
            error_code=error_code,
            extraction_attempt_count=self._resolve_extraction_attempt_count(),
            transcript_edited_text=transcript,
        )

    def _prepare_candidates(
        self,
        *,
        candidates: list[ExtractedTaskCandidate],
        inbox_group: GroupRecord,
        groups: list[GroupContextRecord],
        user_timezone: str,
    ) -> tuple[list[PreparedTask], list[SkippedTaskItem]]:
        prepared_tasks: list[PreparedTask] = []
        skipped_items: list[SkippedTaskItem] = []
        groups_by_id = {group.id: group for group in groups}
        groups_by_name = {group.name.lower(): group for group in groups}
        for candidate in candidates:
            try:
                prepared_tasks.append(
                    self._prepare_task(
                        candidate=candidate,
                        inbox_group=inbox_group,
                        groups_by_id=groups_by_id,
                        groups_by_name=groups_by_name,
                        user_timezone=user_timezone,
                    )
                )
            except CandidateValidationError as exc:
                skipped_items.append(
                    SkippedTaskItem(code=exc.code, message=exc.message, title=exc.title)
                )
        return prepared_tasks, skipped_items

    @blocking
    def _store_submission(
        self,
        *,
        user_id: str,
        capture_id: str,
        transcript: str,
        extraction_attempt_count: int,
        prepared_tasks: list[PreparedTask],
        skipped_count: int,
        user_timezone: str,
    ):
        with (
            timed_stage("capture.db_write"),
            user_connection_scope(self.settings.database_url, user_id=user_id) as connection,
        ):
            current_capture = get_capture(connection, user_id=user_id, capture_id=capture_id)
            if current_capture is None:
                raise CaptureNotFoundError()
            if current_capture.status not in {"ready_for_review", "extraction_failed"}:
                raise CaptureStateConflictError()
            update_capture(
                connection,
                user_id=user_id,
                capture_id=capture_id,
                status="submitted",
                transcript_edited_text=transcript,
                error_code=None,
            )
            created_count, flagged_count = self._create_prepared_tasks(
                connection,
                user_id=user_id,
                capture_id=capture_id,
                prepared_tasks=prepared_tasks,
                user_timezone=user_timezone,
            )
            final_capture = update_capture(
                connection,
                user_id=user_id,
                capture_id=capture_id,
                status="completed",
                transcript_edited_text=transcript,
                extraction_attempt_count=extraction_attempt_count,
                tasks_created_count=created_count,
                tasks_skipped_count=skipped_count,
                error_code=None,
            )
        assert final_capture is not None
        return final_capture, created_count, flagged_count

    def _create_prepared_tasks(
        self,
        connection,
        *,
        user_id: str,
        capture_id: str,
        prepared_tasks: list[PreparedTask],
        user_timezone: str,
    ) -> tuple[int, int]:
        created_count = 0
        flagged_count = 0
        for prepared in prepared_tasks:
            task = create_task(
                connection,
                user_id=user_id,
                group_id=prepared.group_id,
                capture_id=capture_id,
                title=prepared.title,
                needs_review=prepared.needs_review,
                description=prepared.description,
                due_date=prepared.due_date,
                reminder_at=prepared.reminder_at,
                reminder_date=prepared.reminder_date,
                reminder_offset_minutes=prepared.reminder_offset_minutes,
                recurrence_frequency=prepared.recurrence_frequency,
                recurrence_interval=prepared.recurrence_interval,
                recurrence_weekday=prepared.recurrence_weekday,
                recurrence_day_of_month=prepared.recurrence_day_of_month,
                recurrence_month=prepared.recurrence_month,
                series_id=prepared.series_id,
            )
            if prepared.subtasks:
                create_subtasks(
                    connection, user_id=user_id, task_id=task.id, titles=prepared.subtasks
                )
            TaskService._sync_task_reminder(
                connection,
                settings=self.settings,
                user_id=user_id,
                task=task,
                user_timezone=user_timezone,
                now=datetime.now(UTC),
            )
            created_count += 1
            flagged_count += int(task.needs_review)
        return created_count, flagged_count

    def _create_capture(
        self,
        *,
        user_id: str,
        input_type: str,
        status: str,
        source_text: str | None = None,
        transcript_text: str | None = None,
    ) -> CaptureRecord:
        expires_at = datetime.now(UTC) + timedelta(days=self.settings.capture_retention_days)
        with user_connection_scope(self.settings.database_url, user_id=user_id) as connection:
            return create_capture(
                connection,
                user_id=user_id,
                input_type=input_type,
                status=status,
                source_text=source_text,
                transcript_text=transcript_text,
                expires_at=expires_at,
            )

    @blocking
    def _mark_capture_failure(
        self,
        *,
        capture_id: str,
        user_id: str,
        status: str,
        error_code: str,
        extraction_attempt_count: int | None = None,
        transcript_edited_text: str | None = None,
    ) -> None:
        with user_connection_scope(self.settings.database_url, user_id=user_id) as connection:
            update_capture(
                connection,
                user_id=user_id,
                capture_id=capture_id,
                status=status,
                error_code=error_code,
                extraction_attempt_count=extraction_attempt_count,
                transcript_edited_text=transcript_edited_text,
            )

    def _prepare_task(
        self,
        *,
        candidate: ExtractedTaskCandidate,
        inbox_group: GroupRecord,
        groups_by_id: dict[str, GroupContextRecord],
        groups_by_name: dict[str, GroupContextRecord],
        user_timezone: str,
    ) -> PreparedTask:
        self._validate_candidate_text(candidate)

        resolved_group = self._resolve_candidate_group(
            candidate=candidate,
            inbox_group=inbox_group,
            groups_by_id=groups_by_id,
            groups_by_name=groups_by_name,
        )
        group_id, needs_review = self._candidate_assignment(
            candidate=candidate, resolved_group=resolved_group, inbox_group=inbox_group
        )
        normalized = self._normalize_candidate(candidate, user_timezone=user_timezone)
        if self._has_past_reminder(normalized, user_timezone=user_timezone):
            needs_review = True
            normalized.reminder_at = None
            normalized.reminder_date = None
            normalized.reminder_offset_minutes = None

        subtasks = [subtask.title for subtask in candidate.subtasks]
        description = normalize_task_description(candidate.description, title=normalized.title)
        return PreparedTask(
            title=normalized.title,
            description=description,
            group_id=group_id,
            needs_review=needs_review,
            due_date=normalized.due_date,
            reminder_at=normalized.reminder_at,
            reminder_date=normalized.reminder_date,
            reminder_offset_minutes=normalized.reminder_offset_minutes,
            series_id=normalized.series_id,
            recurrence_frequency=normalized.recurrence_frequency,
            recurrence_interval=normalized.recurrence_interval,
            recurrence_weekday=normalized.recurrence_weekday,
            recurrence_day_of_month=normalized.recurrence_day_of_month,
            recurrence_month=normalized.recurrence_month,
            subtasks=[subtask.strip() for subtask in subtasks],
        )

    @staticmethod
    def _has_past_reminder(normalized, *, user_timezone: str) -> bool:
        now = datetime.now(UTC)
        if normalized.reminder_at is not None:
            return normalized.reminder_at <= now
        return (
            normalized.reminder_date is not None
            and normalized.reminder_date < now.astimezone(ZoneInfo(user_timezone)).date()
        )

    def _validate_candidate_text(self, candidate: ExtractedTaskCandidate) -> None:
        if not candidate.title.strip():
            raise CandidateValidationError(
                "invalid_title", "Task title cannot be blank.", candidate.title
            )
        if any(not subtask.title.strip() for subtask in candidate.subtasks):
            raise CandidateValidationError(
                "invalid_subtask", "Subtask title cannot be blank.", candidate.title
            )

    def _candidate_assignment(
        self,
        *,
        candidate: ExtractedTaskCandidate,
        resolved_group: GroupContextRecord | None,
        inbox_group: GroupRecord,
    ) -> tuple[str, bool]:
        if self._has_tie(candidate) or candidate.top_confidence < 0.5 or resolved_group is None:
            return inbox_group.id, True
        return resolved_group.id, candidate.top_confidence < 0.8

    def _candidate_recurrence(self, candidate: ExtractedTaskCandidate) -> RecurrenceInput | None:
        if candidate.recurrence is None:
            return None
        return RecurrenceInput(
            frequency=candidate.recurrence.frequency,
            weekday=candidate.recurrence.weekday,
            day_of_month=candidate.recurrence.day_of_month,
        )

    def _normalize_candidate(self, candidate: ExtractedTaskCandidate, *, user_timezone: str):
        try:
            return normalize_task_fields(
                title=candidate.title,
                due_date=candidate.due_date,
                reminder_at=candidate.reminder_at,
                reminder_date=candidate.reminder_date,
                recurrence=self._candidate_recurrence(candidate),
                user_timezone=user_timezone,
                assume_utc_for_naive=True,
                default_due_date_for_recurrence=True,
            )
        except ValueError as exc:
            self._raise_candidate_normalization_error(exc, candidate.title)
            raise

    def _raise_candidate_normalization_error(self, exc: ValueError, title: str) -> None:
        message = str(exc)
        error_codes = {
            "Task title cannot be blank.": "invalid_title",
            "Reminder timestamp must include a timezone.": "invalid_reminder",
            "Reminder requires a due date.": "reminder_requires_due_date",
            "Recurrence payload is invalid for v1.": "invalid_recurrence",
            "Recurrence requires a due date.": "invalid_recurrence",
        }
        code = error_codes.get(message)
        if code is not None:
            raise CandidateValidationError(code, message, title) from exc

    def _resolve_candidate_group(
        self,
        *,
        candidate: ExtractedTaskCandidate,
        inbox_group: GroupRecord,
        groups_by_id: dict[str, GroupContextRecord],
        groups_by_name: dict[str, GroupContextRecord],
    ) -> GroupContextRecord | None:
        if candidate.group_id:
            return groups_by_id.get(candidate.group_id)

        if candidate.group_name:
            return groups_by_name.get(candidate.group_name.strip().lower())

        if inbox_group.system_key == "inbox":
            return None

        return None

    def _has_tie(self, candidate: ExtractedTaskCandidate) -> bool:
        if candidate.top_confidence < 0.5:
            return False
        for alternative in candidate.alternative_groups:
            confidence_gap = abs(candidate.top_confidence - alternative.confidence)
            if alternative.confidence >= 0.5 and confidence_gap <= 0.1:
                return True
        return False

    def _group_context_payload(self, group: GroupContextRecord) -> dict[str, object]:
        return {
            "id": group.id,
            "name": group.name,
            "description": group.description,
            "recent_task_titles": group.recent_task_titles,
        }

    def _normalize_transcript_text(self, value: str) -> str:
        try:
            return validate_multiline_text(
                value,
                field_name="Transcript",
                max_length=self.settings.max_transcript_chars,
            )
        except ValueError as exc:
            raise InvalidCaptureError(str(exc)) from exc

    def _resolve_extraction_attempt_count(self) -> int:
        if self.last_extraction_attempt_count > 0:
            return self.last_extraction_attempt_count
        return self._resolve_service_attempt_count()

    def _resolve_service_attempt_count(self) -> int:
        attempts = getattr(self.extraction_service, "last_attempt_count", None)
        if isinstance(attempts, int) and attempts > 0:
            return attempts
        return 1

    def _reset_extraction_attempt_count(self) -> None:
        self.last_extraction_attempt_count = 0

    def _record_extraction_attempt_count(self, attempts: int) -> int:
        self.last_extraction_attempt_count = attempts
        return attempts

    def _resolve_transcription_failure(
        self,
        exc: Exception,
    ) -> tuple[str, Exception]:
        if isinstance(exc, InvalidConfigurationError):
            return "config_invalid", exc
        if isinstance(exc, ConfigurationError):
            return "config_missing", exc
        if isinstance(exc, TranscriptionServiceError):
            if exc.failure_reason == "no_speech":
                return "no_speech", TranscriptionNoSpeechError()
            if exc.failure_reason == "timeout":
                return "timeout", TranscriptionTimeoutError()
            if exc.failure_reason == "quota_exceeded":
                return "quota_exceeded", AIServiceQuotaExceededError()
            if exc.failure_reason == "provider_unavailable":
                return "provider_unavailable", TranscriptionProviderUnavailableError()
            if exc.failure_reason == "provider_rejected":
                return "provider_rejected", TranscriptionProviderRejectedError()
            if exc.failure_reason == "provider_invalid_response":
                return "provider_invalid_response", TranscriptionProviderInvalidResponseError()
            return "unknown", TranscriptionFailedError()
        return "unknown", TranscriptionFailedError()

    def _log_voice_transcription_failure(
        self,
        *,
        capture_id: str,
        user_id: str,
        request_id: str | None,
        filename: str,
        content_type: str,
        audio_size_bytes: int,
        failure_reason: str,
        error: Exception,
    ) -> None:
        provider_status_code = None
        provider_error_type = None
        provider_error_code = None
        if isinstance(error, TranscriptionServiceError):
            provider_status_code = error.provider_status_code
            provider_error_type = error.provider_error_type
            provider_error_code = error.provider_error_code

        logger.warning(
            "voice_transcription_failed",
            extra={
                "event": "voice_transcription_failed",
                "capture_id": capture_id,
                "user_id": user_id,
                "request_id": request_id,
                "transcription_failure_reason": failure_reason,
                "provider_status_code": provider_status_code,
                "provider_error_type": provider_error_type,
                "provider_error_code": provider_error_code,
                "audio_filename_extension": self._filename_extension(filename),
                "content_type": sanitize_for_log(content_type, max_length=80),
                "audio_size_bytes": audio_size_bytes,
            },
        )

    def _resolve_admin_action_extraction_failure(
        self,
        exc: Exception,
    ) -> tuple[str, Exception]:
        if isinstance(exc, ExtractionProviderAccountError):
            if exc.failure_reason == "quota_exceeded":
                return "extraction_quota_exceeded", AIServiceQuotaExceededError()
            return "config_invalid", InvalidConfigurationError(
                "Task extraction is not configured correctly. Please contact the administrator."
            )
        return self._error_code_for_exception(exc), exc

    async def _fail_auto_extraction(
        self,
        *,
        user_id: str,
        capture_id: str,
        error: Exception,
    ) -> Exception:
        error_code, public_error = self._resolve_admin_action_extraction_failure(error)
        logger.error(
            "auto_extraction_blocked",
            extra={
                "event": "auto_extraction_blocked",
                "capture_id": capture_id,
                "user_id": user_id,
                "error_code": error_code,
                "error_type": type(error).__name__,
            },
        )
        await self._mark_capture_failure(
            capture_id=capture_id,
            user_id=user_id,
            status="extraction_failed",
            error_code=error_code,
        )
        return public_error

    def _map_extraction_error(self, exc: Exception) -> Exception:
        if isinstance(exc, ExtractionServiceError):
            return ExtractionFailedError()
        return exc

    def _error_code_for_exception(self, exc: Exception) -> str:
        if isinstance(exc, ValidationError):
            return "payload_invalid"
        if isinstance(exc, InvalidConfigurationError):
            return "config_invalid"
        if isinstance(exc, ConfigurationError):
            return "config_missing"
        if isinstance(exc, TranscriptionServiceError):
            return exc.failure_reason
        if isinstance(exc, ExtractorMalformedResponseError):
            return "extractor_payload_invalid"
        if isinstance(exc, ExtractionServiceError):
            return "extraction_provider_error"
        return "unknown_error"

    async def _extract_payload_with_guardrails(
        self,
        *,
        transcript_text: str,
        extraction_request: ExtractionRequest,
        inbox_group: GroupRecord,
    ) -> tuple[ExtractorPayload, int]:
        self._reset_extraction_attempt_count()
        guarded_intents = detect_guarded_intents(transcript_text)
        total_attempt_count = 0

        payload, attempt_count = await self._extract_validated_payload(extraction_request)
        total_attempt_count += attempt_count

        missing_guarded_intents = find_missing_guarded_intents(
            guarded_intents=guarded_intents,
            extracted_tasks=payload.tasks,
        )
        if not missing_guarded_intents:
            return payload, self._record_extraction_attempt_count(total_attempt_count)

        repair_request = ExtractionRequest(
            transcript_text=extraction_request.transcript_text,
            user_timezone=extraction_request.user_timezone,
            current_local_date=extraction_request.current_local_date,
            groups=extraction_request.groups,
            missing_guarded_clauses=[intent.raw_text for intent in missing_guarded_intents],
        )
        repaired_payload, repair_attempt_count = await self._extract_validated_payload(
            repair_request
        )
        total_attempt_count += repair_attempt_count

        missing_after_repair = find_missing_guarded_intents(
            guarded_intents=guarded_intents,
            extracted_tasks=repaired_payload.tasks,
        )
        if not missing_after_repair:
            logger.info(
                "extraction_guardrail_repair_succeeded",
                extra={
                    "event": "extraction_guardrail_repair_succeeded",
                    "missing_count": len(missing_guarded_intents),
                },
            )
            return repaired_payload, self._record_extraction_attempt_count(total_attempt_count)

        fallback_payload = self._append_guarded_fallbacks(
            payload=repaired_payload,
            missing_guarded_intents=missing_after_repair,
            inbox_group=inbox_group,
        )
        logger.warning(
            "extraction_guardrail_fallback_created",
            extra={
                "event": "extraction_guardrail_fallback_created",
                "missing_count": len(missing_after_repair),
            },
        )
        return fallback_payload, self._record_extraction_attempt_count(total_attempt_count)

    async def _extract_validated_payload(
        self,
        request: ExtractionRequest,
    ) -> tuple[ExtractorPayload, int]:
        total_attempt_count = 0
        last_exception: Exception | None = None

        for outer_attempt in range(2):
            current_attempt_count = 0
            try:
                raw_payload = await self.extraction_service.extract(request=request)
                current_attempt_count = self._resolve_service_attempt_count()
                validated_payload = ExtractorPayload.model_validate(raw_payload)
                total_attempt_count += current_attempt_count
                return validated_payload, total_attempt_count
            except (ExtractorMalformedResponseError, ValidationError) as exc:
                total_attempt_count += (
                    current_attempt_count or self._resolve_service_attempt_count()
                )
                last_exception = exc
                self._record_extraction_attempt_count(total_attempt_count)
                if outer_attempt == 0:
                    continue
                raise
            except Exception:
                total_attempt_count += (
                    current_attempt_count or self._resolve_service_attempt_count()
                )
                self._record_extraction_attempt_count(total_attempt_count)
                raise

        assert last_exception is not None
        raise last_exception

    def _append_guarded_fallbacks(
        self,
        *,
        payload: ExtractorPayload,
        missing_guarded_intents: list[GuardedIntent],
        inbox_group: GroupRecord,
    ) -> ExtractorPayload:
        existing_titles = {task.title.strip().lower() for task in payload.tasks}
        fallback_tasks = list(payload.tasks)

        for intent in missing_guarded_intents:
            fallback_title = build_fallback_title(intent)
            if fallback_title.strip().lower() in existing_titles:
                continue
            fallback_tasks.append(
                ExtractedTaskCandidate(
                    title=fallback_title,
                    # Guarded-intent fallbacks only preserve the missing task itself.
                    # There is no reliable extra context to synthesize into description.
                    description=None,
                    group_id=inbox_group.id,
                    top_confidence=0.0,
                )
            )
            existing_titles.add(fallback_title.strip().lower())

        return ExtractorPayload(tasks=fallback_tasks)

    def _load_extraction_context(self, user_id: str) -> _ExtractionContext:
        with user_connection_scope(self.settings.database_url, user_id=user_id) as connection:
            user = get_user(connection, user_id)
            if user is None:
                raise CaptureNotFoundError("Authenticated user could not be resolved.")
            inbox_group = ensure_inbox_group(connection, user_id=user_id)
            groups = list_groups_with_recent_tasks(connection, user_id=user_id)
        return _ExtractionContext(timezone=user.timezone, inbox_group=inbox_group, groups=groups)

    async def _load_extraction_context_async(self, user_id: str) -> _ExtractionContext:
        with timed_stage("capture.context"):
            return await asyncio.to_thread(self._load_extraction_context, user_id)

    async def _with_extraction_context(
        self,
        primary: Awaitable[_T],
        *,
        user_id: str,
    ) -> tuple[_T, _ExtractionContext | None]:
        """Await a capture write and the extraction context load side by side."""
        primary_result, context_result = await asyncio.gather(
            primary,
            self._load_extraction_context_async(user_id),
            return_exceptions=True,
        )
        _raise_if_base_exception(primary_result, context_result)
        if isinstance(primary_result, Exception):
            raise primary_result
        if isinstance(context_result, Exception):
            logger.warning(
                "extraction_context_failed",
                extra={
                    "event": "extraction_context_failed",
                    "user_id": user_id,
                    "error_type": type(context_result).__name__,
                },
            )
            return primary_result, None
        return primary_result, context_result

    async def _settled_extraction_context(
        self,
        context_load: Awaitable[_ExtractionContext],
        *,
        user_id: str,
        capture_id: str,
    ) -> _ExtractionContext | None:
        try:
            return await context_load
        except Exception as exc:
            # Same contract as a failed auto-extraction: keep the transcript, stage nothing.
            logger.warning(
                "auto_extraction_failed",
                extra={
                    "event": "auto_extraction_failed",
                    "capture_id": capture_id,
                    "user_id": user_id,
                    "error_type": type(exc).__name__,
                },
            )
            return None

    def _save_transcript(
        self,
        *,
        user_id: str,
        capture_id: str,
        transcript_text: str,
        transcription: TranscriptionResult,
    ) -> CaptureRecord:
        with user_connection_scope(self.settings.database_url, user_id=user_id) as connection:
            updated = update_capture(
                connection,
                user_id=user_id,
                capture_id=capture_id,
                status="ready_for_review",
                transcript_text=transcript_text,
                transcription_provider=transcription.provider,
                transcription_latency_ms=transcription.latency_ms,
                transcription_model=transcription.model,
                transcription_fallback_reason=transcription.fallback_reason,
                transcription_request_count=transcription.request_count,
                transcription_cost_usd=transcription.estimated_cost_usd,
                audio_duration_ms=transcription.audio_duration_ms,
                error_code=None,
            )
        if updated is None:
            raise CaptureNotFoundError()
        return updated

    async def _extract_for_staging(
        self,
        *,
        user_id: str,
        capture_id: str,
        transcript_text: str,
        context: _ExtractionContext | None,
        recorded_date: date | None = None,
        recorded_timezone: str | None = None,
    ) -> ExtractorPayload | None:
        """Run guarded extraction; None means nothing to stage (failure already logged)."""
        if context is None or not transcript_text:
            return None
        extraction_request = ExtractionRequest(
            transcript_text=transcript_text,
            user_timezone=recorded_timezone or context.timezone,
            current_local_date=recorded_date or datetime.now(ZoneInfo(context.timezone)).date(),
            groups=[self._group_context_payload(group) for group in context.groups],
        )
        try:
            with timed_stage("capture.extraction"):
                extractor_payload, _attempt_count = await self._extract_payload_with_guardrails(
                    transcript_text=transcript_text,
                    extraction_request=extraction_request,
                    inbox_group=context.inbox_group,
                )
        except ExtractionProviderAccountError:
            raise
        except (ExtractorMalformedResponseError, ValidationError, ExtractionServiceError) as exc:
            logger.warning(
                "extraction_failed_for_staging",
                extra={
                    "event": "extraction_failed_for_staging",
                    "capture_id": capture_id,
                    "user_id": user_id,
                    "error_type": type(exc).__name__,
                },
            )
            return None
        return extractor_payload

    async def _extract_for_staging_safely(
        self,
        *,
        user_id: str,
        capture_id: str,
        transcript_text: str,
        context: _ExtractionContext | None,
        recorded_date: date | None = None,
        recorded_timezone: str | None = None,
    ) -> ExtractorPayload | Exception | None:
        """Like _extract_for_staging, but hands failures back for the caller to route."""
        try:
            return await self._extract_for_staging(
                user_id=user_id,
                capture_id=capture_id,
                transcript_text=transcript_text,
                context=context,
                recorded_date=recorded_date,
                recorded_timezone=recorded_timezone,
            )
        except Exception as exc:
            return exc

    async def _finish_auto_extraction(
        self,
        *,
        user_id: str,
        capture_id: str,
        extracted: ExtractorPayload | BaseException | None,
        context: _ExtractionContext | None,
    ) -> list[ExtractedTaskRecord]:
        """Stage extracted tasks, surfacing only administrator-actionable failures."""
        if isinstance(extracted, _ADMIN_ACTION_EXTRACTION_ERRORS):
            raise await self._fail_auto_extraction(
                user_id=user_id, capture_id=capture_id, error=extracted
            ) from extracted
        if isinstance(extracted, BaseException):
            logger.warning(
                "auto_extraction_failed",
                extra={
                    "event": "auto_extraction_failed",
                    "capture_id": capture_id,
                    "user_id": user_id,
                    "error_type": type(extracted).__name__,
                },
            )
            return []
        if extracted is None or context is None:
            return []
        try:
            return await self._store_staged_tasks(
                user_id=user_id,
                capture_id=capture_id,
                extractor_payload=extracted,
                context=context,
            )
        except Exception as exc:
            logger.warning(
                "auto_extraction_failed",
                extra={
                    "event": "auto_extraction_failed",
                    "capture_id": capture_id,
                    "user_id": user_id,
                    "error_type": type(exc).__name__,
                },
            )
            return []

    async def _store_staged_tasks(
        self,
        *,
        user_id: str,
        capture_id: str,
        extractor_payload: ExtractorPayload,
        context: _ExtractionContext,
        replace_pending: bool = False,
        ios_routing: bool = False,
        user_timezone_override: str | None = None,
    ) -> list[ExtractedTaskRecord]:
        with timed_stage("capture.staging"):
            result = await self.staging_service.store_extracted_tasks(
                user_id=user_id,
                capture_id=capture_id,
                extracted_payload=extractor_payload,
                groups=context.groups,
                inbox_group=context.inbox_group,
                user_timezone=user_timezone_override or context.timezone,
                replace_pending=replace_pending,
                ios_routing=ios_routing,
            )
        logger.info(
            "auto_extraction_completed",
            extra={
                "event": "auto_extraction_completed",
                "capture_id": capture_id,
                "user_id": user_id,
                "tasks_extracted": len(extractor_payload.tasks),
            },
        )
        return result.extracted_tasks

    async def re_extract_capture(
        self,
        *,
        user_id: str,
        capture_id: str,
        transcript_text: str,
    ) -> ReviewCaptureResult:
        """Re-extract tasks from an edited transcript.

        Args:
            user_id: User ID.
            capture_id: Capture ID.
            transcript_text: Edited transcript text.

        Returns:
            ReviewCaptureResult with updated capture.

        Raises:
            CaptureNotFoundError: If capture not found.
            CaptureStateConflictError: If capture is not in a valid state.
            InvalidCaptureError: If transcript is empty.
        """
        normalized_transcript = self._normalize_transcript_text(transcript_text)
        if not normalized_transcript:
            raise InvalidCaptureError("Transcript cannot be empty.")

        try:
            async with self._capture_lock(user_id=user_id, action="capture_reextract"):
                updated, context = await self._with_extraction_context(
                    asyncio.to_thread(
                        self._reset_capture_for_reextract,
                        user_id=user_id,
                        capture_id=capture_id,
                        transcript_text=normalized_transcript,
                    ),
                    user_id=user_id,
                )
                selection = (
                    await self._refresh_unavailable_selection(
                        user_id, parse_stored_selection(updated.ai_selection, self.settings)
                    )
                    if updated.ai_selection
                    else None
                )
                extractor = self
                if selection is not None:
                    if selection.extraction not in options(self.settings)["extraction"]:
                        raise InvalidConfigurationError(
                            "The selected extraction model is unavailable."
                        )
                    extractor = self._extraction_capture_service(selection)
                extracted = await extractor._extract_for_staging_safely(
                    user_id=user_id,
                    capture_id=capture_id,
                    transcript_text=normalized_transcript,
                    context=context,
                )
                if isinstance(extracted, _ADMIN_ACTION_EXTRACTION_ERRORS):
                    raise await self._fail_auto_extraction(
                        user_id=user_id, capture_id=capture_id, error=extracted
                    ) from extracted
                if isinstance(extracted, Exception):
                    raise extracted
                if extracted is None:
                    await self._mark_capture_failure(
                        user_id=user_id,
                        capture_id=capture_id,
                        status="extraction_failed",
                        error_code="extraction_failed",
                    )
                    raise ExtractionFailedError()
                decision_model = (
                    DECISION_MODELS.get(selection.categorization) if selection is not None else None
                )
                if decision_model is not None and context is not None:
                    await categorize(
                        self.settings,
                        extracted,
                        [self._group_context_payload(g) for g in context.groups],
                        context.inbox_group.id,
                        model=decision_model,
                    )
                extracted_tasks = await self._store_staged_tasks(
                    user_id=user_id,
                    capture_id=capture_id,
                    extractor_payload=extracted,
                    context=context,
                    replace_pending=True,
                    ios_routing=selection is not None,
                )
                if updated.client_capture_id is not None:
                    await self._finish_ios_capture(updated)
        except ActionLockBusyError as exc:
            raise RateLimitExceededError(
                message="Another capture is already processing. Please wait a moment and retry."
            ) from exc

        logger.info(
            "capture_re_extracted",
            extra={
                "event": "capture_re_extracted",
                "capture_id": capture_id,
                "user_id": user_id,
            },
        )

        return ReviewCaptureResult(
            capture_id=updated.id,
            status=updated.status,
            transcript_text=updated.transcript_text or "",
            extracted_tasks=extracted_tasks,
        )

    def _reset_capture_for_reextract(
        self,
        *,
        user_id: str,
        capture_id: str,
        transcript_text: str,
    ) -> CaptureRecord:
        with user_connection_scope(self.settings.database_url, user_id=user_id) as connection:
            capture = get_capture(connection, user_id=user_id, capture_id=capture_id)
            if capture is None:
                raise CaptureNotFoundError()
            if capture.status not in {"ready_for_review", "extraction_failed"}:
                raise CaptureStateConflictError()
            updated = update_capture(
                connection,
                user_id=user_id,
                capture_id=capture_id,
                transcript_text=transcript_text,
                transcript_edited_text=transcript_text,
                status="ready_for_review",
                error_code=None,
            )
        assert updated is not None
        return updated

    def _capture_lock(self, *, user_id: str, action: str):
        return user_action_lock(
            database_url=self.settings.database_url,
            user_id=user_id,
            action=action,
        )

    def _filename_extension(self, filename: str) -> str | None:
        lowered = filename.lower()
        if "." not in lowered:
            return None
        extension = lowered.rsplit(".", maxsplit=1)[-1]
        return extension[:16] if extension else None

    @blocking
    def complete_capture(
        self,
        *,
        user_id: str,
        capture_id: str,
    ) -> None:
        """Mark a capture as completed after staging tasks are resolved.

        Args:
            user_id: User ID.
            capture_id: Capture ID.

        Raises:
            CaptureNotFoundError: If capture not found.
            CaptureStateConflictError: If capture is not in a valid state for completion.
        """
        with user_connection_scope(self.settings.database_url, user_id=user_id) as connection:
            capture = get_capture(connection, user_id=user_id, capture_id=capture_id)
            if capture is None:
                raise CaptureNotFoundError()
            if capture.status not in {"ready_for_review", "extraction_failed"}:
                raise CaptureStateConflictError()
            pending_tasks = list_extracted_tasks(
                connection,
                user_id=user_id,
                capture_id=capture_id,
                status="pending",
            )
            if pending_tasks:
                raise CaptureStateConflictError(
                    "Capture still has pending extracted tasks to review."
                )

            # Transition capture to completed status
            update_capture(
                connection,
                user_id=user_id,
                capture_id=capture_id,
                status="completed",
            )

        logger.info(
            "capture_completed",
            extra={
                "event": "capture_completed",
                "capture_id": capture_id,
                "user_id": user_id,
            },
        )


def _raise_if_base_exception(*results: object) -> None:
    """Re-raise cancellation and other non-Exception failures collected by gather()."""
    for result in results:
        if isinstance(result, BaseException) and not isinstance(result, Exception):
            raise result
