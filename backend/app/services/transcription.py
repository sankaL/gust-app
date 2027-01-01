from __future__ import annotations

import logging
from collections.abc import Sequence
from dataclasses import dataclass
from math import isfinite
from time import perf_counter
from typing import Literal

import httpx

from app.core.errors import ConfigurationError, InvalidConfigurationError
from app.core.input_safety import sanitize_for_log
from app.core.settings import Settings

logger = logging.getLogger("gust.api")

TranscriptionFailureReason = Literal[
    "no_speech",
    "timeout",
    "quota_exceeded",
    "provider_unavailable",
    "provider_rejected",
    "provider_invalid_response",
    "unknown",
]

# OpenRouter uses 402 for exhausted credits; upstream providers may only say so in the message.
_QUOTA_ERROR_MARKERS = (
    "insufficient funds",
    "insufficient credit",
    "credit balance",
    "credit limit",
    "out of credits",
    "not enough credits",
    "remaining credits",
    "credits remaining",
    "billing",
    "payment required",
    "quota",
)
_QUOTA_ERROR_CODES = frozenset(
    {
        "quota_exceeded",
        "insufficient_credits",
        "payment_required",
        "character_limit_exceeded",
    }
)
# Providers infer the audio format from the upload's extension, so name each upload after the
# container it really is. Audio-only MP4 (iPhone, Safari) is the m4a container.
_UPLOAD_EXTENSIONS = {
    "audio/webm": "webm",
    "audio/mp4": "m4a",
    "audio/mpeg": "mp3",
    "audio/wav": "wav",
    "audio/x-wav": "wav",
    "audio/ogg": "ogg",
}

OPENROUTER_SCRIBE_MODEL = "elevenlabs/scribe-v2"
ELEVENLABS_SCRIBE_MODEL = "scribe_v3"
# ElevenLabs list price per hour of batch audio, read 2026-12-31. Used for estimates only.
_ELEVENLABS_USD_PER_HOUR = 0.20
_ELEVENLABS_KEYTERMS_USD_PER_HOUR = 0.05


@dataclass
class TranscriptionResult:
    transcript_text: str
    provider: str
    latency_ms: int
    model: str | None = None
    audio_duration_ms: int | None = None
    estimated_cost_usd: float | None = None
    # Paid provider requests behind this transcript, and why more than one was needed.
    request_count: int = 1
    fallback_reason: str | None = None


class TranscriptionServiceError(Exception):
    def __init__(
        self,
        message: str,
        *,
        failure_reason: TranscriptionFailureReason = "unknown",
        provider_status_code: int | None = None,
        provider_error_type: str | None = None,
        provider_error_code: str | None = None,
    ) -> None:
        super().__init__(message)
        self.failure_reason = failure_reason
        self.provider_status_code = provider_status_code
        self.provider_error_type = provider_error_type
        self.provider_error_code = provider_error_code


def build_transcription_http_client(settings: Settings) -> httpx.AsyncClient:
    """Long-lived client so each capture reuses an open TLS connection to OpenRouter."""
    return httpx.AsyncClient(
        timeout=httpx.Timeout(settings.transcription_timeout_seconds),
        limits=httpx.Limits(max_keepalive_connections=5, keepalive_expiry=300.0),
    )


class OpenRouterTranscriptionService:
    """Single-request transcription via OpenRouter (ElevenLabs Scribe v2)."""

    provider_name = "openrouter"

    def __init__(
        self,
        settings: Settings,
        *,
        client: httpx.AsyncClient | None = None,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self.settings = settings
        self._client = client
        self._transport = transport

    def ensure_configured(self, *, model: str | None = None) -> None:
        api_key = (self.settings.openrouter_api_key or "").strip()
        if not api_key or not self._model_name(model):
            raise ConfigurationError(
                "Voice transcription is not configured. Please contact the administrator."
            )

    async def transcribe(
        self,
        *,
        audio_bytes: bytes,
        filename: str,
        content_type: str,
        model: str | None = None,
        keyterms: Sequence[str] = (),
    ) -> TranscriptionResult:
        self.ensure_configured(model=model)
        started_at = perf_counter()

        try:
            if self._client is not None:
                response = await self._post(
                    self._client,
                    audio_bytes,
                    filename,
                    content_type,
                    model=model,
                    keyterms=keyterms,
                )
            else:
                async with httpx.AsyncClient(
                    timeout=httpx.Timeout(self.settings.transcription_timeout_seconds),
                    transport=self._transport,
                ) as client:
                    response = await self._post(
                        client,
                        audio_bytes,
                        filename,
                        content_type,
                        model=model,
                        keyterms=keyterms,
                    )
        except httpx.TimeoutException as exc:
            raise TranscriptionServiceError(
                "Transcription provider request timed out.",
                failure_reason="timeout",
            ) from exc
        except httpx.TransportError as exc:
            raise TranscriptionServiceError(
                "Transcription provider is unavailable.",
                failure_reason="provider_unavailable",
            ) from exc
        except httpx.HTTPError as exc:
            raise TranscriptionServiceError(
                "Transcription provider request failed.",
                failure_reason="unknown",
            ) from exc

        try:
            transcript_text, payload = self._transcript_payload(response)
        except TranscriptionServiceError as exc:
            self._log_provider_failure(
                exc, filename=filename, content_type=content_type, audio_size=len(audio_bytes)
            )
            raise

        duration_seconds, cost_usd = self._usage(payload, keyterms=keyterms)
        return TranscriptionResult(
            transcript_text=transcript_text,
            provider=self.provider_name,
            latency_ms=int((perf_counter() - started_at) * 1000),
            model=self._model_name(model),
            audio_duration_ms=(
                round(duration_seconds * 1000) if duration_seconds is not None else None
            ),
            estimated_cost_usd=cost_usd,
        )

    def _model_name(self, model: str | None) -> str:
        return (model if model is not None else self.settings.transcription_model).strip()

    def _usage(
        self, payload: dict[str, object], *, keyterms: Sequence[str]
    ) -> tuple[float | None, float | None]:
        """Billed audio seconds and USD cost, when the provider reports them."""
        del keyterms
        usage = payload.get("usage")
        if not isinstance(usage, dict):
            return None, None
        return _non_negative_number(usage.get("seconds")), _non_negative_number(usage.get("cost"))

    async def _post(
        self,
        client: httpx.AsyncClient,
        audio_bytes: bytes,
        filename: str,
        content_type: str,
        *,
        model: str | None = None,
        keyterms: Sequence[str] = (),
    ) -> httpx.Response:
        # OpenRouter's Scribe v2 endpoint does not accept keyterms, so hints are left out.
        del keyterms
        api_key = (self.settings.openrouter_api_key or "").strip()
        return await client.post(
            self.settings.openrouter_transcription_url,
            headers={"Authorization": f"Bearer {api_key}"},
            data={"model": self._model_name(model)},
            files={"file": (_upload_filename(filename, content_type), audio_bytes, content_type)},
            timeout=self.settings.transcription_timeout_seconds,
        )

    def _transcript_payload(self, response: httpx.Response) -> tuple[str, dict[str, object]]:
        if response.status_code >= 400:
            raise self._provider_error(response)
        try:
            payload = response.json()
        except ValueError as exc:
            raise TranscriptionServiceError(
                "Transcription provider returned invalid JSON.",
                failure_reason="provider_invalid_response",
            ) from exc
        if not isinstance(payload, dict):
            raise TranscriptionServiceError(
                "Transcription provider returned invalid JSON.",
                failure_reason="provider_invalid_response",
            )
        transcript_text = payload.get("text")
        if not isinstance(transcript_text, str) or not transcript_text.strip():
            raise TranscriptionServiceError(
                "Transcription provider returned an empty transcript.",
                failure_reason="no_speech",
            )
        return transcript_text.strip(), payload

    def _provider_error(self, response: httpx.Response) -> Exception:
        status_code = response.status_code
        message, error_type, error_code = _provider_error_details(response)
        lowered = message.lower()
        is_quota = (
            status_code == 402
            or (error_code or "").lower() in _QUOTA_ERROR_CODES
            or any(marker in lowered for marker in _QUOTA_ERROR_MARKERS)
        )

        if is_quota:
            failure_reason: TranscriptionFailureReason = "quota_exceeded"
        elif status_code in {401, 403, 404} or error_type == "invalid_model":
            logger.warning(
                "transcription_provider_auth_failed",
                extra={
                    "event": "transcription_provider_auth_failed",
                    "provider": self.provider_name,
                    "provider_status_code": status_code,
                    "provider_error_type": error_type,
                },
            )
            return InvalidConfigurationError(
                "Voice transcription is not configured correctly. Please contact the administrator."
            )
        elif status_code == 429 or status_code >= 500:
            failure_reason = "provider_unavailable"
        else:
            failure_reason = "provider_rejected"

        return TranscriptionServiceError(
            "Transcription provider request failed.",
            failure_reason=failure_reason,
            provider_status_code=status_code,
            provider_error_type=error_type,
            provider_error_code=error_code,
        )

    def _log_provider_failure(
        self,
        exc: TranscriptionServiceError,
        *,
        filename: str,
        content_type: str,
        audio_size: int,
    ) -> None:
        logger.warning(
            "transcription_provider_rejected",
            extra={
                "event": "transcription_provider_rejected",
                "provider": self.provider_name,
                "failure_reason": exc.failure_reason,
                "provider_status_code": exc.provider_status_code,
                "provider_error_type": exc.provider_error_type,
                "provider_error_code": exc.provider_error_code,
                "audio_filename_extension": _filename_extension(filename),
                "content_type": sanitize_for_log(content_type, max_length=80),
                "audio_size_bytes": audio_size,
            },
        )


def _provider_error_details(response: httpx.Response) -> tuple[str, str | None, str | None]:
    try:
        payload = response.json()
    except ValueError:
        return "", None, None
    if not isinstance(payload, dict):
        return "", None, None
    # OpenRouter nests errors under {"error": {...}}; ElevenLabs uses {"detail": {...} | "..."}.
    if isinstance(payload.get("error"), dict):
        payload = payload["error"]
    elif isinstance(payload.get("detail"), dict):
        payload = payload["detail"]
    elif isinstance(payload.get("detail"), str):
        return payload["detail"], None, None
    message = payload.get("message")
    error_type = payload.get("type")
    error_code = payload.get("code") or payload.get("status")
    return (
        message if isinstance(message, str) else "",
        error_type.strip() if isinstance(error_type, str) and error_type.strip() else None,
        str(error_code).strip() if isinstance(error_code, (str, int)) else None,
    )


def _non_negative_number(value: object) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return float(value) if isfinite(value) and value >= 0 else None


def _upload_filename(filename: str, content_type: str) -> str:
    extension = _UPLOAD_EXTENSIONS.get(content_type.split(";", maxsplit=1)[0].strip().lower())
    if extension is None or _filename_extension(filename) == extension:
        return filename
    return f"{filename.rsplit('.', maxsplit=1)[0]}.{extension}"


def _filename_extension(filename: str) -> str | None:
    lowered = filename.lower()
    if "." not in lowered:
        return None
    extension = lowered.rsplit(".", maxsplit=1)[-1]
    return extension[:16] if extension else None


class ElevenLabsTranscriptionService(OpenRouterTranscriptionService):
    """Batch transcription through ElevenLabs using a server-only key."""

    provider_name = "elevenlabs"

    def ensure_configured(self, *, model: str | None = None) -> None:
        del model
        if (
            not self.settings.elevenlabs_api_key
            or not self.settings.elevenlabs_api_key.get_secret_value().strip()
        ):
            raise InvalidConfigurationError("ElevenLabs transcription is unavailable.")

    def _model_name(self, model: str | None) -> str:
        del model
        return ELEVENLABS_SCRIBE_MODEL

    def _usage(
        self, payload: dict[str, object], *, keyterms: Sequence[str]
    ) -> tuple[float | None, float | None]:
        seconds = _non_negative_number(payload.get("audio_duration_secs"))
        if seconds is None:
            return None, None
        hourly = _ELEVENLABS_USD_PER_HOUR + (_ELEVENLABS_KEYTERMS_USD_PER_HOUR if keyterms else 0)
        return seconds, seconds / 3600 * hourly

    async def _post(
        self,
        client: httpx.AsyncClient,
        audio_bytes: bytes,
        filename: str,
        content_type: str,
        *,
        model: str | None = None,
        keyterms: Sequence[str] = (),
    ) -> httpx.Response:
        del model
        key = self.settings.elevenlabs_api_key
        raw = key.get_secret_value().strip() if key is not None else ""
        if not raw:
            raise InvalidConfigurationError("ElevenLabs transcription is unavailable.")
        fields: dict[str, str | list[str]] = {
            "model_id": ELEVENLABS_SCRIBE_MODEL,
            "timestamps_granularity": "none",
            # On by default, this writes background sounds such as "[music playing]" into the text.
            "tag_audio_events": "false",
        }
        if keyterms:
            fields["keyterms"] = list(keyterms)
        return await client.post(
            "https://api.elevenlabs.io/v1/speech-to-text",
            headers={"xi-api-key": raw},
            data=fields,
            files={"file": (_upload_filename(filename, content_type), audio_bytes, content_type)},
            timeout=self.settings.transcription_timeout_seconds,
        )
