from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException

from app.core.dependencies import SettingsDep, get_current_session_context, require_csrf
from app.db.repositories import SessionContext
from app.services.model_preferences import ModelSelection, load_selection, options, save_selection

router = APIRouter()


class ModelSettingsResponse(ModelSelection):
    options: dict[str, list[str]]


@router.get("", response_model=ModelSettingsResponse)
def read_model_settings(
    settings: SettingsDep,
    session: Annotated[SessionContext, Depends(get_current_session_context)],
) -> ModelSettingsResponse:
    return ModelSettingsResponse(
        **load_selection(settings, session.user.id).model_dump(), options=options(settings)
    )


@router.put("", response_model=ModelSettingsResponse)
def update_model_settings(
    payload: ModelSelection,
    settings: SettingsDep,
    session: Annotated[SessionContext, Depends(require_csrf)],
) -> ModelSettingsResponse:
    available = options(settings)
    if any(value not in available[job] for job, value in payload.model_dump().items()):
        raise HTTPException(status_code=422, detail="Selected provider is unavailable.")
    save_selection(settings, session.user.id, payload)
    return ModelSettingsResponse(**payload.model_dump(), options=available)
