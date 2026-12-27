from datetime import UTC, date, datetime, timedelta
from types import SimpleNamespace

import httpx
import pytest
import sqlalchemy as sa
from cryptography.fernet import Fernet
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ec
from fastapi import FastAPI
from fastapi.testclient import TestClient
from pydantic import SecretStr

from app.core.dependencies import get_auth_service
from app.core.security import ACCESS_TOKEN_COOKIE, CSRF_COOKIE
from app.core.settings import Settings
from app.db.engine import connection_scope
from app.db.repositories import DigestTaskRecord, ensure_inbox_group, upsert_user
from app.db.schema import reminders
from app.services.apple_push import ApplePush, ApplePushError
from app.services.auth import AuthenticatedIdentity
from app.services.digest_email import Section, render, summarize
from app.services.extraction_models import ExtractedTaskCandidate, ExtractorPayload
from app.services.openrouter_models import categorize
from app.services.push_messages import PushMessage
from app.services.reminders import eligible_digests


def test_digest_windows_follow_eastern_time_and_skip_early_jobs():
    assert eligible_digests(datetime(2026, 12, 13, 13, 29, tzinfo=UTC)) == []
    assert eligible_digests(datetime(2026, 12, 13, 13, 35, tzinfo=UTC)) == ["daily"]
    assert eligible_digests(datetime(2026, 12, 13, 14, tzinfo=UTC)) == ["daily", "weekly"]
    assert eligible_digests(datetime(2026, 7, 12, 13, tzinfo=UTC)) == ["daily", "weekly"]


def test_digest_layout_escapes_summary_and_has_no_web_dependencies():
    record = DigestTaskRecord(
        "1", "<send estimate>", date(2026, 12, 17), None, "Work", None, None, None
    )
    other = DigestTaskRecord("2", "Call Sam", date(2026, 12, 17), None, "<Work>", None, None, None)
    today = date(2026, 12, 17)
    _, text, markup = render(
        mode="daily",
        start=today,
        end=today,
        today=today,
        sections=[Section("Due today", [record, other]), Section("Overdue", [])],
        highlights=[record],
    )
    assert text.count("<send estimate>") == 2
    # The hidden inbox preview, the highlight and the task row all carry the title.
    assert markup.count("&lt;send estimate&gt;") == 3 and "&lt;Work&gt;" in markup
    assert "<send estimate>" not in markup and "<Work>" not in markup
    assert "Overdue" not in markup and "https://" not in markup


@pytest.mark.asyncio
async def test_apple_push_uses_sandbox_and_bounded_expiration():
    key = ec.generate_private_key(ec.SECP256R1()).private_bytes(
        serialization.Encoding.PEM,
        serialization.PrivateFormat.PKCS8,
        serialization.NoEncryption(),
    )
    settings = Settings(_env_file=None, APP_ENV="test", DATABASE_URL="sqlite://")
    settings.gust_dev_mode = False
    settings.apns_private_key = SecretStr(key.decode())
    settings.apns_token_encryption_key = SecretStr(Fernet.generate_key().decode())
    settings.apns_team_id, settings.apns_key_id = "TESTTEAMID", "TESTKEY_ID"

    def transport(request: httpx.Request) -> httpx.Response:
        assert request.url.host == "api.sandbox.push.apple.com"
        assert request.headers["apns-topic"] == "ca.gustapp.ios"
        assert request.headers["apns-collapse-id"] == "reminder-id"
        assert request.headers["authorization"].startswith("bearer ")
        assert b"opaque-task" in request.content
        assert "sample-token" not in request.content.decode()
        return httpx.Response(410, json={"reason": "Unregistered"})

    push = ApplePush(settings, transport=httpx.MockTransport(transport))
    installation = SimpleNamespace(
        environment="development", token=push.encrypt_token("sample-token")
    )
    with pytest.raises(ApplePushError) as result:
        await push.send(
            installation=installation,
            message=PushMessage("Task reminder", "Due today"),
            collapse_id="reminder-id",
            expires_at=datetime.now(UTC) + timedelta(minutes=2),
            task_id="opaque-task",
        )
    assert result.value.invalid_token and not result.value.retryable


@pytest.mark.asyncio
async def test_jev_categorize_assigns_valid_choice_and_falls_back_to_inbox_on_invalid(
    monkeypatch: pytest.MonkeyPatch,
):
    settings = Settings(_env_file=None, APP_ENV="test", DATABASE_URL="sqlite://")
    settings.openrouter_api_key = "test-openrouter-key"
    req = httpx.Request("POST", "https://openrouter.ai/api/v1/decisions")
    responses = [
        httpx.Response(
            200,
            request=req,
            json={
                "answers": {
                    "group": {
                        "choice": "grp-work",
                        "probabilities": {"grp-work": 0.91, "grp-inbox": 0.09},
                    }
                }
            },
        ),
        httpx.Response(
            200,
            request=req,
            json={
                "answers": {
                    "group": {
                        "choice": "grp-invented",
                        "probabilities": {"grp-work": 0.4, "grp-inbox": 0.6},
                    }
                }
            },
        ),
    ]

    seen_models: list[str] = []

    async def fake_post(self, url, **kwargs):
        assert url == "https://openrouter.ai/api/v1/decisions"
        seen_models.append(kwargs["json"]["model"])
        return responses.pop(0)

    monkeypatch.setattr(httpx.AsyncClient, "post", fake_post)
    payload = ExtractorPayload(
        tasks=[
            ExtractedTaskCandidate(title="Send quarterly report", top_confidence=0.9),
            ExtractedTaskCandidate(title="Mystery note", top_confidence=0.9),
        ]
    )
    groups = [
        {"id": "grp-inbox", "name": "Inbox", "description": None},
        {"id": "grp-work", "name": "Work", "description": "Client projects"},
    ]
    await categorize(settings, payload, groups, "grp-inbox", model="openai/gpt-6-luna-decisions")
    assert seen_models == ["openai/gpt-6-luna-decisions", "openai/gpt-6-luna-decisions"]
    assert payload.tasks[0].group_id == "grp-work"
    assert payload.tasks[0].top_confidence == pytest.approx(0.91)
    assert payload.tasks[1].group_id == "grp-inbox"
    assert payload.tasks[1].top_confidence == 0.0


@pytest.mark.asyncio
async def test_digest_summarize_validates_indices_and_falls_back_to_empty(
    monkeypatch: pytest.MonkeyPatch,
):
    settings = Settings(_env_file=None, APP_ENV="test", DATABASE_URL="sqlite://")
    settings.openrouter_api_key = "test-openrouter-key"
    record = DigestTaskRecord(
        "1", "Send estimate", date(2026, 12, 17), None, "Work", None, None, None
    )
    sections = [Section("Due today", [record])]

    seen_summary_models: list[str] = []

    async def ok_complete(*args, **kwargs):
        seen_summary_models.append(kwargs["model"])
        return '{"items": [0]}'

    monkeypatch.setattr("app.services.digest_email.complete", ok_complete)
    assert await summarize(settings, "muse", sections) == [record]
    assert await summarize(settings, "gpt_terra", sections) == [record]
    assert seen_summary_models == ["meta/muse-ember-1.1", "~openai/gpt-terra-latest"]

    async def bad_complete(*args, **kwargs):
        return '{"items": [99]}'

    monkeypatch.setattr("app.services.digest_email.complete", bad_complete)
    assert await summarize(settings, "muse", sections) == []
    assert await summarize(settings, "formatted", sections) == []


def test_ai_settings_and_notification_updates_preserve_apple_reminders(
    app: FastAPI, client: TestClient
):
    key = ec.generate_private_key(ec.SECP256R1()).private_bytes(
        serialization.Encoding.PEM,
        serialization.PrivateFormat.PKCS8,
        serialization.NoEncryption(),
    )
    user_id = "22222222-2222-2222-2222-222222222222"

    class _FakeAuth:
        def ensure_configured(self) -> None:
            return None

        def validate_access_token(self, access_token: str, *, allow_expired: bool = False):
            del allow_expired
            assert access_token == "ios-access-token"
            return AuthenticatedIdentity(
                user_id=user_id, email="user@example.com", display_name="Gust User"
            )

        async def logout(self, refresh_token: str | None) -> None:
            del refresh_token

    app.dependency_overrides[get_auth_service] = lambda: _FakeAuth()
    settings: Settings = app.state.settings
    settings.openrouter_api_key = "test-openrouter-key"
    settings.elevenlabs_api_key = None
    settings.gust_dev_mode = False
    settings.apns_private_key = SecretStr(key.decode())
    settings.apns_token_encryption_key = SecretStr(Fernet.generate_key().decode())
    settings.apns_team_id, settings.apns_key_id = "TESTTEAMID", "TESTKEY_ID"

    with connection_scope(settings.database_url) as connection:
        upsert_user(
            connection,
            user_id=user_id,
            email="user@example.com",
            display_name="Gust User",
            timezone="America/Toronto",
        )
        inbox = ensure_inbox_group(connection, user_id=user_id)

    client.cookies.set(ACCESS_TOKEN_COOKIE, "ios-access-token")
    client.cookies.set(CSRF_COOKIE, "ios-csrf-token")
    headers = {"X-CSRF-Token": "ios-csrf-token", "Origin": "capacitor://localhost"}

    initial = client.get("/settings/ai")
    assert initial.status_code == 200
    initial_body = initial.json()
    assert initial_body["dictation"] == "openrouter_scribe"
    assert initial_body["extraction"] == "muse"
    assert initial_body["categorization"] == "jev"
    assert initial_body["email_summary"] == "muse"
    assert initial_body["options"]["extraction"] == ["muse", "claude", "gpt_terra"]
    assert initial_body["options"]["categorization"] == [
        "jev",
        "openai_decision",
        "gemini_decision",
        "extractor",
    ]
    assert initial_body["options"]["email_summary"] == ["muse", "claude", "gpt_terra", "formatted"]

    saved = client.put(
        "/settings/ai",
        json={
            "dictation": "openrouter_scribe",
            "extraction": "gpt_terra",
            "categorization": "gemini_decision",
            "email_summary": "gpt_terra",
        },
        headers=headers,
    )
    assert saved.status_code == 200
    assert saved.json()["extraction"] == "gpt_terra"
    assert saved.json()["categorization"] == "gemini_decision"
    assert saved.json()["email_summary"] == "gpt_terra"

    rejected = client.put(
        "/settings/ai",
        json={
            "dictation": "elevenlabs",
            "extraction": "muse",
            "categorization": "jev",
            "email_summary": "muse",
        },
        headers=headers,
    )
    assert rejected.status_code == 422

    reg = client.put(
        "/settings/apple-push",
        json={"token": "a" * 64, "environment": "development", "task_alerts": True},
        headers=headers,
    )
    assert reg.status_code == 200
    assert reg.json()["connected"] is True
    assert reg.json()["task_alerts"] is True

    future = (datetime.now(UTC) + timedelta(hours=3)).isoformat()
    task = client.post(
        "/tasks",
        json={"title": "Apple alert task", "group_id": inbox.id, "reminder_at": future},
        headers=headers,
    )
    assert task.status_code == 201

    with connection_scope(settings.database_url) as connection:
        pending_before = connection.scalar(
            sa.select(sa.func.count()).select_from(reminders).where(reminders.c.status == "pending")
        )
        assert pending_before == 1

    updated = client.patch(
        "/settings/notifications",
        json={"email_daily_enabled": False},
        headers=headers,
    )
    assert updated.status_code == 200

    with connection_scope(settings.database_url) as connection:
        pending_after = connection.scalar(
            sa.select(sa.func.count()).select_from(reminders).where(reminders.c.status == "pending")
        )
        assert pending_after == 1

    logout = client.post("/auth/session/logout", headers=headers)
    assert logout.status_code == 200
    client.cookies.set(ACCESS_TOKEN_COOKIE, "ios-access-token")
    apple_after_logout = client.get("/settings/apple-push")
    assert apple_after_logout.status_code == 200
    assert apple_after_logout.json()["connected"] is False


def test_apple_push_fails_closed_on_whitespace_and_bad_keys():
    settings = Settings(_env_file=None, APP_ENV="test", DATABASE_URL="sqlite://")
    settings.gust_dev_mode = False
    settings.apns_team_id = "   "
    settings.apns_key_id = "KEY"
    settings.apns_private_key = SecretStr("not-a-pem")
    settings.apns_token_encryption_key = SecretStr("not-a-fernet")
    assert not ApplePush(settings).available


def test_elevenlabs_detail_quota_error_is_classified_as_quota_exceeded():
    from app.services.transcription import ElevenLabsTranscriptionService, TranscriptionServiceError

    settings = Settings(_env_file=None, APP_ENV="test", DATABASE_URL="sqlite://")
    service = ElevenLabsTranscriptionService(settings)
    response = httpx.Response(
        401,
        request=httpx.Request("POST", "https://api.elevenlabs.io/v1/speech-to-text"),
        json={"detail": {"status": "quota_exceeded", "message": "Monthly character quota reached"}},
    )
    err = service._provider_error(response)
    assert isinstance(err, TranscriptionServiceError)
    assert err.failure_reason == "quota_exceeded"
    assert err.provider_error_code == "quota_exceeded"


def test_strip_json_fences_and_eastern_completed_date():
    from app.services.openrouter_models import _strip_json_fences

    assert _strip_json_fences('```json\n{"items": [0]}\n```') == '{"items": [0]}'
    late_utc = DigestTaskRecord(
        "1",
        "Late evening task",
        None,
        datetime(2026, 12, 18, 2, 0, tzinfo=UTC),
        "Work",
        None,
        None,
        None,
    )
    _, text, _markup = render(
        mode="weekly",
        start=date(2026, 12, 14),
        end=date(2026, 12, 20),
        today=date(2026, 12, 20),
        sections=[Section("Completed", [late_utc])],
        highlights=[],
    )
    assert "- Late evening task · Work · Thursday" in text


@pytest.mark.asyncio
async def test_jev_categorize_handles_malformed_probabilities_without_crashing(
    monkeypatch: pytest.MonkeyPatch,
):
    settings = Settings(_env_file=None, APP_ENV="test", DATABASE_URL="sqlite://")
    settings.openrouter_api_key = "test-openrouter-key"
    req = httpx.Request("POST", "https://openrouter.ai/api/v1/decisions")
    responses = [
        httpx.Response(
            200,
            request=req,
            json={"answers": {"group": {"choice": "grp-work", "probabilities": None}}},
        ),
        httpx.Response(
            200,
            request=req,
            json={
                "answers": {
                    "group": {
                        "choice": "grp-work",
                        "probabilities": {"grp-work": True, "grp-inbox": False},
                    }
                }
            },
        ),
    ]

    async def fake_post(self, url, **kwargs):
        return responses.pop(0)

    monkeypatch.setattr(httpx.AsyncClient, "post", fake_post)
    payload = ExtractorPayload(
        tasks=[
            ExtractedTaskCandidate(title="Task A", top_confidence=0.9),
            ExtractedTaskCandidate(title="Task B", top_confidence=0.9),
        ]
    )
    groups = [
        {"id": "grp-inbox", "name": "Inbox", "description": None},
        {"id": "grp-work", "name": "Work", "description": None},
    ]
    await categorize(settings, payload, groups, "grp-inbox")
    assert payload.tasks[0].group_id == "grp-inbox"
    assert payload.tasks[0].top_confidence == 0.0
    assert payload.tasks[1].group_id == "grp-inbox"
    assert payload.tasks[1].top_confidence == 0.0


def test_run_reminders_scheduled_failure_helper():
    from app.ops.run_reminders import _has_scheduled_failure

    assert _has_scheduled_failure({"task": {"sent": 1}, "daily": {"failed": True}}) is True
    assert _has_scheduled_failure({"task": {"sent": 1}}) is False


@pytest.mark.asyncio
async def test_elevenlabs_uses_scribe_v3_and_falls_back_to_openrouter_on_quota(
    monkeypatch: pytest.MonkeyPatch,
):
    from app.services.capture import CaptureService
    from app.services.model_preferences import ModelSelection, parse_stored_selection
    from app.services.transcription import (
        ElevenLabsTranscriptionService,
        TranscriptionResult,
        TranscriptionServiceError,
    )

    settings = Settings(_env_file=None, APP_ENV="test", DATABASE_URL="sqlite://")
    settings.elevenlabs_api_key = SecretStr("el-test-key")
    settings.openrouter_api_key = "or-test-key"

    # Legacy stored "voxtral" selection normalizes cleanly to openrouter_scribe.
    legacy = parse_stored_selection(
        {
            "dictation": "voxtral",
            "extraction": "claude",
            "categorization": "extractor",
            "email_summary": "muse",
        },
        settings,
    )
    assert legacy.dictation == "openrouter_scribe"

    # Direct ElevenLabs posts scribe_v3.
    seen_bodies: list[bytes] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen_bodies.append(request.content)
        return httpx.Response(200, json={"text": "Buy coffee"})

    direct = ElevenLabsTranscriptionService(settings, transport=httpx.MockTransport(handler))
    res = await direct.transcribe(
        audio_bytes=b"abc", filename="capture.m4a", content_type="audio/mp4"
    )
    assert res.transcript_text == "Buy coffee"
    assert b'name="model_id"' in seen_bodies[0] and b"scribe_v3" in seen_bodies[0]

    # When direct ElevenLabs hits quota_exceeded, iOS dictation falls back to OpenRouter Scribe v2.
    async def quota_fail(self, **kwargs):
        raise TranscriptionServiceError("quota", failure_reason="quota_exceeded")

    monkeypatch.setattr(ElevenLabsTranscriptionService, "transcribe", quota_fail)

    class _FallbackOpenRouter:
        called = False

        async def transcribe(self, **kwargs):
            self.called = True
            return TranscriptionResult(
                transcript_text="Fallback transcript", provider="openrouter", latency_ms=12
            )

    fallback = _FallbackOpenRouter()
    service = CaptureService(
        settings=settings,
        transcription_service=fallback,
        extraction_service=SimpleNamespace(),
        staging_service=SimpleNamespace(),
    )
    result = await service._transcribe_ios_audio(
        capture_id="cap-1",
        user_id="user-1",
        selection=ModelSelection(dictation="elevenlabs"),
        available_dictation=["elevenlabs", "openrouter_scribe"],
        audio=b"audio",
    )
    assert fallback.called is True
    assert result.transcript_text == "Fallback transcript"
    assert result.provider == "openrouter"

    # Clamps unavailable stored dictation back to openrouter_scribe when ELEVENLABS_API_KEY is unset
    settings.elevenlabs_api_key = None
    clamped = parse_stored_selection({"dictation": "elevenlabs", "extraction": "muse"}, settings)
    assert clamped.dictation == "openrouter_scribe"

    # ElevenLabs "credits remaining" wording & insufficient_credits code classify as quota_exceeded
    el_service = ElevenLabsTranscriptionService(settings)
    credits_err = el_service._provider_error(
        httpx.Response(
            401,
            request=httpx.Request("POST", "https://api.elevenlabs.io/v1/speech-to-text"),
            json={"detail": {"status": "insufficient_credits", "message": "0 credits remaining"}},
        )
    )
    assert isinstance(credits_err, TranscriptionServiceError)
    assert credits_err.failure_reason == "quota_exceeded"


def test_apple_push_test_rate_limit_returns_429_and_cleans_invalid_token(
    app: FastAPI, client: TestClient, monkeypatch: pytest.MonkeyPatch
):
    key = ec.generate_private_key(ec.SECP256R1()).private_bytes(
        serialization.Encoding.PEM,
        serialization.PrivateFormat.PKCS8,
        serialization.NoEncryption(),
    )
    user_id = "33333333-3333-3333-3333-333333333333"

    class _FakeAuth:
        def ensure_configured(self) -> None:
            return None

        def validate_access_token(self, access_token: str, *, allow_expired: bool = False):
            del access_token, allow_expired
            return AuthenticatedIdentity(
                user_id=user_id, email="user@example.com", display_name="Gust User"
            )

        async def logout(self, refresh_token: str | None) -> None:
            del refresh_token

    app.dependency_overrides[get_auth_service] = lambda: _FakeAuth()
    settings: Settings = app.state.settings
    settings.gust_dev_mode = False
    settings.apns_private_key = SecretStr(key.decode())
    settings.apns_token_encryption_key = SecretStr(Fernet.generate_key().decode())
    settings.apns_team_id, settings.apns_key_id = "TESTTEAMID", "TESTKEY_ID"

    with connection_scope(settings.database_url) as connection:
        upsert_user(
            connection,
            user_id=user_id,
            email="user@example.com",
            display_name="Gust User",
            timezone="America/Toronto",
        )
        ensure_inbox_group(connection, user_id=user_id)

    client.cookies.set(ACCESS_TOKEN_COOKIE, "ios-access-token")
    client.cookies.set(CSRF_COOKIE, "ios-csrf-token")
    headers = {"X-CSRF-Token": "ios-csrf-token", "Origin": "capacitor://localhost"}

    assert (
        client.put(
            "/settings/apple-push",
            json={"token": "b" * 64, "environment": "development", "task_alerts": True},
            headers=headers,
        ).status_code
        == 200
    )

    async def ok_send(self, **kwargs):
        return "apns-id-ok"

    monkeypatch.setattr(ApplePush, "send", ok_send)
    for _ in range(3):
        assert client.post("/settings/apple-push/test", headers=headers).status_code == 204
    fourth = client.post("/settings/apple-push/test", headers=headers)
    assert fourth.status_code == 429

    # Reset counter and verify invalid_token rejection cleans up the persisted installation
    with connection_scope(settings.database_url) as connection:
        connection.execute(sa.text("DELETE FROM rate_limit_counters"))

    async def invalid_send(self, **kwargs):
        raise ApplePushError("apple_push_rejected", invalid_token=True, status_code=410)

    monkeypatch.setattr(ApplePush, "send", invalid_send)
    assert client.post("/settings/apple-push/test", headers=headers).status_code == 503
    assert client.get("/settings/apple-push").json()["connected"] is False


@pytest.mark.anyio
async def test_openrouter_complete_uses_minimal_excluded_reasoning(monkeypatch):
    from app.services.openrouter_models import MUSE_MODEL, complete

    captured: dict[str, object] = {}

    class _FakeResponse:
        status_code = 200

        def raise_for_status(self) -> None:
            return None

        def json(self) -> dict[str, object]:
            return {"choices": [{"finish_reason": "stop", "message": {"content": '{"ok": true}'}}]}

    class _FakeClient:
        def __init__(self, **kwargs):
            del kwargs

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return None

        async def post(self, url: str, *, headers: dict[str, str], json: dict[str, object]):
            del headers
            captured["url"] = url
            captured["json"] = json
            return _FakeResponse()

    monkeypatch.setattr(httpx, "AsyncClient", _FakeClient)
    settings = Settings(
        _env_file=None,
        APP_ENV="test",
        DATABASE_URL="sqlite://",
        OPENROUTER_API_KEY="test-key",
    )
    out = await complete(
        settings,
        model=MUSE_MODEL,
        system="sys",
        content="hi",
        max_tokens=512,
        timeout=5.0,
    )
    assert out == '{"ok": true}'
    assert captured["json"]["reasoning"] == {"effort": "minimal", "exclude": True}
