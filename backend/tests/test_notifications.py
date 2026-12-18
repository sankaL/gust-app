from __future__ import annotations

from dataclasses import dataclass

from fastapi import FastAPI
from starlette.testclient import TestClient

from app.core.dependencies import get_auth_service
from app.core.security import ACCESS_TOKEN_COOKIE, CSRF_COOKIE
from app.db.engine import connection_scope
from app.db.repositories import upsert_user
from app.services.auth import AuthenticatedIdentity

USER_ID = "11111111-1111-1111-1111-111111111111"


@dataclass
class FakeAuthService:
    def ensure_configured(self) -> None:
        return None

    def validate_access_token(
        self,
        access_token: str,
        *,
        allow_expired: bool = False,
    ) -> AuthenticatedIdentity:
        del allow_expired
        assert access_token == "access-token"
        return AuthenticatedIdentity(
            user_id=USER_ID,
            email="user@example.com",
            display_name="Gust User",
        )


def _authenticate(app: FastAPI, client: TestClient) -> dict[str, str]:
    app.dependency_overrides[get_auth_service] = lambda: FakeAuthService()
    with connection_scope(client.app.state.settings.database_url) as connection:
        upsert_user(
            connection,
            user_id=USER_ID,
            email="user@example.com",
            display_name="Gust User",
            timezone="America/Toronto",
        )
    client.cookies.set(ACCESS_TOKEN_COOKIE, "access-token")
    client.cookies.set(CSRF_COOKIE, "csrf-token")
    return {"X-CSRF-Token": "csrf-token", "Origin": "capacitor://localhost"}


def test_get_and_update_notification_settings(app: FastAPI, client: TestClient) -> None:
    headers = _authenticate(app, client)

    initial = client.get("/settings/notifications")
    assert initial.status_code == 200
    assert initial.json() == {
        "email_daily_enabled": True,
        "email_weekly_enabled": True,
        "date_only_reminder_time": "08:00:00",
        "timezone": "America/Toronto",
    }

    updated = client.patch(
        "/settings/notifications",
        json={
            "email_daily_enabled": False,
            "date_only_reminder_time": "08:30:00",
        },
        headers=headers,
    )
    assert updated.status_code == 200
    assert updated.json() == {
        "email_daily_enabled": False,
        "email_weekly_enabled": True,
        "date_only_reminder_time": "08:30:00",
        "timezone": "America/Toronto",
    }


def test_pushover_routes_are_retired(app: FastAPI, client: TestClient) -> None:
    headers = _authenticate(app, client)
    connect = client.post("/settings/notifications/pushover/connect", headers=headers)
    disconnect = client.delete("/settings/notifications/pushover", headers=headers)
    assert connect.status_code == 404
    assert disconnect.status_code == 404
