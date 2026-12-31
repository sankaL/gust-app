"""Owner-scoped voice settings, and the small vocabulary that helps speech recognition."""

from __future__ import annotations

import re
from collections.abc import Iterable

import sqlalchemy as sa
from pydantic import BaseModel, ConfigDict, Field, field_validator
from sqlalchemy.dialects import postgresql, sqlite
from sqlalchemy.engine import Connection

from app.core.input_safety import validate_plain_text
from app.core.settings import Settings
from app.db.engine import user_connection_scope
from app.db.schema import ai_preferences, groups

MAX_SAVED_TERMS = 40
# Well under the 100 keyterms at which ElevenLabs starts charging a minimum length per request.
MAX_HINT_TERMS = 50
MAX_TERM_CHARS = 50
MAX_TERM_WORDS = 5
_UNSUPPORTED_CHARACTERS = re.compile(r"[<>{}\[\]\\]")


def normalize_term(value: str) -> str:
    """Return a provider-safe hint, or raise ValueError when the term cannot be used."""
    term = validate_plain_text(value, field_name="Word", max_length=MAX_TERM_CHARS)
    words = re.findall(r"\w+", term)
    if len(term) < 2 or not words:
        raise ValueError("Each word needs at least 2 characters.")
    if len(words) > MAX_TERM_WORDS:
        raise ValueError(f"Use at most {MAX_TERM_WORDS} words per entry.")
    if _UNSUPPORTED_CHARACTERS.search(term):
        raise ValueError("Words cannot contain brackets or backslashes.")
    return term


def _unique(terms: Iterable[str]) -> list[str]:
    seen: dict[str, str] = {}
    for term in terms:
        seen.setdefault(term.casefold(), term)
    return list(seen.values())


class VoiceSettings(BaseModel):
    model_config = ConfigDict(extra="forbid")

    cloud_fallback: bool = True
    personalized_vocabulary: bool = True
    saved_terms: list[str] = Field(default_factory=list, max_length=MAX_SAVED_TERMS)

    @field_validator("saved_terms")
    @classmethod
    def _validate_terms(cls, value: list[str]) -> list[str]:
        return _unique(normalize_term(term) for term in value)


def rank_hints(voice: VoiceSettings, group_names: Iterable[str]) -> list[str]:
    """Saved words first, then group names. Names a provider would refuse are left out."""
    if not voice.personalized_vocabulary:
        return []
    usable: list[str] = []
    for name in group_names:
        try:
            usable.append(normalize_term(name))
        except ValueError:
            continue
    return _unique([*voice.saved_terms, *usable])[:MAX_HINT_TERMS]


def parse_voice_settings(raw: object) -> VoiceSettings:
    if not isinstance(raw, dict):
        return VoiceSettings()
    known = {key: value for key, value in raw.items() if key in VoiceSettings.model_fields}
    return VoiceSettings.model_validate(known)


def load_voice_settings_in_connection(
    connection: Connection, user_id: str
) -> tuple[VoiceSettings, list[str]]:
    """The owner's voice settings and the ranked hints they allow."""
    voice = parse_voice_settings(
        connection.scalar(
            sa.select(ai_preferences.c.voice_settings).where(ai_preferences.c.user_id == user_id)
        )
    )
    if not voice.personalized_vocabulary:
        return voice, []
    names = connection.scalars(
        sa.select(groups.c.name)
        .where(groups.c.user_id == user_id, groups.c.is_system.is_(False))
        .order_by(sa.func.lower(groups.c.name))
    ).all()
    return voice, rank_hints(voice, names)


def load_voice_settings(settings: Settings, user_id: str) -> tuple[VoiceSettings, list[str]]:
    with user_connection_scope(settings.database_url, user_id=user_id) as connection:
        return load_voice_settings_in_connection(connection, user_id)


def save_voice_settings(
    settings: Settings, user_id: str, voice: VoiceSettings
) -> tuple[VoiceSettings, list[str]]:
    with user_connection_scope(settings.database_url, user_id=user_id) as connection:
        dialect = sqlite if connection.dialect.name == "sqlite" else postgresql
        # An empty selection keeps every model on its default for a user who never chose one.
        insert = dialect.insert(ai_preferences).values(
            user_id=user_id, selection={}, voice_settings=voice.model_dump()
        )
        connection.execute(
            insert.on_conflict_do_update(
                index_elements=[ai_preferences.c.user_id],
                set_={"voice_settings": insert.excluded.voice_settings},
            )
        )
        return load_voice_settings_in_connection(connection, user_id)
