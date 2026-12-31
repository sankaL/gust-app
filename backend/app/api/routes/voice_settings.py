from typing import Annotated

from fastapi import APIRouter, Depends

from app.core.dependencies import SettingsDep, get_current_session_context, require_csrf
from app.core.settings import Settings
from app.db.repositories import SessionContext
from app.services.model_preferences import options
from app.services.voice_settings import (
    VoiceSettings,
    load_voice_settings,
    save_voice_settings,
)

router = APIRouter()


class VoiceSettingsResponse(VoiceSettings):
    # True when both cloud providers are configured, so a fallback is possible at all.
    cloud_fallback_available: bool
    local_speech_enabled: bool
    # The ranked words sent as recognition hints; on-device engines use the same list.
    hints: list[str]


def _response(settings: Settings, voice: VoiceSettings, hints: list[str]) -> VoiceSettingsResponse:
    return VoiceSettingsResponse(
        **voice.model_dump(),
        cloud_fallback_available={"elevenlabs", "openrouter_scribe"}
        <= set(options(settings)["dictation"]),
        local_speech_enabled=settings.local_speech_enabled,
        hints=hints,
    )


@router.get("", response_model=VoiceSettingsResponse)
def read_voice_settings(
    settings: SettingsDep,
    session: Annotated[SessionContext, Depends(get_current_session_context)],
) -> VoiceSettingsResponse:
    return _response(settings, *load_voice_settings(settings, session.user.id))


@router.put("", response_model=VoiceSettingsResponse)
def update_voice_settings(
    payload: VoiceSettings,
    settings: SettingsDep,
    session: Annotated[SessionContext, Depends(require_csrf)],
) -> VoiceSettingsResponse:
    return _response(settings, *save_voice_settings(settings, session.user.id, payload))
