"""One cloud speech policy for every client: which provider runs, and when a second one may."""

from __future__ import annotations

import logging
from collections.abc import Sequence
from dataclasses import dataclass, field, replace
from typing import Protocol

from app.core.settings import Settings
from app.services.model_preferences import ModelSelection, options
from app.services.transcription import (
    OPENROUTER_SCRIBE_MODEL,
    TranscriptionResult,
    TranscriptionServiceError,
)
from app.services.voice_settings import VoiceSettings

logger = logging.getLogger("gust.api")


class TranscriptionClient(Protocol):
    async def transcribe(
        self,
        *,
        audio_bytes: bytes,
        filename: str,
        content_type: str,
        model: str | None = None,
        keyterms: Sequence[str] = (),
    ) -> TranscriptionResult: ...


@dataclass(frozen=True)
class CloudVoiceContext:
    """The owner's choices for one recording, read once before any paid request."""

    selection: ModelSelection
    voice: VoiceSettings = field(default_factory=VoiceSettings)
    hints: Sequence[str] = ()


async def transcribe_in_cloud(
    *,
    settings: Settings,
    openrouter: TranscriptionClient,
    elevenlabs: TranscriptionClient,
    context: CloudVoiceContext,
    audio_bytes: bytes,
    filename: str,
    content_type: str,
    capture_id: str | None = None,
) -> TranscriptionResult:
    """Transcribe with the chosen provider.

    A second paid provider runs only when ElevenLabs confirms its quota is used up. Timeouts,
    silence, rejected keys, and every other failure surface so the recording can be retried.
    """

    async def scribe_v2() -> TranscriptionResult:
        return await openrouter.transcribe(
            audio_bytes=audio_bytes,
            filename=filename,
            content_type=content_type,
            model=OPENROUTER_SCRIBE_MODEL,
        )

    if context.selection.dictation != "elevenlabs":
        result = await scribe_v2()
    else:
        try:
            result = await elevenlabs.transcribe(
                audio_bytes=audio_bytes,
                filename=filename,
                content_type=content_type,
                keyterms=context.hints,
            )
        except TranscriptionServiceError as exc:
            if (
                exc.failure_reason != "quota_exceeded"
                or not context.voice.cloud_fallback
                or "openrouter_scribe" not in options(settings)["dictation"]
            ):
                raise
            logger.warning(
                "elevenlabs_quota_fallback_to_openrouter",
                extra={
                    "event": "elevenlabs_quota_fallback_to_openrouter",
                    "capture_id": capture_id,
                },
            )
            result = replace(await scribe_v2(), request_count=2, fallback_reason="quota_exceeded")

    logger.info(
        "transcription_usage",
        extra={
            "event": "transcription_usage",
            "capture_id": capture_id,
            "provider": result.provider,
            "model": result.model,
            "fallback_reason": result.fallback_reason,
            "request_count": result.request_count,
            "audio_duration_ms": result.audio_duration_ms,
            "latency_ms": result.latency_ms,
            "estimated_cost_usd": result.estimated_cost_usd,
        },
    )
    return result
