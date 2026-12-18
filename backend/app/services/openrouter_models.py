"""OpenRouter calls that use the Chat Completions and Decisions endpoints."""

from __future__ import annotations

import json
import logging
import math
import re

import httpx

from app.core.errors import ConfigurationError
from app.core.settings import Settings
from app.services.extraction import (
    ClaudeExtractionService,
    ExtractionProviderAccountError,
    ExtractionRequest,
    ExtractionServiceError,
    ExtractorMalformedResponseError,
    _to_extractor_payload,
    _WirePayload,
)
from app.services.extraction_models import ExtractionAlternativeGroup, ExtractorPayload

logger = logging.getLogger("gust.api")
MUSE_MODEL = "meta/muse-ember-1.1"
GPT_TERRA_MODEL = "~openai/gpt-terra-latest"
DECISION_MODELS: dict[str, str] = {
    "jev": "~typesafe/jev-latest",
    "openai_decision": "openai/gpt-6-luna-decisions",
    "gemini_decision": "~google/gemini-decision-latest",
}
_CODE_FENCE_RE = re.compile(r"^\s*```(?:json)?\s*\n?(.*?)\n?\s*```\s*$", re.DOTALL | re.IGNORECASE)


def _strip_json_fences(raw: str) -> str:
    stripped = raw.strip()
    match = _CODE_FENCE_RE.match(stripped)
    return match.group(1).strip() if match else stripped


_QUOTA_ERROR_MARKERS = (
    "insufficient funds",
    "insufficient credit",
    "credit balance",
    "billing",
    "payment required",
    "quota",
)


async def complete(
    settings: Settings, *, model: str, system: str, content: str, max_tokens: int, timeout: float
) -> str:
    api_key = settings.openrouter_api_key.strip() if settings.openrouter_api_key else ""
    if not api_key:
        raise ConfigurationError("OpenRouter is not configured.")
    async with httpx.AsyncClient(timeout=timeout) as client:
        response = await client.post(
            "https://openrouter.ai/api/v1/chat/completions",
            headers={"Authorization": f"Bearer {api_key}"},
            json={
                "model": model,
                "messages": [
                    {"role": "system", "content": system},
                    {"role": "user", "content": content},
                ],
                "max_tokens": max_tokens,
                "reasoning": {"effort": "minimal", "exclude": True},
                "response_format": {"type": "json_object"},
            },
        )
        response.raise_for_status()
        payload = response.json()
        choice = payload["choices"][0]
        if choice.get("finish_reason") == "length":
            raise ExtractorMalformedResponseError("Model output was truncated.")
        message = choice["message"]["content"]
        if not isinstance(message, str):
            raise ValueError("Missing completion text")
        return _strip_json_fences(message)


def _is_quota_http_error(response: httpx.Response) -> bool:
    if response.status_code == 402:
        return True
    if response.status_code != 400:
        return False
    try:
        payload = response.json()
    except ValueError:
        return False
    if isinstance(payload, dict) and isinstance(payload.get("error"), dict):
        message = payload["error"].get("message")
        if isinstance(message, str):
            lowered = message.lower()
            return any(marker in lowered for marker in _QUOTA_ERROR_MARKERS)
    return False


class OpenRouterChatExtractionService(ClaudeExtractionService):
    def __init__(self, settings: Settings, *, model: str = MUSE_MODEL) -> None:
        super().__init__(settings)
        self.model = model

    async def extract(self, *, request: ExtractionRequest) -> dict[str, object]:
        self.last_attempt_count = 1
        prompt = self.prompt_manager.get_user_prompt(
            user_timezone=request.user_timezone,
            current_local_date=request.current_local_date,
            groups=request.groups,
            transcript_text=request.transcript_text,
            missing_guarded_clauses=request.missing_guarded_clauses,
        )
        try:
            result = await complete(
                self.settings,
                model=self.model,
                system=self.prompt_manager.get_system_prompt()
                + "\nReturn JSON matching this schema:\n"
                + json.dumps(_WirePayload.model_json_schema()),
                content=prompt,
                max_tokens=self.settings.extraction_max_output_tokens,
                timeout=self.settings.extraction_timeout_seconds,
            )
            return _to_extractor_payload(
                _WirePayload.model_validate_json(result), request.groups
            ).model_dump()
        except (ConfigurationError, ExtractorMalformedResponseError):
            raise
        except httpx.HTTPStatusError as exc:
            status = exc.response.status_code
            logger.warning(
                "openrouter_extraction_http_error",
                extra={
                    "event": "openrouter_extraction_http_error",
                    "model": self.model,
                    "provider_status_code": status,
                },
            )
            if status == 401:
                raise ExtractionProviderAccountError(
                    "Extraction provider rejected the configured API key.",
                    failure_reason="credentials_invalid",
                    provider_status_code=status,
                ) from exc
            if _is_quota_http_error(exc.response):
                raise ExtractionProviderAccountError(
                    "Extraction provider quota exceeded.",
                    failure_reason="quota_exceeded",
                    provider_status_code=status,
                ) from exc
            raise ExtractionServiceError("Extraction provider is unavailable.") from exc
        except (ValueError, KeyError, TypeError, IndexError, AttributeError) as exc:
            logger.warning(
                "openrouter_extraction_malformed",
                extra={
                    "event": "openrouter_extraction_malformed",
                    "model": self.model,
                    "error_type": type(exc).__name__,
                },
            )
            raise ExtractorMalformedResponseError("Invalid model response.") from exc
        except httpx.HTTPError as exc:
            logger.warning(
                "openrouter_extraction_network_error",
                extra={
                    "event": "openrouter_extraction_network_error",
                    "model": self.model,
                    "error_type": type(exc).__name__,
                },
            )
            raise ExtractionServiceError("Extraction provider is unavailable.") from exc


class MuseExtractionService(OpenRouterChatExtractionService):
    def __init__(self, settings: Settings) -> None:
        super().__init__(settings, model=MUSE_MODEL)


async def categorize(
    settings: Settings,
    payload: ExtractorPayload,
    groups: list[dict[str, object]],
    inbox_id: str,
    *,
    model: str = DECISION_MODELS["jev"],
) -> None:
    api_key = settings.openrouter_api_key.strip() if settings.openrouter_api_key else ""
    non_inbox_groups = [group for group in groups if str(group["id"]) != inbox_id]
    criteria = {
        str(group["id"]): f"{group['name']} – {group.get('description') or ''}"[:400]
        for group in non_inbox_groups[:29]
    }
    criteria[inbox_id] = "Inbox. Use when no specific group matches."
    provider_unavailable = False
    async with httpx.AsyncClient(timeout=2.5) as client:
        for index, candidate in enumerate(payload.tasks):
            selected, confidence, alternatives = inbox_id, 0.0, []
            if not provider_unavailable and index < 6 and len(criteria) > 1 and api_key:
                try:
                    response = await client.post(
                        "https://openrouter.ai/api/v1/decisions",
                        headers={"Authorization": f"Bearer {api_key}"},
                        json={
                            "model": model,
                            "state": candidate.title[:200],
                            "questions": {
                                "group": {
                                    "type": "choice",
                                    "instructions": "Which group best fits this task?",
                                    "criteria": criteria,
                                }
                            },
                        },
                    )
                    response.raise_for_status()
                    body = response.json()
                    answers = body.get("answers") if isinstance(body, dict) else None
                    answer = answers.get("group") if isinstance(answers, dict) else None
                    if not isinstance(answer, dict):
                        raise ValueError("Invalid decision")
                    choice = answer.get("choice")
                    scores = answer.get("probabilities")
                    if (
                        not isinstance(choice, str)
                        or not isinstance(scores, dict)
                        or set(scores) != set(criteria)
                        or choice not in criteria
                        or any(
                            isinstance(score, bool)
                            or not isinstance(score, (float, int))
                            or not math.isfinite(score)
                            or not 0 <= score <= 1
                            for score in scores.values()
                        )
                    ):
                        raise ValueError("Invalid decision")
                    if scores[choice] < max(scores.values()):
                        raise ValueError("Invalid decision")
                    selected, confidence = choice, float(scores[choice])
                    alternatives = [
                        ExtractionAlternativeGroup(group_id=key, confidence=float(score))
                        for key, score in scores.items()
                        if key != selected
                    ]
                except httpx.HTTPStatusError as exc:
                    status = exc.response.status_code
                    if status in {401, 402, 403, 404, 429} or status >= 500:
                        provider_unavailable = True
                    logger.warning(
                        "capture_categorization_unavailable",
                        extra={
                            "event": "capture_categorization_unavailable",
                            "model": model,
                            "status_code": status,
                            "error_type": type(exc).__name__,
                        },
                    )
                except httpx.HTTPError as exc:
                    provider_unavailable = True
                    logger.warning(
                        "capture_categorization_unavailable",
                        extra={
                            "event": "capture_categorization_unavailable",
                            "model": model,
                            "error_type": type(exc).__name__,
                        },
                    )
                except (
                    ValueError,
                    KeyError,
                    IndexError,
                    TypeError,
                    AttributeError,
                ) as exc:
                    logger.warning(
                        "capture_categorization_unavailable",
                        extra={
                            "event": "capture_categorization_unavailable",
                            "model": model,
                            "error_type": type(exc).__name__,
                        },
                    )
            candidate.group_id = selected
            candidate.group_name = None
            candidate.top_confidence = confidence
            candidate.alternative_groups = alternatives
