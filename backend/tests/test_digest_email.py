import re
from datetime import UTC, date, datetime, timedelta

import pytest
import sqlalchemy as sa

from app.db.engine import connection_scope
from app.db.repositories import DigestTaskRecord, create_group, create_task, upsert_user
from app.db.schema import digest_dispatches, tasks
from app.services.digest_email import _DARK_RULES, Section, group_tone, render
from app.services.reminders import (
    ReminderDeliveryError,
    ReminderSendResult,
    ReminderWorkerService,
)

USER_ID = "55555555-5555-5555-5555-555555555555"
SUNDAY = date(2026, 12, 27)


def _task(title: str, due: date | None = None, done: datetime | None = None) -> DigestTaskRecord:
    return DigestTaskRecord(title, title, due, done, "Work", None, None, None)


def _daily(due=(), overdue=(), undated=(), highlights=()):
    return render(
        mode="daily",
        start=SUNDAY,
        end=SUNDAY,
        today=SUNDAY,
        sections=[
            Section("Due today", list(due)),
            Section("Overdue", list(overdue)),
            Section("No date", list(undated)),
        ],
        highlights=list(highlights),
    )


def _weekly(completed=(), still_open=(), start=date(2026, 12, 21)):
    end = start + timedelta(days=6)
    return render(
        mode="weekly",
        start=start,
        end=end,
        today=end,
        sections=[
            Section("Completed", list(completed)),
            Section("Still open this week", list(still_open)),
        ],
        highlights=[],
    )


def _headline(markup: str) -> str:
    heading = re.search(r"<h1[^>]*>(.*?)</h1>", markup).group(1)
    return re.sub(r"<[^>]+>", " ", heading).replace("  ", " ").strip()


def test_daily_email_leads_with_counts_and_readable_dates():
    subject, text, markup = _daily(
        due=[_task("Call dentist", SUNDAY), _task("Send report", SUNDAY)],
        overdue=[
            _task("Return books", date(2026, 12, 26)),
            _task("Renew insurance", date(2026, 12, 23)),
            _task("File taxes", date(2025, 11, 3)),
        ],
        undated=[_task(f"Someday {number}") for number in range(5)],
    )

    assert subject == "Gust · Daily brief · Sunday, Dec 27"
    assert _headline(markup) == "2 due today, 3 overdue"
    lines = text.splitlines()
    assert lines[:4] == ["Gust · Daily brief", "Sunday, December 27", "", "2 due today, 3 overdue"]
    # The section heading already says "Due today", so the row does not repeat it.
    assert "- Call dentist · Work" in lines
    assert "- Return books · Work · Due yesterday" in lines
    assert "- Renew insurance · Work · Due Wed, Dec 23" in lines
    assert "- File taxes · Work · Due Mon, Nov 3, 2025" in lines
    # The undated query stops at five, so five is not presented as the total.
    assert "No date (Newest 5)" in lines and "Newest 5" in markup
    assert not re.search(r"\d{4}-\d{2}-\d{2}", subject + text + markup)


@pytest.mark.parametrize(
    ("email", "headline"),
    [
        (_daily(undated=[_task("Someday")]), "Nothing due today"),
        (_daily(overdue=[_task("Late", date(2026, 12, 1))]), "Nothing due today, 1 overdue"),
        (_weekly(still_open=[_task("Open", SUNDAY)]), "1 still open"),
        (_weekly(completed=[_task("Done", None, datetime(2026, 12, 22, 18))]), "1 done"),
    ],
)
def test_headline_covers_quiet_days_and_partial_weeks(email, headline):
    _, text, markup = email
    assert _headline(markup) == headline
    assert text.splitlines()[3] == headline


def test_weekly_email_counts_completions_by_eastern_day():
    subject, text, markup = _weekly(
        completed=[
            # 02:00 UTC on Tuesday is still Monday evening in Eastern time.
            _task("Late Monday", None, datetime(2026, 12, 22, 2, tzinfo=UTC)),
            _task("Monday", None, datetime(2026, 12, 21, 15, tzinfo=UTC)),
            _task("Thursday", None, datetime(2026, 12, 24, 15, tzinfo=UTC)),
        ],
        still_open=[_task("Overdue", date(2026, 12, 23)), _task("Due now", SUNDAY)],
    )

    assert subject == "Gust · This week so far · Dec 21 to 27"
    assert _headline(markup) == "3 done, 2 still open"
    strip = re.findall(r'>(\w{3})</div><div class="day-(on|off)"[^>]*>(\d+)</div>', markup)
    assert strip == [
        ("Mon", "on", "2"),
        ("Tue", "off", "0"),
        ("Wed", "off", "0"),
        ("Thu", "on", "1"),
        ("Fri", "off", "0"),
        ("Sat", "off", "0"),
        ("Sun", "off", "0"),
    ]
    assert "- Late Monday · Work · Monday" in text
    assert "- Overdue · Work · Due Wed, Dec 23" in text
    assert "- Due now · Work · Due today" in text


def test_weekly_date_range_names_both_months():
    subject, text, _ = _weekly(still_open=[_task("Open", SUNDAY)], start=date(2026, 12, 28))
    assert subject.endswith("Dec 28 to Jan 3")
    assert "December 28 to January 3" in text


def test_highlights_show_status_but_never_repeat_the_whole_list():
    late, due = _task("Late", date(2026, 12, 23)), _task("Due", SUNDAY)
    _, text, markup = _daily(due=[due], overdue=[late], undated=[_task("Any")], highlights=[late])
    assert "Highlights\n- Late (Overdue)\n" in text and ">Highlights</h2>" in markup

    _, text, markup = _daily(due=[due], overdue=[late], highlights=[late, due])
    assert "Highlights" not in text and "Highlights" not in markup


def test_markup_survives_gmail_and_has_a_dark_color_for_every_class():
    emails = [
        _daily(
            due=[_task("Due", SUNDAY)],
            overdue=[_task("Late", date(2026, 12, 1))],
            undated=[_task("Any")],
            highlights=[_task("Late", date(2026, 12, 1))],
        ),
        _weekly(
            completed=[_task("Done", None, datetime(2026, 12, 22, 18, tzinfo=UTC))],
            still_open=[_task("Open", SUNDAY)],
        ),
    ]
    for _, _, markup in emails:
        # Gmail strips SVG and negative margins, and drops rules it cannot parse.
        assert not re.search(r"<(svg|img|a)\b|margin[^;\"]*:-|rgb\(\d+ ", markup)
        assert set(re.findall(r'class="([^"]+)"', markup)) <= set(_DARK_RULES)


@pytest.mark.parametrize(
    ("name", "tone"),
    # Computed with groupTone in frontend/src/components/ui/chipStyles.ts.
    [
        ("Work", "rose"),
        ("Home", "green"),
        ("Travel", "amber"),
        ("Family", "blue"),
        ("Café", "rose"),
        ("🏡 Home", "green"),
        ("INBOX", "neutral"),
        ("", "neutral"),
    ],
)
def test_group_colors_match_the_app(name, tone):
    assert group_tone(name) == tone


class _Resend:
    """Fails once with a retryable error, then accepts."""

    def __init__(self) -> None:
        self.requests: list[dict[str, str]] = []

    def ensure_configured(self) -> None:
        return None

    async def send_digest(self, **request: str) -> ReminderSendResult:
        self.requests.append(request)
        if len(self.requests) == 1:
            raise ReminderDeliveryError(error_code="digest_provider_retryable", retryable=True)
        return ReminderSendResult(provider_message_id="accepted")


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("mode", "subject", "headline"),
    [
        ("daily", "Gust · Daily brief · Sunday, Dec 27", "1 due today, 1 overdue"),
        ("weekly", "Gust · This week so far · Dec 21 to 27", "1 done, 2 still open"),
    ],
)
async def test_scheduled_digest_sends_the_new_email_and_retries_the_same_one(
    app, mode, subject, headline
):
    settings = app.state.settings
    with connection_scope(settings.database_url) as connection:
        upsert_user(
            connection,
            user_id=USER_ID,
            email="user@example.com",
            display_name="User",
            timezone="America/New_York",
        )
        group = create_group(connection, user_id=USER_ID, name="Work", description=None)
        created = [
            create_task(
                connection,
                user_id=USER_ID,
                group_id=group.id,
                capture_id=None,
                title=title,
                needs_review=False,
                due_date=due,
            )
            for title, due in (
                ("Send estimate", SUNDAY),
                ("Renew passport", date(2026, 12, 23)),
                ("Book flights", None),
            )
        ]
        connection.execute(
            tasks.update()
            .where(tasks.c.id == created[2].id)
            .values(status="completed", completed_at=datetime(2026, 12, 22, 18, tzinfo=UTC))
        )
    resend = _Resend()
    worker = ReminderWorkerService(settings=settings, reminder_delivery_service=resend)
    now = datetime(2026, 12, 27, 14, 5, tzinfo=UTC)

    assert (await worker._run_scheduled_digest(mode, now))["failed"] == 1
    assert (await worker._run_scheduled_digest(mode, now + timedelta(minutes=5)))["sent"] == 1
    assert (await worker._run_scheduled_digest(mode, now + timedelta(minutes=10)))["sent"] == 0

    first, second = resend.requests
    assert first == second
    assert first["to_email"] == "user@example.com" and first["subject"] == subject
    assert headline in first["text_body"] and _headline(first["html_body"]) == headline
    with connection_scope(settings.database_url) as connection:
        dispatch = connection.execute(sa.select(digest_dispatches)).one()
    assert (dispatch.status, dispatch.retry_payload) == ("sent", None)
