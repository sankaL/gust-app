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

    dictation: Literal["voxtral", "elevenlabs"] = "voxtral"
    extraction: Literal["claude", "muse"] = "claude"
    categorization: Literal["extractor", "jev"] = "extractor"
    email_summary: Literal["muse", "claude", "formatted"] = "muse"


def _has_openrouter(settings: Settings) -> bool:
    return bool(settings.openrouter_api_key and settings.openrouter_api_key.strip())


def _has_elevenlabs(settings: Settings) -> bool:
    return bool(
        settings.elevenlabs_api_key and settings.elevenlabs_api_key.get_secret_value().strip()
    )


def options(settings: Settings) -> dict[str, list[str]]:
    has_openrouter = _has_openrouter(settings)
    return {
        "dictation": ["voxtral"] + (["elevenlabs"] if _has_elevenlabs(settings) else []),
        "extraction": ["claude"]
        + (["muse"] if settings.enable_muse_extraction and has_openrouter else []),
        "categorization": ["extractor"] + (["jev"] if has_openrouter else []),
        "email_summary": ["muse", "claude", "formatted"] if has_openrouter else ["formatted"],
    }


def load_selection_in_connection(
    connection: Connection, settings: Settings, user_id: str
) -> ModelSelection:
    selection = connection.scalar(
        sa.select(ai_preferences.c.selection).where(ai_preferences.c.user_id == user_id)
    )
    if selection is None:
        return ModelSelection(email_summary="muse" if _has_openrouter(settings) else "formatted")
    return ModelSelection.model_validate(selection)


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
