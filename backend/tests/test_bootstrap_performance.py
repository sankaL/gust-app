"""Tests for the single-shot startup bootstrap endpoint and request-path DB consolidation."""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta

import pytest
from fastapi import FastAPI
from starlette.testclient import TestClient

import app.core.rate_limits as rate_limits_module
import app.db.engine as engine_module
from app.core.dependencies import get_auth_service
from app.core.middleware import RequestContextMiddleware
from app.core.security import ACCESS_TOKEN_COOKIE
from app.db.engine import connection_scope
from app.db.repositories import (
    complete_task_if_open,
    create_capture,
    create_extracted_task,
    create_group,
    create_subtask,
    create_task,
    ensure_inbox_group,
    update_extracted_task_status,
    upsert_user,
)
from app.db.schema import allowed_users
from app.services.auth import LocalDevAuthService

OTHER_USER_ID = "22222222-2222-2222-2222-222222222222"


def _middleware(app: FastAPI) -> RequestContextMiddleware:
    current = app.middleware_stack
    while current is not None:
        if isinstance(current, RequestContextMiddleware):
            return current
        current = getattr(current, "app", None)
    raise AssertionError("RequestContextMiddleware not found")


def _server_timing(response) -> dict[str, float]:
    stages: dict[str, float] = {}
    for entry in response.headers.get("Server-Timing", "").split(","):
        name, _, duration = entry.strip().partition(";dur=")
        if name:
            stages[name] = float(duration)
    return stages


def _sign_in_local_dev(app: FastAPI, client: TestClient) -> tuple[str, str]:
    settings = app.state.settings
    settings.gust_dev_mode = True
    settings.local_dev_auth_secret = "0123456789abcdef0123456789abcdef"
    dev_auth = LocalDevAuthService(settings)
    app.state.auth_service = dev_auth
    app.dependency_overrides[get_auth_service] = lambda: dev_auth
    _middleware(app).auth_service = dev_auth
    session = dev_auth.create_dev_session()
    with connection_scope(settings.database_url) as connection:
        upsert_user(
            connection,
            user_id=session.identity.user_id,
            email=session.identity.email,
            display_name=session.identity.display_name,
            timezone="UTC",
        )
        inbox = ensure_inbox_group(connection, user_id=session.identity.user_id)
    client.cookies.set(ACCESS_TOKEN_COOKIE, session.tokens.access_token)
    return session.identity.user_id, inbox.id


def test_bootstrap_returns_signed_out_when_unauthenticated(client: TestClient) -> None:
    response = client.get("/auth/session/bootstrap")

    assert response.status_code == 200
    payload = response.json()
    assert payload == {
        "signed_in": False,
        "user": None,
        "timezone": None,
        "inbox_group_id": None,
        "csrf_token": None,
        "groups": [],
        "tasks": None,
        "pending_tasks": [],
    }


def test_bootstrap_returns_session_groups_tasks_and_pending_with_minimal_db_connections(
    app: FastAPI,
    client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    user_id, inbox_id = _sign_in_local_dev(app, client)
    database_url = app.state.settings.database_url
    today = datetime.now(UTC).date()

    with connection_scope(database_url) as connection:
        work_group = create_group(
            connection,
            user_id=user_id,
            name="Work",
            description="Work tasks",
        )
        open_task = create_task(
            connection,
            user_id=user_id,
            group_id=work_group.id,
            title="Ship iOS startup speedup",
            description=None,
            due_date=today,
            reminder_at=None,
            reminder_date=None,
            reminder_offset_minutes=None,
            recurrence_frequency=None,
            recurrence_interval=None,
            recurrence_weekday=None,
            recurrence_day_of_month=None,
            recurrence_month=None,
            capture_id=None,
            needs_review=False,
        )
        create_subtask(connection, user_id=user_id, task_id=open_task.id, title="Measure cold boot")
        completed_task = create_task(
            connection,
            user_id=user_id,
            group_id=inbox_id,
            title="Already done",
            description=None,
            due_date=None,
            reminder_at=None,
            reminder_date=None,
            reminder_offset_minutes=None,
            recurrence_frequency=None,
            recurrence_interval=None,
            recurrence_weekday=None,
            recurrence_day_of_month=None,
            recurrence_month=None,
            capture_id=None,
            needs_review=False,
        )
        complete_task_if_open(
            connection,
            user_id=user_id,
            task_id=completed_task.id,
            completed_at=datetime.now(UTC),
        )
        capture = create_capture(
            connection,
            user_id=user_id,
            input_type="text",
            status="ready_for_review",
            source_text="Call dentist",
            transcript_text="Call dentist",
            expires_at=datetime.now(UTC) + timedelta(days=7),
        )
        create_extracted_task(
            connection,
            user_id=user_id,
            capture_id=capture.id,
            title="Call dentist",
            description=None,
            group_id=inbox_id,
            group_name="Inbox",
            due_date=today + timedelta(days=1),
            reminder_at=None,
            reminder_date=None,
            recurrence_frequency=None,
            recurrence_weekday=None,
            recurrence_day_of_month=None,
            recurrence_month=None,
            top_confidence=0.92,
            needs_review=False,
            subtask_titles=[],
        )
        approved_item = create_extracted_task(
            connection,
            user_id=user_id,
            capture_id=capture.id,
            title="Old approved item",
            description=None,
            group_id=inbox_id,
            group_name="Inbox",
            due_date=None,
            reminder_at=None,
            reminder_date=None,
            recurrence_frequency=None,
            recurrence_weekday=None,
            recurrence_day_of_month=None,
            recurrence_month=None,
            top_confidence=0.95,
            needs_review=False,
            subtask_titles=[],
        )
        update_extracted_task_status(
            connection,
            user_id=user_id,
            extracted_task_id=approved_item.id,
            status="approved",
        )

    connection_count = 0
    original_connection_scope = engine_module.connection_scope

    def counting_connection_scope(*args, **kwargs):  # type: ignore[no-untyped-def]
        nonlocal connection_count
        connection_count += 1
        return original_connection_scope(*args, **kwargs)

    monkeypatch.setattr(engine_module, "connection_scope", counting_connection_scope)
    monkeypatch.setattr(rate_limits_module, "connection_scope", counting_connection_scope)

    validate_calls = 0
    original_validate = LocalDevAuthService.validate_access_token

    def counting_validate(self, access_token: str, *, allow_expired: bool = False):  # type: ignore[no-untyped-def]
        nonlocal validate_calls
        validate_calls += 1
        return original_validate(self, access_token, allow_expired=allow_expired)

    monkeypatch.setattr(LocalDevAuthService, "validate_access_token", counting_validate)

    response = client.get("/auth/session/bootstrap")

    assert response.status_code == 200
    # 1 combined IP+user rate-limit connection + 1 auth+workspace bootstrap connection.
    assert connection_count == 2
    # Middleware caches validated_identity so the route does not re-verify the JWT.
    assert validate_calls == 1

    payload = response.json()
    assert payload["signed_in"] is True
    assert payload["user"]["id"] == user_id
    assert payload["inbox_group_id"] == inbox_id
    assert payload["csrf_token"]
    assert {g["name"] for g in payload["groups"]} == {"Inbox", "Work"}
    work_summary = next(g for g in payload["groups"] if g["name"] == "Work")
    assert work_summary["open_task_count"] == 1
    assert work_summary["completed_task_count"] == 0

    assert payload["tasks"]["has_more"] is False
    assert len(payload["tasks"]["items"]) == 1
    assert payload["tasks"]["items"][0]["id"] == open_task.id
    assert payload["tasks"]["items"][0]["subtask_count"] == 1

    assert len(payload["pending_tasks"]) == 1
    assert payload["pending_tasks"][0]["title"] == "Call dentist"

    stages = _server_timing(response)
    assert {
        "auth.token",
        "ratelimit.ip",
        "ratelimit.user",
        "auth.session.resolve",
        "db.bootstrap.workspace",
        "request.total",
    } <= stages.keys()


def test_bootstrap_scopes_data_to_authenticated_user(app: FastAPI, client: TestClient) -> None:
    user_id, _ = _sign_in_local_dev(app, client)
    database_url = app.state.settings.database_url

    with connection_scope(database_url) as connection:
        upsert_user(
            connection,
            user_id=OTHER_USER_ID,
            email="other@example.com",
            display_name="Other User",
            timezone="UTC",
        )
        other_inbox = ensure_inbox_group(connection, user_id=OTHER_USER_ID)
        create_task(
            connection,
            user_id=OTHER_USER_ID,
            group_id=other_inbox.id,
            title="Private other user task",
            description=None,
            due_date=date(2026, 12, 20),
            reminder_at=None,
            reminder_date=None,
            reminder_offset_minutes=None,
            recurrence_frequency=None,
            recurrence_interval=None,
            recurrence_weekday=None,
            recurrence_day_of_month=None,
            recurrence_month=None,
            capture_id=None,
            needs_review=False,
        )

    response = client.get("/auth/session/bootstrap")
    assert response.status_code == 200
    payload = response.json()
    assert payload["user"]["id"] == user_id
    assert payload["tasks"]["items"] == []
    assert all(group["name"] == "Inbox" for group in payload["groups"])


def test_bootstrap_rejects_disallowed_email_and_clears_session_cookies(
    app: FastAPI,
    client: TestClient,
) -> None:
    _sign_in_local_dev(app, client)
    with connection_scope(app.state.settings.database_url) as connection:
        connection.execute(allowed_users.delete())

    response = client.get("/auth/session/bootstrap")

    assert response.status_code == 403
    assert response.json()["error"]["code"] == "auth_email_not_allowed"
    assert ACCESS_TOKEN_COOKIE in response.headers.get("set-cookie", "")


def test_rate_limit_expired_cleanup_is_throttled_between_back_to_back_requests(
    client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    cleanup_calls = 0
    original_cleanup = rate_limits_module.delete_expired_rate_limit_counters

    def counting_cleanup(*args, **kwargs):  # type: ignore[no-untyped-def]
        nonlocal cleanup_calls
        cleanup_calls += 1
        return original_cleanup(*args, **kwargs)

    monkeypatch.setattr(rate_limits_module, "delete_expired_rate_limit_counters", counting_cleanup)

    assert client.get("/auth/session").status_code == 200
    assert client.get("/auth/session").status_code == 200
    assert client.get("/auth/session").status_code == 200

    assert cleanup_calls == 1


def test_bootstrap_supports_gzip_compression(app: FastAPI, client: TestClient) -> None:
    user_id, inbox_id = _sign_in_local_dev(app, client)
    with connection_scope(app.state.settings.database_url) as connection:
        for index in range(12):
            create_task(
                connection,
                user_id=user_id,
                group_id=inbox_id,
                title=f"Long enough task title to exceed gzip threshold #{index}",
                description="Detailed description for compression verification.",
                due_date=None,
                reminder_at=None,
                reminder_date=None,
                reminder_offset_minutes=None,
                recurrence_frequency=None,
                recurrence_interval=None,
                recurrence_weekday=None,
                recurrence_day_of_month=None,
                recurrence_month=None,
                capture_id=None,
                needs_review=False,
            )

    response = client.get("/auth/session/bootstrap", headers={"Accept-Encoding": "gzip"})

    assert response.status_code == 200
    assert response.headers.get("content-encoding") == "gzip"
    assert len(response.json()["tasks"]["items"]) == 12
