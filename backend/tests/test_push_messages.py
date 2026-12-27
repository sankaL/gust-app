import json
from datetime import UTC, date, datetime, timedelta

import httpx
import pytest
from cryptography.fernet import Fernet
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ec
from pydantic import SecretStr

from app.db.engine import connection_scope
from app.db.repositories import (
    DigestTaskRecord,
    create_group,
    create_subtask,
    create_task,
    update_subtask,
    upsert_reminder,
    upsert_user,
)
from app.services import push_messages
from app.services.apple_push import ApplePush, save_installation
from app.services.digest_email import Section
from app.services.reminders import ReminderWorkerService, ResendReminderService

USER_ID = "44444444-4444-4444-4444-444444444444"
APNS_LIMIT_BYTES = 4096


def _digest_task(title: str, due: date | None = None, **values) -> DigestTaskRecord:
    return DigestTaskRecord(title, title, due, values.get("completed_at"), "Work", None, None, None)


@pytest.fixture()
def worker(app, monkeypatch):
    """A reminder worker whose Apple requests are captured instead of sent."""
    settings = app.state.settings
    key = ec.generate_private_key(ec.SECP256R1()).private_bytes(
        serialization.Encoding.PEM,
        serialization.PrivateFormat.PKCS8,
        serialization.NoEncryption(),
    )
    settings.gust_dev_mode = False
    settings.apns_private_key = SecretStr(key.decode())
    settings.apns_token_encryption_key = SecretStr(Fernet.generate_key().decode())
    settings.apns_team_id, settings.apns_key_id = "TESTTEAMID", "TESTKEY_ID"
    sent: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        sent.append(request)
        return httpx.Response(200, headers={"apns-id": "accepted"})

    original = ApplePush.__init__

    def init(self, settings, *, transport=None):
        original(self, settings, transport=httpx.MockTransport(handler))

    monkeypatch.setattr(ApplePush, "__init__", init)
    service = ReminderWorkerService(
        settings=settings, reminder_delivery_service=ResendReminderService(settings)
    )
    return service, settings, sent


def _connect(settings, *, details: bool) -> None:
    with connection_scope(settings.database_url) as connection:
        upsert_user(
            connection,
            user_id=USER_ID,
            email="user@example.com",
            display_name="Gust User",
            timezone="America/Toronto",
        )
        save_installation(
            connection,
            USER_ID,
            values={
                "token": ApplePush(settings).encrypt_token("a" * 64),
                "environment": "development",
                "task_alerts": True,
                "daily_alerts": True,
                "weekly_alerts": True,
                "show_task_title": details,
            },
        )


@pytest.mark.asyncio
@pytest.mark.parametrize("details", [True, False])
async def test_task_reminder_sends_details_only_when_allowed(worker, details):
    service, settings, sent = worker
    _connect(settings, details=details)
    now = datetime.now(UTC)
    with connection_scope(settings.database_url) as connection:
        group = create_group(connection, user_id=USER_ID, name="Health", description=None)
        task = create_task(
            connection,
            user_id=USER_ID,
            group_id=group.id,
            capture_id=None,
            title="Call the dentist",
            needs_review=False,
            description="Ask about the crown estimate.",
            reminder_at=now + timedelta(minutes=30),
            recurrence_frequency="weekly",
            recurrence_weekday=1,
        )
        first = create_subtask(
            connection, user_id=USER_ID, task_id=task.id, title="Find insurance card"
        )
        create_subtask(
            connection,
            user_id=USER_ID,
            task_id=task.id,
            title="Pick a date",
            created_at=now + timedelta(minutes=1),
        )
        update_subtask(
            connection,
            user_id=USER_ID,
            task_id=task.id,
            subtask_id=first.id,
            values={"is_completed": True},
        )
        upsert_reminder(connection, user_id=USER_ID, task_id=task.id, scheduled_for=now)

    result = await service.run_due_work(mode="task")

    assert result.sent == 1
    payload = json.loads(sent[0].content)
    alert = payload["aps"]["alert"]
    assert payload["task_id"] == task.id
    if details:
        assert alert["title"] == "Call the dentist"
        assert " at " in alert["subtitle"] and alert["subtitle"].endswith(" · Health")
        assert alert["body"].splitlines() == [
            "Ask about the crown estimate.",
            "",
            "Checklist · 1 of 2 done",
            "✓ Find insurance card",
            "○ Pick a date",
            "",
            "Repeats weekly on Monday",
        ]
    else:
        assert alert["title"] == "Task reminder"
        assert " at " in alert["body"]
        for private in ("dentist", "crown", "insurance", "Health"):
            assert private not in sent[0].content.decode()


@pytest.mark.asyncio
@pytest.mark.parametrize("details", [True, False])
async def test_daily_digest_names_tasks_only_when_allowed(worker, details):
    service, settings, sent = worker
    _connect(settings, details=details)
    now = datetime.now(UTC)
    period = service._resolve_period(mode="daily", now_utc=now)
    with connection_scope(settings.database_url) as connection:
        group = create_group(connection, user_id=USER_ID, name="Work", description=None)
        for title, due in (
            ("Send estimate", period.start_date),
            ("Renew passport", period.start_date - timedelta(days=1)),
        ):
            create_task(
                connection,
                user_id=USER_ID,
                group_id=group.id,
                capture_id=None,
                title=title,
                needs_review=False,
                due_date=due,
            )
    user = service._list_users_sync()[0]
    apple = ApplePush(settings)
    _, _, installation, sections = service._load_ios_digest_context_sync(
        "daily", period, user, now, True
    )
    outcome = await service._deliver_apple_digest(
        apple, installation, "daily", user, period, sections, now
    )
    assert outcome == "sent"

    alert = json.loads(sent[0].content)["aps"]["alert"]
    assert alert["title"] == "Daily brief"
    if details:
        assert alert["subtitle"] == "1 due today · 1 overdue"
        assert alert["body"].splitlines() == [
            "Due today",
            "• Send estimate (Work)",
            "",
            "Overdue",
            "• Renew passport (yesterday · Work)",
        ]
    else:
        assert alert == {"title": "Daily brief", "body": "1 due today · 1 overdue"}


@pytest.mark.asyncio
async def test_largest_messages_stay_within_the_apple_payload_limit(worker):
    service, settings, sent = worker
    _connect(settings, details=True)
    now = datetime.now(UTC)
    wide = '"👩‍👩‍👧‍👦"\n' * 20
    with connection_scope(settings.database_url) as connection:
        group = create_group(connection, user_id=USER_ID, name="界" * 80, description=None)
        task = create_task(
            connection,
            user_id=USER_ID,
            group_id=group.id,
            capture_id=None,
            title="🦷" * 200,
            needs_review=False,
            description=(wide * 20)[:2000],
            reminder_at=now + timedelta(minutes=30),
        )
        for _ in range(40):
            create_subtask(connection, user_id=USER_ID, task_id=task.id, title="界" * 200)
        upsert_reminder(connection, user_id=USER_ID, task_id=task.id, scheduled_for=now)

    assert (await service.run_due_work(mode="task")).sent == 1
    assert len(sent[0].content) <= APNS_LIMIT_BYTES
    assert json.loads(sent[0].content)["aps"]["alert"]["body"].endswith("…")


def test_long_digest_reports_how_many_tasks_are_hidden():
    today = date(2026, 12, 14)
    message = push_messages.digest(
        "weekly",
        [
            Section("Completed", [_digest_task(f"Done {n}") for n in range(13)]),
            Section("Still open this week", [_digest_task("Open", date(2026, 12, 15))]),
            Section("No date", [_digest_task("Someday")]),
        ],
        today=today,
        show_details=True,
    )
    assert message.subtitle == "13 completed · 1 still open this week"
    assert "+ 3 more" in message.body and "Done 10" not in message.body
    assert "• Open (tomorrow · Work)" in message.body
    assert "• Someday (Work)" in message.body


def test_task_without_extra_details_puts_its_timing_in_the_body(worker):
    _, settings, _ = worker
    _connect(settings, details=True)
    now = datetime(2026, 12, 14, 13, 0, tzinfo=UTC)
    with connection_scope(settings.database_url) as connection:
        group = create_group(connection, user_id=USER_ID, name="Home", description=None)
        task = create_task(
            connection,
            user_id=USER_ID,
            group_id=group.id,
            capture_id=None,
            title="Water plants",
            needs_review=False,
            due_date=date(2026, 12, 13),
            reminder_date=date(2026, 12, 14),
        )
    message = push_messages.task_reminder(
        task,
        group_name="Home",
        subtasks=[],
        now=now,
        timezone="America/Toronto",
        show_details=True,
    )
    assert message == push_messages.PushMessage("Water plants", "Was due yesterday · Home")
