"""Allowlisted provider choices per job, saved under the authenticated owner."""

from __future__ import annotations

from typing import Literal

import sqlalchemy as sa
from pydantic import BaseModel, ConfigDict
from sqlalchemy.dialects import postgresql, sqlite
from sqlalchemy.engine import Connection

from app.core.settings import Settings
from app.db.engine import user_connection_scope
from app.db.schema import ai_preferences


class ModelSelection(BaseModel):
    model_config = ConfigDict(extra="forbid")

    dictation: Literal["elevenlabs", "openrouter_scribe"] = "elevenlabs"
    extraction: Literal["muse", "claude", "gpt_terra"] = "muse"
    categorization: Literal["jev", "openai_decision", "gemini_decision", "extractor"] = "jev"
    email_summary: Literal["muse", "claude", "gpt_terra", "formatted"] = "muse"


def _has_openrouter(settings: Settings) -> bool:
    return bool(settings.openrouter_api_key and settings.openrouter_api_key.strip())


def _has_elevenlabs(settings: Settings) -> bool:
    return bool(
        settings.elevenlabs_api_key and settings.elevenlabs_api_key.get_secret_value().strip()
    )


def default_selection(settings: Settings) -> ModelSelection:
    has_openrouter = _has_openrouter(settings)
    has_elevenlabs = _has_elevenlabs(settings)
    return ModelSelection(
        dictation="elevenlabs" if has_elevenlabs else "openrouter_scribe",
        extraction="muse",
        categorization="jev" if has_openrouter else "extractor",
        email_summary="muse" if has_openrouter else "formatted",
    )


def parse_stored_selection(raw: object, settings: Settings) -> ModelSelection:
    defaults = default_selection(settings).model_dump()
    if not isinstance(raw, dict):
        return ModelSelection.model_validate(defaults)
    available = options(settings)
    normalized = dict(defaults)
    for job, default_val in defaults.items():
        if job not in raw:
            continue
        value = raw[job]
        if job == "dictation" and value == "voxtral":
            value = "openrouter_scribe"
        normalized[job] = value if value in available[job] else default_val
    return ModelSelection.model_validate(normalized)


def options(settings: Settings) -> dict[str, list[str]]:
    has_openrouter = _has_openrouter(settings)
    has_elevenlabs = _has_elevenlabs(settings)
    dictation_options = (["elevenlabs"] if has_elevenlabs else []) + (
        ["openrouter_scribe"] if has_openrouter or not has_elevenlabs else []
    )
    return {
        "dictation": dictation_options,
        "extraction": ["muse", "claude", "gpt_terra"],
        "categorization": (
            ["jev", "openai_decision", "gemini_decision"] if has_openrouter else []
        )
        + ["extractor"],
        "email_summary": (
            ["muse", "claude", "gpt_terra", "formatted"] if has_openrouter else ["formatted"]
        ),
    }


def load_selection_in_connection(
    connection: Connection, settings: Settings, user_id: str
) -> ModelSelection:
    selection = connection.scalar(
        sa.select(ai_preferences.c.selection).where(ai_preferences.c.user_id == user_id)
    )
    if selection is None:
        return default_selection(settings)
    return parse_stored_selection(selection, settings)


def load_selection(settings: Settings, user_id: str) -> ModelSelection:
    with user_connection_scope(settings.database_url, user_id=user_id) as connection:
        return load_selection_in_connection(connection, settings, user_id)


def save_selection(settings: Settings, user_id: str, selection: ModelSelection) -> None:
    with user_connection_scope(settings.database_url, user_id=user_id) as connection:
        dialect = sqlite if connection.dialect.name == "sqlite" else postgresql
        insert = dialect.insert(ai_preferences).values(
            user_id=user_id, selection=selection.model_dump()
        )
        connection.execute(
            insert.on_conflict_do_update(
                index_elements=[ai_preferences.c.user_id],
                set_={"selection": insert.excluded.selection},
            )
        )
