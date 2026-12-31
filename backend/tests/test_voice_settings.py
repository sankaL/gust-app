import pytest
import sqlalchemy as sa
from fastapi import FastAPI
from pydantic import ValidationError
from starlette.testclient import TestClient

from app.core.dependencies import get_auth_service
from app.core.security import ACCESS_TOKEN_COOKIE, CSRF_COOKIE
from app.db.engine import connection_scope
from app.db.repositories import ensure_inbox_group, upsert_user
from app.db.schema import ai_preferences, groups
from app.services.auth import AuthenticatedIdentity
from app.services.voice_settings import (
    MAX_HINT_TERMS,
    VoiceSettings,
    normalize_term,
    rank_hints,
)

OWNER = "11111111-1111-1111-1111-111111111111"
OTHER = "22222222-2222-2222-2222-222222222222"
HEADERS = {"X-CSRF-Token": "csrf", "Origin": "http://frontend.test"}


def test_hints_rank_saved_words_first_and_drop_unusable_names() -> None:
    voice = VoiceSettings(saved_terms=["Kalo", " Parley  notes ", "kalo"])

    assert voice.saved_terms == ["Kalo", "Parley notes"]
    assert rank_hints(
        voice,
        ["KALO", "Gust", "x", "one two three four five six", "a" * 51, "Home [old]", "Café"],
    ) == ["Kalo", "Parley notes", "Gust", "Café"]
    assert len(rank_hints(voice, [f"Project {n}" for n in range(200)])) == MAX_HINT_TERMS
    assert rank_hints(voice.model_copy(update={"personalized_vocabulary": False}), ["Gust"]) == []


@pytest.mark.parametrize("term", ["", "a", "!!", "<b>", "a\\b", "one-two-three-four-five-six"])
def test_unusable_saved_words_are_rejected(term: str) -> None:
    with pytest.raises(ValueError):
        normalize_term(term)
    with pytest.raises(ValidationError):
        VoiceSettings(saved_terms=[term])


@pytest.fixture()
def signed_in(app: FastAPI, client: TestClient) -> TestClient:
    class _Auth:
        def ensure_configured(self) -> None:
            return None

        def validate_access_token(self, access_token: str, *, allow_expired: bool = False):
            del access_token, allow_expired
            return AuthenticatedIdentity(
                user_id=OWNER, email="user@example.com", display_name="Gust User"
            )

    app.dependency_overrides[get_auth_service] = lambda: _Auth()
    with connection_scope(app.state.settings.database_url) as connection:
        for user_id, email, group in (
            (OWNER, "user@example.com", "Gust"),
            (OTHER, "other@example.com", "Someone else's project"),
        ):
            upsert_user(connection, user_id=user_id, email=email, display_name=None, timezone="UTC")
            ensure_inbox_group(connection, user_id=user_id)
            connection.execute(
                groups.insert().values(
                    id=user_id, user_id=user_id, name=group, is_system=False, system_key=None
                )
            )
    client.cookies.set(ACCESS_TOKEN_COOKIE, "access")
    client.cookies.set(CSRF_COOKIE, "csrf")
    return client


def test_voice_settings_are_owner_scoped_and_leave_model_choices_alone(
    app: FastAPI, signed_in: TestClient
) -> None:
    initial = signed_in.get("/settings/voice").json()
    assert initial["cloud_fallback"] is True
    assert initial["personalized_vocabulary"] is True
    assert initial["local_speech_enabled"] is False
    # Only this owner's groups, and never the built-in Inbox.
    assert initial["hints"] == ["Gust"]
    models_before = signed_in.get("/settings/ai").json()

    saved = signed_in.put(
        "/settings/voice",
        json={"cloud_fallback": False, "personalized_vocabulary": True, "saved_terms": ["Kalo"]},
        headers=HEADERS,
    )

    assert saved.status_code == 200
    assert saved.json()["hints"] == ["Kalo", "Gust"]
    assert signed_in.get("/settings/voice").json() == saved.json()
    assert signed_in.get("/settings/ai").json() == models_before

    # Saving models keeps the voice settings, and the reverse.
    selection = {key: value for key, value in models_before.items() if key != "options"}
    assert signed_in.put("/settings/ai", json=selection, headers=HEADERS).is_success
    assert signed_in.get("/settings/voice").json() == saved.json()
    with connection_scope(app.state.settings.database_url) as connection:
        owners = connection.scalars(sa.select(ai_preferences.c.user_id)).all()
    assert owners == [OWNER]


def test_voice_settings_reject_missing_csrf_and_bad_words(signed_in: TestClient) -> None:
    body = {"saved_terms": ["Kalo"]}
    assert signed_in.put("/settings/voice", json=body).status_code == 403
    for bad in ({"saved_terms": ["<script>"]}, {"saved_terms": ["ok"] * 41}, {"engine": "x"}):
        assert signed_in.put("/settings/voice", json=bad, headers=HEADERS).status_code == 422
    assert signed_in.get("/settings/voice").json()["saved_terms"] == []
