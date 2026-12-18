from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta

import sqlalchemy as sa
from cryptography.fernet import Fernet
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ec
from fastapi import FastAPI
from pydantic import SecretStr
from starlette.testclient import TestClient

from app.core.dependencies import get_auth_service
from app.core.security import ACCESS_TOKEN_COOKIE
from app.db.engine import connection_scope
from app.db.repositories import ensure_inbox_group, upsert_user
from app.db.schema import groups, reminders, subtasks, tasks
from app.services.apple_push import save_installation
from app.services.auth import AuthenticatedIdentity

USER_ID = "11111111-1111-1111-1111-111111111111"
OTHER_USER_ID = "22222222-2222-2222-2222-222222222222"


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


def _override_auth_service(app: FastAPI) -> None:
    app.dependency_overrides[get_auth_service] = lambda: FakeAuthService()


def _enable_apple_push_alerts(app: FastAPI, client: TestClient, *, user_id: str = USER_ID) -> None:
    del client
    key = ec.generate_private_key(ec.SECP256R1()).private_bytes(
        serialization.Encoding.PEM,
        serialization.PrivateFormat.PKCS8,
        serialization.NoEncryption(),
    )
    settings = app.state.settings
    settings.gust_dev_mode = False
    settings.apns_team_id = "TESTTEAMID"
    settings.apns_key_id = "TESTKEY_ID"
    settings.apns_private_key = SecretStr(key.decode())
    fernet_key = Fernet.generate_key().decode()
    settings.apns_token_encryption_key = SecretStr(fernet_key)
    encrypted_token = Fernet(fernet_key.encode()).encrypt(("a" * 64).encode()).decode()
    with connection_scope(settings.database_url) as connection:
        save_installation(
            connection,
            user_id,
            values={
                "token": encrypted_token,
                "environment": "development",
                "task_alerts": True,
            },
        )


def _seed_user(client: TestClient, *, user_id: str = USER_ID, timezone_name: str = "UTC") -> str:
    with connection_scope(client.app.state.settings.database_url) as connection:
        upsert_user(
            connection,
            user_id=user_id,
            email=f"{user_id}@example.com",
            display_name="Gust User",
            timezone=timezone_name,
        )
        inbox = ensure_inbox_group(connection, user_id=user_id)
    return inbox.id


def _seed_group(
    client: TestClient,
    *,
    user_id: str,
    name: str,
    description: str | None = None,
) -> str:
    group_id = str(uuid.uuid4())
    with connection_scope(client.app.state.settings.database_url) as connection:
        connection.execute(
            groups.insert().values(
                id=group_id,
                user_id=user_id,
                name=name,
                description=description,
                is_system=False,
                system_key=None,
            )
        )
    return group_id


def _seed_task(
    client: TestClient,
    *,
    user_id: str,
    group_id: str,
    title: str,
    description: str | None = None,
    status: str = "open",
    needs_review: bool = False,
    due_date_value: date | None = None,
    reminder_at_value: datetime | None = None,
    reminder_date_value: date | None = None,
    reminder_offset_minutes: int | None = None,
    series_id: str | None = None,
    recurrence_frequency: str | None = None,
    recurrence_interval: int | None = None,
    recurrence_weekday: int | None = None,
    recurrence_day_of_month: int | None = None,
    deleted_at_value: datetime | None = None,
    created_at_value: datetime | None = None,
) -> str:
    task_id = str(uuid.uuid4())
    completed_at = datetime.now(UTC) if status == "completed" else None
    with connection_scope(client.app.state.settings.database_url) as connection:
        values = {
            "id": task_id,
            "user_id": user_id,
            "group_id": group_id,
            "capture_id": None,
            "series_id": series_id,
            "title": title,
            "description": description,
            "status": status,
            "needs_review": needs_review,
            "due_date": due_date_value,
            "reminder_at": reminder_at_value,
            "reminder_date": reminder_date_value,
            "reminder_offset_minutes": reminder_offset_minutes,
            "recurrence_frequency": recurrence_frequency,
            "recurrence_interval": recurrence_interval,
            "recurrence_weekday": recurrence_weekday,
            "recurrence_day_of_month": recurrence_day_of_month,
            "completed_at": completed_at,
            "deleted_at": deleted_at_value,
        }
        if created_at_value is not None:
            values["created_at"] = created_at_value
        connection.execute(tasks.insert().values(**values))
    return task_id


def _seed_reminder(
    client: TestClient,
    *,
    user_id: str,
    task_id: str,
    scheduled_for: datetime,
    status: str = "pending",
) -> None:
    with connection_scope(client.app.state.settings.database_url) as connection:
        connection.execute(
            reminders.insert().values(
                id=str(uuid.uuid4()),
                user_id=user_id,
                task_id=task_id,
                scheduled_for=scheduled_for,
                status=status,
                idempotency_key=f"task:{task_id}:scheduled:{scheduled_for.isoformat()}",
            )
        )


def _authenticated_headers(app: FastAPI, client: TestClient) -> dict[str, str]:
    _override_auth_service(app)
    _seed_user(client, user_id=USER_ID)
    client.cookies.set(ACCESS_TOKEN_COOKIE, "access-token")
    csrf_token = client.get("/auth/session").json()["csrf_token"]
    assert csrf_token is not None
    return {"X-CSRF-Token": csrf_token, "Origin": "http://frontend.test"}


def test_group_and_task_mutations_require_csrf(app: FastAPI, client: TestClient) -> None:
    _override_auth_service(app)
    inbox_group_id = _seed_user(client, user_id=USER_ID)
    task_id = _seed_task(client, user_id=USER_ID, group_id=inbox_group_id, title="Draft roadmap")
    client.cookies.set(ACCESS_TOKEN_COOKIE, "access-token")

    create_group_response = client.post("/groups", json={"name": "Travel"})
    update_task_response = client.patch(
        f"/tasks/{task_id}",
        json={
            "title": "Updated roadmap",
            "group_id": inbox_group_id,
            "due_date": None,
            "reminder_at": None,
            "recurrence": None,
        },
    )

    assert create_group_response.status_code == 403
    assert update_task_response.status_code == 403


def test_group_crud_rejects_duplicates_and_system_updates(
    app: FastAPI,
    client: TestClient,
) -> None:
    headers = _authenticated_headers(app, client)
    inbox_group_id = client.get("/auth/session").json()["inbox_group_id"]

    create_response = client.post(
        "/groups",
        json={"name": "Work", "description": "Professional work"},
        headers=headers,
    )
    duplicate_response = client.post(
        "/groups",
        json={"name": "work", "description": None},
        headers=headers,
    )
    rename_inbox_response = client.patch(
        f"/groups/{inbox_group_id}",
        json={"name": "Not Inbox"},
        headers=headers,
    )

    assert create_response.status_code == 201
    assert duplicate_response.status_code == 409
    assert duplicate_response.json()["error"]["code"] == "group_name_conflict"
    assert rename_inbox_response.status_code == 422


def test_group_validation_rejects_oversized_description(app: FastAPI, client: TestClient) -> None:
    headers = _authenticated_headers(app, client)

    response = client.post(
        "/groups",
        json={"name": "Work", "description": "a" * 501},
        headers=headers,
    )

    assert response.status_code == 422
    assert response.json()["error"]["code"] == "validation_error"


def test_group_patch_allows_clearing_description(app: FastAPI, client: TestClient) -> None:
    headers = _authenticated_headers(app, client)
    group_id = _seed_group(client, user_id=USER_ID, name="Work", description="Needs cleanup")

    response = client.patch(
        f"/groups/{group_id}",
        json={"description": ""},
        headers=headers,
    )

    assert response.status_code == 200
    assert response.json()["description"] is None

    with connection_scope(client.app.state.settings.database_url) as connection:
        group_row = connection.execute(sa.select(groups).where(groups.c.id == group_id)).one()

    assert group_row.description is None


def test_group_delete_reassigns_tasks_and_clears_review(app: FastAPI, client: TestClient) -> None:
    headers = _authenticated_headers(app, client)
    source_group_id = _seed_group(client, user_id=USER_ID, name="Source")
    destination_group_id = _seed_group(client, user_id=USER_ID, name="Destination")
    task_id = _seed_task(
        client,
        user_id=USER_ID,
        group_id=source_group_id,
        title="Move me",
        needs_review=True,
    )

    response = client.request(
        "DELETE",
        f"/groups/{source_group_id}",
        json={"destination_group_id": destination_group_id},
        headers=headers,
    )

    assert response.status_code == 200

    with connection_scope(client.app.state.settings.database_url) as connection:
        task_row = connection.execute(sa.select(tasks).where(tasks.c.id == task_id)).one()
        deleted_group = connection.execute(
            sa.select(groups).where(groups.c.id == source_group_id)
        ).first()

    assert deleted_group is None
    assert str(task_row.group_id) == destination_group_id
    assert task_row.needs_review is False


def test_create_task_persists_description(
    app: FastAPI,
    client: TestClient,
) -> None:
    headers = _authenticated_headers(app, client)
    group_id = _seed_group(client, user_id=USER_ID, name="Work")

    response = client.post(
        "/tasks",
        json={
            "title": "Review extraction contract",
            "description": "Capture the schema and UI contract changes for descriptions.",
            "group_id": group_id,
            "due_date": None,
            "reminder_at": None,
            "recurrence": None,
        },
        headers=headers,
    )

    assert response.status_code == 201
    payload = response.json()
    assert payload["description"] == "Capture the schema and UI contract changes for descriptions."

    with connection_scope(client.app.state.settings.database_url) as connection:
        task_row = connection.execute(sa.select(tasks).where(tasks.c.id == payload["id"])).one()

    assert task_row.description == "Capture the schema and UI contract changes for descriptions."


def test_create_task_rejects_oversized_title(app: FastAPI, client: TestClient) -> None:
    headers = _authenticated_headers(app, client)
    group_id = _seed_group(client, user_id=USER_ID, name="Work")

    response = client.post(
        "/tasks",
        json={
            "title": "a" * 201,
            "description": None,
            "group_id": group_id,
            "due_date": None,
            "reminder_at": None,
            "recurrence": None,
        },
        headers=headers,
    )

    assert response.status_code == 422
    assert response.json()["error"]["code"] == "validation_error"


def test_group_delete_reassigns_soft_deleted_tasks_too(app: FastAPI, client: TestClient) -> None:
    headers = _authenticated_headers(app, client)
    source_group_id = _seed_group(client, user_id=USER_ID, name="Archive Source")
    destination_group_id = _seed_group(client, user_id=USER_ID, name="Archive Destination")
    deleted_task_id = _seed_task(
        client,
        user_id=USER_ID,
        group_id=source_group_id,
        title="Previously deleted task",
        deleted_at_value=datetime.now(UTC),
    )

    response = client.request(
        "DELETE",
        f"/groups/{source_group_id}",
        json={"destination_group_id": destination_group_id},
        headers=headers,
    )

    assert response.status_code == 200

    with connection_scope(client.app.state.settings.database_url) as connection:
        task_row = connection.execute(sa.select(tasks).where(tasks.c.id == deleted_task_id)).one()
        deleted_group = connection.execute(
            sa.select(groups).where(groups.c.id == source_group_id)
        ).first()

    assert deleted_group is None
    assert str(task_row.group_id) == destination_group_id


def test_list_tasks_applies_sorting_and_user_scope(app: FastAPI, client: TestClient) -> None:
    headers = _authenticated_headers(app, client)
    group_id = _seed_group(client, user_id=USER_ID, name="Personal")
    _seed_user(client, user_id=OTHER_USER_ID)
    other_group_id = _seed_group(client, user_id=OTHER_USER_ID, name="Other")

    today = datetime.now(UTC).date()
    _seed_task(
        client,
        user_id=USER_ID,
        group_id=group_id,
        title="Old overdue",
        due_date_value=today - timedelta(days=2),
    )
    _seed_task(
        client,
        user_id=USER_ID,
        group_id=group_id,
        title="Flagged today",
        due_date_value=today,
        needs_review=True,
    )
    _seed_task(
        client,
        user_id=USER_ID,
        group_id=group_id,
        title="Tomorrow task",
        due_date_value=today + timedelta(days=1),
    )
    _seed_task(
        client,
        user_id=USER_ID,
        group_id=group_id,
        title="No date task",
        needs_review=True,
    )
    _seed_task(
        client,
        user_id=OTHER_USER_ID,
        group_id=other_group_id,
        title="Other user task",
        due_date_value=today,
    )

    response = client.get(f"/tasks?group_id={group_id}", headers=headers)

    assert response.status_code == 200
    payload = response.json()
    assert [item["title"] for item in payload["items"]] == [
        "Old overdue",
        "Flagged today",
        "Tomorrow task",
        "No date task",
    ]
    assert [item["due_bucket"] for item in payload["items"]] == [
        "overdue",
        "due_soon",
        "due_soon",
        "no_date",
    ]


def test_list_tasks_searches_literal_title_and_description_with_scope(
    app: FastAPI,
    client: TestClient,
) -> None:
    headers = _authenticated_headers(app, client)
    projects_group_id = _seed_group(client, user_id=USER_ID, name="Projects")
    errands_group_id = _seed_group(client, user_id=USER_ID, name="Errands")
    _seed_user(client, user_id=OTHER_USER_ID)
    other_group_id = _seed_group(client, user_id=OTHER_USER_ID, name="Private")
    search_time = datetime.now(UTC)

    _seed_task(
        client,
        user_id=USER_ID,
        group_id=projects_group_id,
        title="Quarterly ROADMAP",
        created_at_value=search_time - timedelta(seconds=1),
    )
    _seed_task(
        client,
        user_id=USER_ID,
        group_id=projects_group_id,
        title="Call Alice",
        description="Discuss the launch checklist",
    )
    _seed_task(
        client,
        user_id=USER_ID,
        group_id=projects_group_id,
        title="Budget is 100% ready",
    )
    _seed_task(
        client,
        user_id=USER_ID,
        group_id=errands_group_id,
        title="Roadmap pickup",
        created_at_value=search_time,
    )
    _seed_task(
        client,
        user_id=USER_ID,
        group_id=projects_group_id,
        title="Roadmap completed",
        status="completed",
    )
    _seed_task(
        client,
        user_id=USER_ID,
        group_id=projects_group_id,
        title="Roadmap deleted",
        deleted_at_value=datetime.now(UTC),
    )
    _seed_task(
        client,
        user_id=OTHER_USER_ID,
        group_id=other_group_id,
        title="Roadmap private",
    )

    title_response = client.get(
        "/tasks",
        params={"group_id": projects_group_id, "status": "open", "q": "roadMAP"},
        headers=headers,
    )
    description_response = client.get(
        "/tasks",
        params={"group_id": projects_group_id, "status": "open", "q": "LAUNCH"},
        headers=headers,
    )
    literal_response = client.get(
        "/tasks",
        params={"group_id": projects_group_id, "status": "open", "q": "%"},
        headers=headers,
    )
    all_groups_response = client.get(
        "/tasks",
        params={"status": "open", "q": "roadmap", "limit": 1},
        headers=headers,
    )

    assert title_response.status_code == 200
    assert [item["title"] for item in title_response.json()["items"]] == [
        "Quarterly ROADMAP"
    ]
    assert [item["title"] for item in description_response.json()["items"]] == ["Call Alice"]
    assert [item["title"] for item in literal_response.json()["items"]] == [
        "Budget is 100% ready"
    ]

    first_page = all_groups_response.json()
    assert all_groups_response.status_code == 200
    assert first_page["has_more"] is True
    assert first_page["next_cursor"] is not None
    second_page_response = client.get(
        "/tasks",
        params={
            "status": "open",
            "q": "roadmap",
            "limit": 1,
            "cursor": first_page["next_cursor"],
        },
        headers=headers,
    )
    searched_titles = {
        first_page["items"][0]["title"],
        second_page_response.json()["items"][0]["title"],
    }
    assert searched_titles == {"Quarterly ROADMAP", "Roadmap pickup"}, (
        first_page,
        second_page_response.json(),
    )
    assert second_page_response.json()["has_more"] is False


def test_list_tasks_rejects_an_overlong_search_query(app: FastAPI, client: TestClient) -> None:
    headers = _authenticated_headers(app, client)

    response = client.get("/tasks", params={"q": "x" * 201}, headers=headers)

    assert response.status_code == 422


def test_list_tasks_returns_subtask_counts_from_returned_page(
    app: FastAPI, client: TestClient
) -> None:
    headers = _authenticated_headers(app, client)
    group_id = _seed_group(client, user_id=USER_ID, name="Projects")
    other_user_inbox_id = _seed_user(client, user_id=OTHER_USER_ID)

    parent_task_id = _seed_task(client, user_id=USER_ID, group_id=group_id, title="Parent task")
    single_subtask_task_id = _seed_task(
        client,
        user_id=USER_ID,
        group_id=group_id,
        title="Single subtask task",
    )
    other_task_id = _seed_task(
        client,
        user_id=OTHER_USER_ID,
        group_id=other_user_inbox_id,
        title="Other user parent",
    )

    with connection_scope(client.app.state.settings.database_url) as connection:
        connection.execute(
            subtasks.insert(),
            [
                {
                    "id": str(uuid.uuid4()),
                    "task_id": parent_task_id,
                    "user_id": USER_ID,
                    "title": "First child",
                    "is_completed": False,
                },
                {
                    "id": str(uuid.uuid4()),
                    "task_id": parent_task_id,
                    "user_id": USER_ID,
                    "title": "Second child",
                    "is_completed": False,
                },
                {
                    "id": str(uuid.uuid4()),
                    "task_id": single_subtask_task_id,
                    "user_id": USER_ID,
                    "title": "Only child",
                    "is_completed": False,
                },
                {
                    "id": str(uuid.uuid4()),
                    "task_id": other_task_id,
                    "user_id": OTHER_USER_ID,
                    "title": "Other child",
                    "is_completed": False,
                },
            ],
        )

    response = client.get(f"/tasks?group_id={group_id}", headers=headers)

    assert response.status_code == 200
    subtask_counts = {item["title"]: item["subtask_count"] for item in response.json()["items"]}
    assert subtask_counts == {
        "Parent task": 2,
        "Single subtask task": 1,
    }


def test_update_task_keeps_digest_only_reminder_state_and_series_id(
    app: FastAPI,
    client: TestClient,
) -> None:
    headers = _authenticated_headers(app, client)
    first_group_id = _seed_group(client, user_id=USER_ID, name="Inbox Mirror")
    second_group_id = _seed_group(client, user_id=USER_ID, name="Work")
    task_id = _seed_task(
        client,
        user_id=USER_ID,
        group_id=first_group_id,
        title="Review route contracts",
        needs_review=True,
    )

    reminder_at_value = (datetime.now(UTC) + timedelta(days=2)).replace(microsecond=0)
    update_response = client.patch(
        f"/tasks/{task_id}",
        json={
            "title": "Review task route contracts",
            "description": "Keep the task route contract aligned with the new API shape.",
            "group_id": second_group_id,
            "due_date": str(date.today() + timedelta(days=2)),
            "reminder_at": reminder_at_value.isoformat().replace("+00:00", "Z"),
            "recurrence": {"frequency": "weekly", "weekday": 2, "day_of_month": None},
        },
        headers=headers,
    )

    assert update_response.status_code == 200

    with connection_scope(client.app.state.settings.database_url) as connection:
        task_row = connection.execute(sa.select(tasks).where(tasks.c.id == task_id)).one()
        reminder_rows = connection.execute(sa.select(reminders)).fetchall()

    assert str(task_row.group_id) == second_group_id
    assert task_row.description == "Keep the task route contract aligned with the new API shape."
    assert task_row.needs_review is False
    assert task_row.series_id is not None
    assert task_row.recurrence_frequency == "weekly"
    assert reminder_rows == []

    clear_response = client.patch(
        f"/tasks/{task_id}",
        json={
            "title": "Review task route contracts",
            "description": None,
            "group_id": second_group_id,
            "due_date": None,
            "reminder_at": None,
            "recurrence": None,
        },
        headers=headers,
    )

    assert clear_response.status_code == 200

    with connection_scope(client.app.state.settings.database_url) as connection:
        cleared_task_row = connection.execute(sa.select(tasks).where(tasks.c.id == task_id)).one()
        cleared_reminder_rows = connection.execute(sa.select(reminders)).fetchall()

    assert cleared_task_row.series_id is None
    assert cleared_task_row.recurrence_frequency is None
    assert cleared_task_row.reminder_at is None
    assert cleared_task_row.description is None
    assert cleared_reminder_rows == []


def test_update_task_preserves_date_only_reminder_when_omitted_from_patch(
    app: FastAPI,
    client: TestClient,
) -> None:
    headers = _authenticated_headers(app, client)
    group_id = _seed_group(client, user_id=USER_ID, name="Inbox Mirror")
    reminder_date = date.today() + timedelta(days=2)
    task_id = _seed_task(
        client,
        user_id=USER_ID,
        group_id=group_id,
        title="Review notification preferences",
        due_date_value=reminder_date,
        reminder_date_value=reminder_date,
    )

    response = client.patch(
        f"/tasks/{task_id}",
        json={
            "title": "Review notification preferences today",
            "group_id": group_id,
            "due_date": reminder_date.isoformat(),
            "reminder_at": None,
            "recurrence": None,
        },
        headers=headers,
    )

    assert response.status_code == 200
    with connection_scope(client.app.state.settings.database_url) as connection:
        task_row = connection.execute(sa.select(tasks).where(tasks.c.id == task_id)).one()
    assert task_row.reminder_date == reminder_date


def test_update_task_does_not_reopen_a_sent_reminder_when_schedule_is_unchanged(
    app: FastAPI,
    client: TestClient,
) -> None:
    headers = _authenticated_headers(app, client)
    _enable_apple_push_alerts(app, client)
    group_id = _seed_group(client, user_id=USER_ID, name="Inbox Mirror")
    reminder_at = (datetime.now(UTC) + timedelta(days=1)).replace(microsecond=0)
    task_id = _seed_task(
        client,
        user_id=USER_ID,
        group_id=group_id,
        title="Review notification preferences",
        due_date_value=reminder_at.date(),
        reminder_at_value=reminder_at,
    )
    scheduled_for = reminder_at - timedelta(minutes=30)
    _seed_reminder(
        client,
        user_id=USER_ID,
        task_id=task_id,
        scheduled_for=scheduled_for,
        status="sent",
    )

    response = client.patch(
        f"/tasks/{task_id}",
        json={
            "title": "Review notification preferences again",
            "group_id": group_id,
            "due_date": reminder_at.date().isoformat(),
            "reminder_at": reminder_at.isoformat().replace("+00:00", "Z"),
            "recurrence": None,
        },
        headers=headers,
    )

    assert response.status_code == 200
    with connection_scope(client.app.state.settings.database_url) as connection:
        reminder_row = connection.execute(
            sa.select(reminders).where(reminders.c.task_id == task_id)
        ).one()

    assert reminder_row.status == "sent"
    assert reminder_row.scheduled_for == scheduled_for.replace(tzinfo=None)


def test_update_task_moves_overdue_task_with_reminder_at_to_future(
    app: FastAPI,
    client: TestClient,
) -> None:
    headers = _authenticated_headers(app, client)
    _enable_apple_push_alerts(app, client)
    group_id = _seed_group(client, user_id=USER_ID, name="Overdue Group")
    past_date = date.today() - timedelta(days=3)
    past_reminder_at = datetime.combine(past_date, time(9, 30), tzinfo=UTC)
    task_id = _seed_task(
        client,
        user_id=USER_ID,
        group_id=group_id,
        title="Overdue task with reminder",
        due_date_value=past_date,
        reminder_at_value=past_reminder_at,
        reminder_offset_minutes=570,
    )
    scheduled_for = past_reminder_at - timedelta(minutes=30)
    _seed_reminder(
        client,
        user_id=USER_ID,
        task_id=task_id,
        scheduled_for=scheduled_for,
        status="sent",
    )

    future_date = date.today() + timedelta(days=5)
    # Simulate the frontend moving the due date while passing the old reminder timestamp.
    response = client.patch(
        f"/tasks/{task_id}",
        json={
            "title": "Overdue task with reminder",
            "group_id": group_id,
            "due_date": future_date.isoformat(),
            "reminder_at": past_reminder_at.isoformat().replace("+00:00", "Z"),
            "recurrence": None,
        },
        headers=headers,
    )

    assert response.status_code == 200
    expected_reminder_at = datetime.combine(future_date, time(9, 30), tzinfo=UTC)
    with connection_scope(client.app.state.settings.database_url) as connection:
        task_row = connection.execute(sa.select(tasks).where(tasks.c.id == task_id)).one()
        reminder_row = connection.execute(
            sa.select(reminders).where(reminders.c.task_id == task_id)
        ).one()

    assert task_row.due_date == future_date
    assert task_row.reminder_at == expected_reminder_at.replace(tzinfo=None)
    assert task_row.reminder_offset_minutes == 570
    assert reminder_row.status == "pending"
    assert reminder_row.scheduled_for == (expected_reminder_at - timedelta(minutes=30)).replace(
        tzinfo=None
    )


def test_update_task_moves_due_today_task_with_past_reminder_at_to_future(
    app: FastAPI,
    client: TestClient,
) -> None:
    headers = _authenticated_headers(app, client)
    _enable_apple_push_alerts(app, client)
    group_id = _seed_group(client, user_id=USER_ID, name="Today Group")
    today = date.today()
    # Reminder earlier today (in the past relative to now, or morning of today)
    past_reminder_at = (datetime.now(UTC) - timedelta(hours=2)).replace(microsecond=0)
    task_id = _seed_task(
        client,
        user_id=USER_ID,
        group_id=group_id,
        title="Due today task with morning reminder",
        due_date_value=today,
        reminder_at_value=past_reminder_at,
    )

    future_date = today + timedelta(days=2)
    response = client.patch(
        f"/tasks/{task_id}",
        json={
            "title": "Due today task with morning reminder",
            "group_id": group_id,
            "due_date": future_date.isoformat(),
            "reminder_at": past_reminder_at.isoformat().replace("+00:00", "Z"),
            "recurrence": None,
        },
        headers=headers,
    )

    assert response.status_code == 200
    expected_reminder_at = datetime.combine(future_date, past_reminder_at.time(), tzinfo=UTC)
    with connection_scope(client.app.state.settings.database_url) as connection:
        task_row = connection.execute(sa.select(tasks).where(tasks.c.id == task_id)).one()

    assert task_row.due_date == future_date
    assert task_row.reminder_at == expected_reminder_at.replace(tzinfo=None)


def test_update_task_moves_overdue_task_with_date_only_reminder_to_future(
    app: FastAPI,
    client: TestClient,
) -> None:
    headers = _authenticated_headers(app, client)
    group_id = _seed_group(client, user_id=USER_ID, name="Overdue Date-Only")
    past_date = date.today() - timedelta(days=4)
    task_id = _seed_task(
        client,
        user_id=USER_ID,
        group_id=group_id,
        title="Overdue task date-only reminder",
        due_date_value=past_date,
        reminder_date_value=past_date,
    )

    future_date = date.today() + timedelta(days=3)
    response = client.patch(
        f"/tasks/{task_id}",
        json={
            "title": "Overdue task date-only reminder",
            "group_id": group_id,
            "due_date": future_date.isoformat(),
            "recurrence": None,
        },
        headers=headers,
    )

    assert response.status_code == 200
    with connection_scope(client.app.state.settings.database_url) as connection:
        task_row = connection.execute(sa.select(tasks).where(tasks.c.id == task_id)).one()

    assert task_row.due_date == future_date
    assert task_row.reminder_date == future_date
    assert task_row.reminder_at is None


def test_update_task_overdue_with_explicitly_cleared_reminder(
    app: FastAPI,
    client: TestClient,
) -> None:
    headers = _authenticated_headers(app, client)
    group_id = _seed_group(client, user_id=USER_ID, name="Overdue Clear")
    past_date = date.today() - timedelta(days=2)
    past_reminder_at = datetime.combine(past_date, time(10, 0), tzinfo=UTC)
    task_id = _seed_task(
        client,
        user_id=USER_ID,
        group_id=group_id,
        title="Overdue task clear reminder",
        due_date_value=past_date,
        reminder_at_value=past_reminder_at,
    )

    future_date = date.today() + timedelta(days=3)
    response = client.patch(
        f"/tasks/{task_id}",
        json={
            "title": "Overdue task clear reminder",
            "group_id": group_id,
            "due_date": future_date.isoformat(),
            "reminder_at": None,
            "reminder_date": None,
            "recurrence": None,
        },
        headers=headers,
    )

    assert response.status_code == 200
    with connection_scope(client.app.state.settings.database_url) as connection:
        task_row = connection.execute(sa.select(tasks).where(tasks.c.id == task_id)).one()

    assert task_row.due_date == future_date
    assert task_row.reminder_at is None
    assert task_row.reminder_date is None


def test_update_task_overdue_with_explicit_future_reminder(
    app: FastAPI,
    client: TestClient,
) -> None:
    headers = _authenticated_headers(app, client)
    group_id = _seed_group(client, user_id=USER_ID, name="Overdue Custom")
    past_date = date.today() - timedelta(days=2)
    past_reminder_at = datetime.combine(past_date, time(10, 0), tzinfo=UTC)
    task_id = _seed_task(
        client,
        user_id=USER_ID,
        group_id=group_id,
        title="Overdue task custom reminder",
        due_date_value=past_date,
        reminder_at_value=past_reminder_at,
    )

    future_date = date.today() + timedelta(days=3)
    custom_reminder_at = datetime.combine(future_date, time(16, 0), tzinfo=UTC)
    response = client.patch(
        f"/tasks/{task_id}",
        json={
            "title": "Overdue task custom reminder",
            "group_id": group_id,
            "due_date": future_date.isoformat(),
            "reminder_at": custom_reminder_at.isoformat().replace("+00:00", "Z"),
            "recurrence": None,
        },
        headers=headers,
    )

    assert response.status_code == 200
    with connection_scope(client.app.state.settings.database_url) as connection:
        task_row = connection.execute(sa.select(tasks).where(tasks.c.id == task_id)).one()

    assert task_row.due_date == future_date
    assert task_row.reminder_at == custom_reminder_at.replace(tzinfo=None)


def test_update_task_overdue_preserves_explicit_date_only_reminder(
    app: FastAPI,
    client: TestClient,
) -> None:
    headers = _authenticated_headers(app, client)
    group_id = _seed_group(client, user_id=USER_ID, name="Overdue Date Switch")
    past_date = date.today() - timedelta(days=2)
    task_id = _seed_task(
        client,
        user_id=USER_ID,
        group_id=group_id,
        title="Switch reminder precision",
        due_date_value=past_date,
        reminder_at_value=datetime.combine(past_date, time(10, 0), tzinfo=UTC),
    )

    future_date = date.today() + timedelta(days=3)
    custom_reminder_date = future_date - timedelta(days=1)
    response = client.patch(
        f"/tasks/{task_id}",
        json={
            "title": "Switch reminder precision",
            "group_id": group_id,
            "due_date": future_date.isoformat(),
            "reminder_at": None,
            "reminder_date": custom_reminder_date.isoformat(),
            "recurrence": None,
        },
        headers=headers,
    )

    assert response.status_code == 200
    with connection_scope(client.app.state.settings.database_url) as connection:
        task_row = connection.execute(sa.select(tasks).where(tasks.c.id == task_id)).one()

    assert task_row.reminder_at is None
    assert task_row.reminder_date == custom_reminder_date



def test_update_task_preserves_description_when_patch_omits_field(
    app: FastAPI,
    client: TestClient,
) -> None:
    headers = _authenticated_headers(app, client)
    first_group_id = _seed_group(client, user_id=USER_ID, name="Inbox Mirror")
    second_group_id = _seed_group(client, user_id=USER_ID, name="Work")
    task_id = _seed_task(
        client,
        user_id=USER_ID,
        group_id=first_group_id,
        title="Review route contracts",
        description="Keep the existing description while editing other task fields.",
    )

    response = client.patch(
        f"/tasks/{task_id}",
        json={
            "title": "Review task route contracts",
            "group_id": second_group_id,
            "due_date": None,
            "reminder_at": None,
            "recurrence": None,
        },
        headers=headers,
    )

    assert response.status_code == 200
    assert (
        response.json()["description"]
        == "Keep the existing description while editing other task fields."
    )

    with connection_scope(client.app.state.settings.database_url) as connection:
        task_row = connection.execute(sa.select(tasks).where(tasks.c.id == task_id)).one()

    assert task_row.description == "Keep the existing description while editing other task fields."


def test_complete_reopen_delete_restore_manage_reminders(
    app: FastAPI,
    client: TestClient,
) -> None:
    headers = _authenticated_headers(app, client)
    group_id = _seed_group(client, user_id=USER_ID, name="Home")
    reminder_at_value = (datetime.now(UTC) + timedelta(days=1)).replace(microsecond=0)
    task_id = _seed_task(
        client,
        user_id=USER_ID,
        group_id=group_id,
        title="Buy groceries",
        due_date_value=date.today() + timedelta(days=1),
        reminder_at_value=reminder_at_value,
    )
    _seed_reminder(client, user_id=USER_ID, task_id=task_id, scheduled_for=reminder_at_value)

    complete_response = client.post(f"/tasks/{task_id}/complete", headers=headers)
    reopen_response = client.post(f"/tasks/{task_id}/reopen", headers=headers)
    delete_response = client.request("DELETE", f"/tasks/{task_id}", headers=headers)
    restore_response = client.post(f"/tasks/{task_id}/restore", headers=headers)

    assert complete_response.status_code == 200
    assert reopen_response.status_code == 200
    assert delete_response.status_code == 200
    assert restore_response.status_code == 200

    with connection_scope(client.app.state.settings.database_url) as connection:
        task_row = connection.execute(sa.select(tasks).where(tasks.c.id == task_id)).one()
        reminder_row = connection.execute(
            sa.select(reminders).where(reminders.c.task_id == task_id)
        ).one()

    assert task_row.status == "open"
    assert task_row.completed_at is None
    assert task_row.deleted_at is None
    assert reminder_row.status == "cancelled"


def test_complete_task_rejects_when_already_completed(app: FastAPI, client: TestClient) -> None:
    headers = _authenticated_headers(app, client)
    group_id = _seed_group(client, user_id=USER_ID, name="Already Completed")
    task_id = _seed_task(
        client,
        user_id=USER_ID,
        group_id=group_id,
        title="Done already",
        status="completed",
    )

    response = client.post(f"/tasks/{task_id}/complete", headers=headers)

    assert response.status_code == 409
    assert response.json()["error"]["code"] == "task_completion_conflict"


def test_complete_recurring_task_rejects_if_due_date_is_in_future(
    app: FastAPI,
    client: TestClient,
) -> None:
    headers = _authenticated_headers(app, client)
    group_id = _seed_group(client, user_id=USER_ID, name="Future Completion Guard")
    tomorrow = datetime.now(UTC).date() + timedelta(days=1)
    task_id = _seed_task(
        client,
        user_id=USER_ID,
        group_id=group_id,
        title="Future recurring",
        due_date_value=tomorrow,
        recurrence_frequency="daily",
        recurrence_interval=1,
        series_id=str(uuid.uuid4()),
    )

    response = client.post(f"/tasks/{task_id}/complete", headers=headers)

    assert response.status_code == 409
    assert response.json()["error"]["code"] == "task_completion_conflict"


def test_complete_task_creates_next_daily_occurrence_with_reset_subtasks(
    app: FastAPI,
    client: TestClient,
) -> None:
    headers = _authenticated_headers(app, client)
    group_id = _seed_group(client, user_id=USER_ID, name="Recurring")
    series_id = str(uuid.uuid4())
    today = datetime.now(UTC).date()
    reminder_at_value = datetime.combine(
        today, datetime.min.time(), tzinfo=UTC
    ) + timedelta(hours=9)
    task_id = _seed_task(
        client,
        user_id=USER_ID,
        group_id=group_id,
        title="Daily standup",
        due_date_value=today,
        reminder_at_value=reminder_at_value,
        reminder_offset_minutes=540,
        series_id=series_id,
        recurrence_frequency="daily",
        recurrence_interval=1,
    )

    with connection_scope(client.app.state.settings.database_url) as connection:
        connection.execute(
            subtasks.insert().values(
                id=str(uuid.uuid4()),
                task_id=task_id,
                user_id=USER_ID,
                title="Review blockers",
                is_completed=True,
                completed_at=datetime.now(UTC),
            )
        )
    _seed_reminder(client, user_id=USER_ID, task_id=task_id, scheduled_for=reminder_at_value)

    response = client.post(f"/tasks/{task_id}/complete", headers=headers)

    assert response.status_code == 200

    with connection_scope(client.app.state.settings.database_url) as connection:
        task_rows = connection.execute(
            sa.select(tasks)
            .where(tasks.c.series_id == series_id)
            .order_by(tasks.c.created_at.asc(), tasks.c.id.asc())
        ).fetchall()
        original_row = next(row for row in task_rows if str(row.id) == task_id)
        next_row = next(row for row in task_rows if str(row.id) != task_id)
        next_task_id = str(next_row.id)
        next_subtask_rows = connection.execute(
            sa.select(subtasks).where(subtasks.c.task_id == next_task_id)
        ).fetchall()
        reminder_rows = connection.execute(
            sa.select(reminders).where(reminders.c.task_id == next_task_id)
        ).fetchall()

    assert len(task_rows) == 2
    assert original_row.status == "completed"
    assert next_row.status == "open"
    assert next_row.due_date == today + timedelta(days=1)
    assert next_row.series_id == series_id
    assert next_row.needs_review is False
    assert next_row.reminder_at == (reminder_at_value + timedelta(days=1)).replace(tzinfo=None)
    assert len(next_subtask_rows) == 1
    assert next_subtask_rows[0].title == "Review blockers"
    assert next_subtask_rows[0].is_completed is False
    assert next_subtask_rows[0].completed_at is None
    assert reminder_rows == []


def test_complete_task_repairs_missing_series_id_and_generates_next_occurrence(
    app: FastAPI,
    client: TestClient,
) -> None:
    headers = _authenticated_headers(app, client)
    group_id = _seed_group(client, user_id=USER_ID, name="Legacy Recurring")
    today = datetime.now(UTC).date()
    task_id = _seed_task(
        client,
        user_id=USER_ID,
        group_id=group_id,
        title="Legacy recurring",
        due_date_value=today,
        recurrence_frequency="daily",
        recurrence_interval=1,
        series_id=None,
    )

    response = client.post(f"/tasks/{task_id}/complete", headers=headers)

    assert response.status_code == 200

    with connection_scope(client.app.state.settings.database_url) as connection:
        original_row = connection.execute(sa.select(tasks).where(tasks.c.id == task_id)).one()
        assert original_row.series_id is not None
        task_rows = connection.execute(
            sa.select(tasks)
            .where(tasks.c.series_id == original_row.series_id)
            .order_by(tasks.c.created_at.asc(), tasks.c.id.asc())
        ).fetchall()

    assert len(task_rows) == 2
    assert any(row.status == "open" and row.deleted_at is None for row in task_rows)


def test_delete_task_occurrence_creates_next_occurrence_from_due_date(
    app: FastAPI,
    client: TestClient,
) -> None:
    headers = _authenticated_headers(app, client)
    group_id = _seed_group(client, user_id=USER_ID, name="Delete Occurrence")
    series_id = str(uuid.uuid4())
    today = datetime.now(UTC).date()
    recurrence_weekday = (today.weekday() + 1) % 7
    reminder_at_value = datetime.combine(
        today, datetime.min.time(), tzinfo=UTC
    ) + timedelta(hours=23)
    task_id = _seed_task(
        client,
        user_id=USER_ID,
        group_id=group_id,
        title="Weekly planning",
        due_date_value=today,
        reminder_at_value=reminder_at_value,
        reminder_offset_minutes=1380,
        series_id=series_id,
        recurrence_frequency="weekly",
        recurrence_interval=1,
        recurrence_weekday=recurrence_weekday,
    )
    _seed_reminder(client, user_id=USER_ID, task_id=task_id, scheduled_for=reminder_at_value)

    response = client.request(
        "DELETE",
        f"/tasks/{task_id}?scope=occurrence",
        headers=headers,
    )

    assert response.status_code == 200

    with connection_scope(client.app.state.settings.database_url) as connection:
        task_rows = connection.execute(
            sa.select(tasks)
            .where(tasks.c.series_id == series_id)
            .order_by(tasks.c.created_at.asc(), tasks.c.id.asc())
        ).fetchall()
        original_row = next(row for row in task_rows if str(row.id) == task_id)
        next_row = next(row for row in task_rows if str(row.id) != task_id)
        original_reminder = connection.execute(
            sa.select(reminders).where(reminders.c.task_id == task_id)
        ).one()
        next_reminder = connection.execute(
            sa.select(reminders).where(reminders.c.task_id == next_row.id)
        ).fetchall()

    assert len(task_rows) == 2
    assert original_row.deleted_at is not None
    assert original_row.status == "open"
    assert next_row.status == "open"
    assert next_row.deleted_at is None
    assert next_row.due_date == today + timedelta(days=7)
    assert original_reminder.status == "cancelled"
    assert next_reminder == []


def test_delete_occurrence_repairs_missing_series_id_and_generates_next_occurrence(
    app: FastAPI,
    client: TestClient,
) -> None:
    headers = _authenticated_headers(app, client)
    group_id = _seed_group(client, user_id=USER_ID, name="Legacy Delete")
    today = datetime.now(UTC).date()
    task_id = _seed_task(
        client,
        user_id=USER_ID,
        group_id=group_id,
        title="Legacy delete recurring",
        due_date_value=today,
        recurrence_frequency="daily",
        recurrence_interval=1,
        series_id=None,
    )

    response = client.request(
        "DELETE",
        f"/tasks/{task_id}?scope=occurrence",
        headers=headers,
    )

    assert response.status_code == 200

    with connection_scope(client.app.state.settings.database_url) as connection:
        original_row = connection.execute(sa.select(tasks).where(tasks.c.id == task_id)).one()
        assert original_row.series_id is not None
        task_rows = connection.execute(
            sa.select(tasks)
            .where(tasks.c.series_id == original_row.series_id)
            .order_by(tasks.c.created_at.asc(), tasks.c.id.asc())
        ).fetchall()

    assert len(task_rows) == 2
    assert any(row.status == "open" and row.deleted_at is None for row in task_rows)


def test_delete_task_series_soft_deletes_open_occurrences_only(
    app: FastAPI,
    client: TestClient,
) -> None:
    headers = _authenticated_headers(app, client)
    group_id = _seed_group(client, user_id=USER_ID, name="Delete Series")
    series_id = str(uuid.uuid4())
    today = datetime.now(UTC).date()
    open_task_id = _seed_task(
        client,
        user_id=USER_ID,
        group_id=group_id,
        title="Series task",
        due_date_value=today,
        series_id=series_id,
        recurrence_frequency="daily",
        recurrence_interval=1,
    )
    second_open_task_id = _seed_task(
        client,
        user_id=USER_ID,
        group_id=group_id,
        title="Series task",
        due_date_value=today + timedelta(days=1),
        series_id=series_id,
        recurrence_frequency="daily",
        recurrence_interval=1,
    )
    completed_task_id = _seed_task(
        client,
        user_id=USER_ID,
        group_id=group_id,
        title="Series task",
        status="completed",
        due_date_value=today - timedelta(days=1),
        series_id=series_id,
        recurrence_frequency="daily",
        recurrence_interval=1,
    )

    first_reminder = datetime.now(UTC).replace(microsecond=0) + timedelta(hours=2)
    second_reminder = datetime.now(UTC).replace(microsecond=0) + timedelta(hours=3)
    _seed_reminder(client, user_id=USER_ID, task_id=open_task_id, scheduled_for=first_reminder)
    _seed_reminder(
        client, user_id=USER_ID, task_id=second_open_task_id, scheduled_for=second_reminder
    )

    response = client.request(
        "DELETE",
        f"/tasks/{open_task_id}?scope=series",
        headers=headers,
    )

    assert response.status_code == 200

    with connection_scope(client.app.state.settings.database_url) as connection:
        open_row = connection.execute(sa.select(tasks).where(tasks.c.id == open_task_id)).one()
        second_open_row = connection.execute(
            sa.select(tasks).where(tasks.c.id == second_open_task_id)
        ).one()
        completed_row = connection.execute(
            sa.select(tasks).where(tasks.c.id == completed_task_id)
        ).one()
        open_reminder = connection.execute(
            sa.select(reminders).where(reminders.c.task_id == open_task_id)
        ).one()
        second_open_reminder = connection.execute(
            sa.select(reminders).where(reminders.c.task_id == second_open_task_id)
        ).one()

    assert open_row.deleted_at is not None
    assert second_open_row.deleted_at is not None
    assert completed_row.deleted_at is None
    assert completed_row.status == "completed"
    assert open_reminder.status == "cancelled"
    assert second_open_reminder.status == "cancelled"


def test_delete_task_rejects_when_already_deleted(app: FastAPI, client: TestClient) -> None:
    headers = _authenticated_headers(app, client)
    group_id = _seed_group(client, user_id=USER_ID, name="Delete Guard")
    task_id = _seed_task(
        client,
        user_id=USER_ID,
        group_id=group_id,
        title="Deleted already",
        deleted_at_value=datetime.now(UTC),
    )

    response = client.request("DELETE", f"/tasks/{task_id}", headers=headers)

    assert response.status_code == 409
    assert response.json()["error"]["code"] == "task_delete_conflict"


def test_complete_task_monthly_recurrence_uses_new_occurrence_day_of_month(
    app: FastAPI,
    client: TestClient,
) -> None:
    headers = _authenticated_headers(app, client)
    group_id = _seed_group(client, user_id=USER_ID, name="Billing")
    series_id = str(uuid.uuid4())
    today = datetime.now(UTC).date()
    task_id = _seed_task(
        client,
        user_id=USER_ID,
        group_id=group_id,
        title="Close monthly books",
        due_date_value=today,
        series_id=series_id,
        recurrence_frequency="monthly",
        recurrence_interval=1,
        recurrence_day_of_month=today.day,
    )

    response = client.post(f"/tasks/{task_id}/complete", headers=headers)

    assert response.status_code == 200

    with connection_scope(client.app.state.settings.database_url) as connection:
        task_rows = connection.execute(
            sa.select(tasks)
            .where(tasks.c.series_id == series_id)
            .order_by(tasks.c.created_at.asc(), tasks.c.id.asc())
        ).fetchall()

    next_row = [row for row in task_rows if str(row.id) != task_id][0]
    assert len(task_rows) == 2
    assert next_row.status == "open"
    assert next_row.recurrence_frequency == "monthly"
    assert next_row.recurrence_day_of_month == next_row.due_date.day


def test_complete_task_skips_new_occurrence_when_series_already_has_open_task(
    app: FastAPI,
    client: TestClient,
) -> None:
    headers = _authenticated_headers(app, client)
    group_id = _seed_group(client, user_id=USER_ID, name="Series Guard")
    series_id = str(uuid.uuid4())
    today = datetime.now(UTC).date()
    task_id = _seed_task(
        client,
        user_id=USER_ID,
        group_id=group_id,
        title="Weekly review",
        due_date_value=today,
        series_id=series_id,
        recurrence_frequency="weekly",
        recurrence_interval=1,
        recurrence_weekday=((today.weekday() + 2) % 7),
    )
    _seed_task(
        client,
        user_id=USER_ID,
        group_id=group_id,
        title="Weekly review",
        due_date_value=today + timedelta(days=1),
        series_id=series_id,
        recurrence_frequency="weekly",
        recurrence_interval=1,
        recurrence_weekday=((today.weekday() + 2) % 7),
    )

    response = client.post(f"/tasks/{task_id}/complete", headers=headers)

    assert response.status_code == 200

    with connection_scope(client.app.state.settings.database_url) as connection:
        open_series_rows = connection.execute(
            sa.select(tasks).where(
                tasks.c.series_id == series_id,
                tasks.c.status == "open",
                tasks.c.deleted_at.is_(None),
            )
        ).fetchall()

    assert len(open_series_rows) == 1


def test_complete_task_clears_past_derived_inherited_reminder(
    app: FastAPI,
    client: TestClient,
) -> None:
    headers = _authenticated_headers(app, client)
    group_id = _seed_group(client, user_id=USER_ID, name="Past Reminder")
    series_id = str(uuid.uuid4())
    today = datetime.now(UTC).date()
    reminder_at_value = datetime.now(UTC).replace(microsecond=0) - timedelta(hours=1)
    task_id = _seed_task(
        client,
        user_id=USER_ID,
        group_id=group_id,
        title="Daily review",
        due_date_value=today,
        reminder_at_value=reminder_at_value,
        reminder_offset_minutes=-1500,
        series_id=series_id,
        recurrence_frequency="daily",
        recurrence_interval=1,
    )
    _seed_reminder(client, user_id=USER_ID, task_id=task_id, scheduled_for=reminder_at_value)

    response = client.post(f"/tasks/{task_id}/complete", headers=headers)

    assert response.status_code == 200

    with connection_scope(client.app.state.settings.database_url) as connection:
        next_row = connection.execute(
            sa.select(tasks).where(
                tasks.c.series_id == series_id,
                tasks.c.status == "open",
                tasks.c.deleted_at.is_(None),
            )
        ).one()
        next_reminders = connection.execute(
            sa.select(reminders).where(reminders.c.task_id == next_row.id)
        ).fetchall()

    assert next_row.reminder_at is None
    assert next_reminders == []


def test_reopen_recurring_task_reuses_generated_occurrence_as_undo_target(
    app: FastAPI,
    client: TestClient,
) -> None:
    headers = _authenticated_headers(app, client)
    group_id = _seed_group(client, user_id=USER_ID, name="Undo Series")
    series_id = str(uuid.uuid4())
    today = datetime.now(UTC).date()
    reminder_at_value = datetime.combine(
        today, datetime.min.time(), tzinfo=UTC
    ) + timedelta(hours=9)
    task_id = _seed_task(
        client,
        user_id=USER_ID,
        group_id=group_id,
        title="Daily stretch",
        due_date_value=today,
        reminder_at_value=reminder_at_value,
        reminder_offset_minutes=540,
        series_id=series_id,
        recurrence_frequency="daily",
        recurrence_interval=1,
    )
    _seed_reminder(client, user_id=USER_ID, task_id=task_id, scheduled_for=reminder_at_value)

    complete_response = client.post(f"/tasks/{task_id}/complete", headers=headers)
    reopen_response = client.post(f"/tasks/{task_id}/reopen", headers=headers)

    assert complete_response.status_code == 200
    assert reopen_response.status_code == 200

    with connection_scope(client.app.state.settings.database_url) as connection:
        task_rows = connection.execute(
            sa.select(tasks)
            .where(tasks.c.series_id == series_id)
            .order_by(tasks.c.created_at.asc(), tasks.c.id.asc())
        ).fetchall()
        generated_task = next(row for row in task_rows if str(row.id) != task_id)
        generated_reminder = connection.execute(
            sa.select(reminders).where(reminders.c.task_id == generated_task.id)
        ).fetchall()
        open_rows = [row for row in task_rows if row.status == "open" and row.deleted_at is None]

    assert len(open_rows) == 1
    assert str(open_rows[0].id) == task_id
    assert str(open_rows[0].series_id) == series_id
    assert open_rows[0].recurrence_frequency == "daily"
    assert generated_task.deleted_at is not None
    assert generated_reminder == []


def test_reopen_recurring_task_keeps_series_and_generates_single_next_on_recomplete(
    app: FastAPI,
    client: TestClient,
) -> None:
    headers = _authenticated_headers(app, client)
    group_id = _seed_group(client, user_id=USER_ID, name="Reopen Keep Series")
    series_id = str(uuid.uuid4())
    today = datetime.now(UTC).date()
    task_id = _seed_task(
        client,
        user_id=USER_ID,
        group_id=group_id,
        title="Daily mobility",
        due_date_value=today,
        series_id=series_id,
        recurrence_frequency="daily",
        recurrence_interval=1,
    )

    first_complete_response = client.post(f"/tasks/{task_id}/complete", headers=headers)
    reopen_response = client.post(f"/tasks/{task_id}/reopen", headers=headers)
    second_complete_response = client.post(f"/tasks/{task_id}/complete", headers=headers)

    assert first_complete_response.status_code == 200
    assert reopen_response.status_code == 200
    assert second_complete_response.status_code == 200

    with connection_scope(client.app.state.settings.database_url) as connection:
        task_rows = connection.execute(
            sa.select(tasks)
            .where(tasks.c.series_id == series_id)
            .order_by(tasks.c.created_at.asc(), tasks.c.id.asc())
        ).fetchall()
        open_rows = [row for row in task_rows if row.status == "open" and row.deleted_at is None]
        deleted_rows = [row for row in task_rows if row.deleted_at is not None]

    assert len(task_rows) == 3
    assert len(open_rows) == 1
    assert open_rows[0].due_date == today + timedelta(days=1)
    assert len(deleted_rows) == 1


def test_restore_deleted_recurring_task_reuses_generated_occurrence_as_undo_target(
    app: FastAPI,
    client: TestClient,
) -> None:
    headers = _authenticated_headers(app, client)
    group_id = _seed_group(client, user_id=USER_ID, name="Restore Series")
    series_id = str(uuid.uuid4())
    today = datetime.now(UTC).date()
    reminder_at_value = datetime.combine(
        today, datetime.min.time(), tzinfo=UTC
    ) + timedelta(hours=9)
    task_id = _seed_task(
        client,
        user_id=USER_ID,
        group_id=group_id,
        title="Daily cleanup",
        due_date_value=today,
        reminder_at_value=reminder_at_value,
        reminder_offset_minutes=540,
        series_id=series_id,
        recurrence_frequency="daily",
        recurrence_interval=1,
    )
    _seed_reminder(client, user_id=USER_ID, task_id=task_id, scheduled_for=reminder_at_value)

    delete_response = client.request(
        "DELETE",
        f"/tasks/{task_id}?scope=occurrence",
        headers=headers,
    )
    restore_response = client.post(f"/tasks/{task_id}/restore", headers=headers)

    assert delete_response.status_code == 200
    assert restore_response.status_code == 200

    with connection_scope(client.app.state.settings.database_url) as connection:
        task_rows = connection.execute(
            sa.select(tasks)
            .where(tasks.c.series_id == series_id)
            .order_by(tasks.c.created_at.asc(), tasks.c.id.asc())
        ).fetchall()
        generated_task = next(row for row in task_rows if str(row.id) != task_id)
        generated_reminder = connection.execute(
            sa.select(reminders).where(reminders.c.task_id == generated_task.id)
        ).fetchall()
        open_rows = [row for row in task_rows if row.status == "open" and row.deleted_at is None]

    assert len(open_rows) == 1
    assert str(open_rows[0].id) == task_id
    assert str(open_rows[0].series_id) == series_id
    assert open_rows[0].recurrence_frequency == "daily"
    assert generated_task.deleted_at is not None
    assert generated_reminder == []


def test_reopen_recurring_task_returns_single_non_recurring_instance_when_no_open_occurrence_exists(
    app: FastAPI,
    client: TestClient,
) -> None:
    headers = _authenticated_headers(app, client)
    group_id = _seed_group(client, user_id=USER_ID, name="Reopen Instance Only")
    series_id = str(uuid.uuid4())
    today = datetime.now(UTC).date()
    task_id = _seed_task(
        client,
        user_id=USER_ID,
        group_id=group_id,
        title="Weekly cleanup",
        status="completed",
        due_date_value=today,
        series_id=series_id,
        recurrence_frequency="weekly",
        recurrence_interval=1,
        recurrence_weekday=((today.weekday() + 1) % 7),
    )

    response = client.post(f"/tasks/{task_id}/reopen", headers=headers)

    assert response.status_code == 200

    with connection_scope(client.app.state.settings.database_url) as connection:
        task_row = connection.execute(sa.select(tasks).where(tasks.c.id == task_id)).one()

    assert task_row.status == "open"
    assert task_row.series_id is None
    assert task_row.recurrence_frequency is None


def test_restore_deleted_recurring_task_returns_single_instance(
    app: FastAPI,
    client: TestClient,
) -> None:
    headers = _authenticated_headers(app, client)
    group_id = _seed_group(client, user_id=USER_ID, name="Restore Instance Only")
    series_id = str(uuid.uuid4())
    today = datetime.now(UTC).date()
    task_id = _seed_task(
        client,
        user_id=USER_ID,
        group_id=group_id,
        title="Monthly cleanup",
        due_date_value=today,
        deleted_at_value=datetime.now(UTC),
        series_id=series_id,
        recurrence_frequency="monthly",
        recurrence_interval=1,
        recurrence_day_of_month=today.day,
    )

    response = client.post(f"/tasks/{task_id}/restore", headers=headers)

    assert response.status_code == 200

    with connection_scope(client.app.state.settings.database_url) as connection:
        task_row = connection.execute(sa.select(tasks).where(tasks.c.id == task_id)).one()

    assert task_row.status == "open"
    assert task_row.deleted_at is None
    assert task_row.series_id is None
    assert task_row.recurrence_frequency is None


def test_reopen_recurring_task_detaches_when_series_has_other_open_occurrence(
    app: FastAPI,
    client: TestClient,
) -> None:
    """When reopening a recurring task that has another open occurrence in the series,
    the task should be detached from the series (made non-recurring) so users can
    still access their accidentally-completed work."""
    headers = _authenticated_headers(app, client)
    group_id = _seed_group(client, user_id=USER_ID, name="Reopen Detach")
    series_id = str(uuid.uuid4())
    today = datetime.now(UTC).date()
    task_id = _seed_task(
        client,
        user_id=USER_ID,
        group_id=group_id,
        title="Weekly sync",
        due_date_value=today,
        series_id=series_id,
        recurrence_frequency="weekly",
        recurrence_interval=1,
        recurrence_weekday=((today.weekday() + 2) % 7),
    )

    with connection_scope(client.app.state.settings.database_url) as connection:
        connection.execute(
            tasks.update()
            .where(tasks.c.id == task_id)
            .values(
                status="completed",
                completed_at=datetime.now(UTC),
                updated_at=sa.text("CURRENT_TIMESTAMP"),
            )
        )
    # Create a manually adjusted open task in the same series
    _seed_task(
        client,
        user_id=USER_ID,
        group_id=group_id,
        title="Manually adjusted weekly sync",
        due_date_value=today + timedelta(days=14),
        series_id=series_id,
        recurrence_frequency="weekly",
        recurrence_interval=1,
        recurrence_weekday=((today.weekday() + 2) % 7),
    )

    reopen_response = client.post(f"/tasks/{task_id}/reopen", headers=headers)

    # Should succeed by detaching the task from the series
    assert reopen_response.status_code == 200
    task_data = reopen_response.json()
    assert task_data["status"] == "open"
    assert task_data["series_id"] is None
    assert task_data["recurrence_frequency"] is None


def test_restore_deleted_recurring_task_detaches_when_series_has_other_open_occurrence(
    app: FastAPI,
    client: TestClient,
) -> None:
    """When restoring a deleted recurring task that has another open occurrence in
    the series, the task should be detached from the series (made non-recurring)."""
    headers = _authenticated_headers(app, client)
    group_id = _seed_group(client, user_id=USER_ID, name="Restore Detach")
    series_id = str(uuid.uuid4())
    today = datetime.now(UTC).date()
    task_id = _seed_task(
        client,
        user_id=USER_ID,
        group_id=group_id,
        title="Weekly sync",
        due_date_value=today,
        deleted_at_value=datetime.now(UTC),
        series_id=series_id,
        recurrence_frequency="weekly",
        recurrence_interval=1,
        recurrence_weekday=((today.weekday() + 2) % 7),
    )
    # Create a manually adjusted open task in the same series
    _seed_task(
        client,
        user_id=USER_ID,
        group_id=group_id,
        title="Manually adjusted weekly sync",
        due_date_value=today + timedelta(days=14),
        series_id=series_id,
        recurrence_frequency="weekly",
        recurrence_interval=1,
        recurrence_weekday=((today.weekday() + 2) % 7),
    )

    restore_response = client.post(f"/tasks/{task_id}/restore", headers=headers)

    # Should succeed by detaching the task from the series
    assert restore_response.status_code == 200
    task_data = restore_response.json()
    assert task_data["status"] == "open"
    assert task_data["series_id"] is None
    assert task_data["recurrence_frequency"] is None


def test_subtask_crud_and_user_scoping(app: FastAPI, client: TestClient) -> None:
    headers = _authenticated_headers(app, client)
    group_id = _seed_group(client, user_id=USER_ID, name="Errands")
    task_id = _seed_task(client, user_id=USER_ID, group_id=group_id, title="Plan weekend")
    _seed_user(client, user_id=OTHER_USER_ID)
    other_group_id = _seed_group(client, user_id=OTHER_USER_ID, name="Other Group")
    other_task_id = _seed_task(
        client,
        user_id=OTHER_USER_ID,
        group_id=other_group_id,
        title="Other task",
    )

    create_response = client.post(
        f"/tasks/{task_id}/subtasks",
        json={"title": "Buy paint"},
        headers=headers,
    )
    subtask_id = create_response.json()["id"]

    update_response = client.patch(
        f"/tasks/{task_id}/subtasks/{subtask_id}",
        json={"title": "Buy blue paint", "is_completed": True},
        headers=headers,
    )
    forbidden_response = client.patch(
        f"/tasks/{other_task_id}/subtasks/{subtask_id}",
        json={"title": "Should fail"},
        headers=headers,
    )
    delete_response = client.request(
        "DELETE",
        f"/tasks/{task_id}/subtasks/{subtask_id}",
        headers=headers,
    )

    assert create_response.status_code == 201
    assert update_response.status_code == 200
    assert update_response.json()["is_completed"] is True
    assert forbidden_response.status_code == 404
    assert delete_response.status_code == 200

    with connection_scope(client.app.state.settings.database_url) as connection:
        subtask_rows = connection.execute(sa.select(subtasks)).fetchall()

    assert subtask_rows == []


def test_task_list_emits_server_timing_headers(app: FastAPI, client: TestClient) -> None:
    headers = _authenticated_headers(app, client)
    inbox_group_id = client.get("/auth/session").json()["inbox_group_id"]
    _seed_task(client, user_id=USER_ID, group_id=inbox_group_id, title="Timed task")

    response = client.get(f"/tasks?group_id={inbox_group_id}", headers=headers)

    assert response.status_code == 200
    server_timing = response.headers.get("Server-Timing")
    assert server_timing is not None
    assert "db.tasks.list" in server_timing
    assert "request.total" in server_timing


def test_all_tasks_list_includes_group_context_from_joined_query(
    app: FastAPI, client: TestClient
) -> None:
    headers = _authenticated_headers(app, client)
    inbox_group_id = client.get("/auth/session").json()["inbox_group_id"]
    work_group_id = _seed_group(client, user_id=USER_ID, name="Work")

    _seed_task(client, user_id=USER_ID, group_id=inbox_group_id, title="Inbox task")
    _seed_task(client, user_id=USER_ID, group_id=work_group_id, title="Work task")

    response = client.get("/tasks?status=open", headers=headers)

    assert response.status_code == 200
    payload = response.json()
    assert payload["has_more"] is False
    assert payload["next_cursor"] is None
    assert {item["title"]: item["group"]["name"] for item in payload["items"]} == {
        "Inbox task": "Inbox",
        "Work task": "Work",
    }
