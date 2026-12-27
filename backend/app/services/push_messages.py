"""Wording for iPhone alerts.

iOS shows the title, subtitle, and first few body lines in the banner and on the Lock Screen,
then the whole body when the alert is held. So the title and subtitle carry the short version,
and the body carries the details with the most useful lines first.
"""

from __future__ import annotations

import json
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime
from typing import Literal
from zoneinfo import ZoneInfo

from app.db.repositories import (
    DigestTaskRecord,
    ExtractedTaskRecord,
    SubtaskRecord,
    TaskRecord,
)
from app.services.digest_email import Section

# APNs rejects payloads over 4,096 bytes. These caps leave room for the envelope.
MAX_HEADING_CHARS = 120
MAX_BODY_BYTES = 2_800
MAX_DESCRIPTION_CHARS = 700
MAX_LINE_CHARS = 140
MAX_SECTION_TASKS = 10

_WEEKDAYS = ("Sunday", "Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday")


@dataclass(frozen=True)
class PushMessage:
    title: str
    body: str
    subtitle: str | None = None

    def alert(self) -> dict[str, str]:
        alert = {"title": self.title, "body": self.body}
        if self.subtitle:
            alert["subtitle"] = self.subtitle
        return alert


def _clip(value: str, limit: int) -> str:
    value = value.strip()
    return value if len(value) <= limit else value[: limit - 1].rstrip() + "…"


def _encoded_size(value: str) -> int:
    return len(json.dumps(value, ensure_ascii=False).encode())


def _fit(lines: Sequence[str]) -> str:
    """Join whole lines within the body budget, marking any that were left out."""
    body = "\n".join(lines).strip()
    if _encoded_size(body) <= MAX_BODY_BYTES:
        return body
    kept: list[str] = []
    for line in lines:
        if _encoded_size("\n".join([*kept, line, "…"])) > MAX_BODY_BYTES:
            break
        kept.append(line)
    return "\n".join([*kept, "…"]).strip()


def _day(value: date, today: date) -> str:
    days = (value - today).days
    if days in (-1, 0, 1):
        return ("yesterday", "today", "tomorrow")[days + 1]
    label = f"{value:%a, %b} {value.day}"
    return label if value.year == today.year else f"{label}, {value.year}"


def _clock(value: datetime) -> str:
    return f"{value.hour % 12 or 12}:{value:%M %p}"


def _count(number: int, noun: str) -> str:
    return f"{number} {noun}" if number == 1 else f"{number} {noun}s"


def _repeat(task: TaskRecord) -> str | None:
    if task.recurrence_frequency is None:
        return None
    if (task.recurrence_interval or 1) > 1:
        unit = {"daily": "days", "weekly": "weeks", "monthly": "months", "yearly": "years"}.get(
            task.recurrence_frequency
        )
        return f"Repeats every {task.recurrence_interval} {unit}" if unit else "Repeats"
    label = f"Repeats {task.recurrence_frequency}"
    if task.recurrence_frequency == "weekly" and task.recurrence_weekday is not None:
        return f"{label} on {_WEEKDAYS[task.recurrence_weekday]}"
    if task.recurrence_frequency == "monthly" and task.recurrence_day_of_month is not None:
        return f"{label} on day {task.recurrence_day_of_month}"
    return label


def _task_timing(task: TaskRecord, *, now: datetime, zone: ZoneInfo) -> str | None:
    today = now.astimezone(zone).date()
    due = None
    if task.due_date is not None:
        prefix = "Was due" if task.due_date < today else "Due"
        due = f"{prefix} {_day(task.due_date, today)}"
    if task.reminder_at is None:
        return due
    at = task.reminder_at
    at = (at.replace(tzinfo=UTC) if at.tzinfo is None else at).astimezone(zone)
    day = _day(at.date(), today)
    timing = f"{day[0].upper()}{day[1:]} at {_clock(at)}"
    return timing if due is None or task.due_date == at.date() else f"{timing} · {due}"


def task_reminder(
    task: TaskRecord,
    *,
    group_name: str | None,
    subtasks: Sequence[SubtaskRecord],
    now: datetime,
    timezone: str,
    show_details: bool,
) -> PushMessage:
    timing = _task_timing(task, now=now, zone=ZoneInfo(timezone))
    if not show_details:
        return PushMessage("Task reminder", timing or "You have a task reminder.")
    lines: list[str] = []
    if task.description and task.description.strip():
        lines += [_clip(task.description, MAX_DESCRIPTION_CHARS), ""]
    if subtasks:
        done = sum(subtask.is_completed for subtask in subtasks)
        lines.append(f"Checklist · {done} of {len(subtasks)} done")
        lines += [
            f"{'✓' if subtask.is_completed else '○'} {_clip(subtask.title, MAX_LINE_CHARS)}"
            for subtask in subtasks
        ]
        lines.append("")
    if repeat := _repeat(task):
        lines.append(repeat)
    title = _clip(task.title, MAX_HEADING_CHARS)
    summary = " · ".join(part for part in (timing, group_name) if part)
    body = _fit(lines)
    if not body:
        return PushMessage(title, summary or "Task reminder")
    return PushMessage(title, body, _clip(summary, MAX_HEADING_CHARS) or None)


def _digest_task_line(task: DigestTaskRecord, section: str, today: date) -> str:
    detail = task.group_name
    if section != "Due today" and task.completed_at is None and task.due_date is not None:
        detail = f"{_day(task.due_date, today)} · {detail}"
    return f"• {_clip(task.title, MAX_LINE_CHARS)} ({detail})"


def digest(
    mode: Literal["daily", "weekly"],
    sections: Sequence[Section],
    *,
    today: date,
    show_details: bool,
) -> PushMessage:
    title = "Daily brief" if mode == "daily" else "Weekly summary"
    # The undated list is capped by its query, so its length is not a real total.
    counts = [
        f"{len(section.tasks)} {section.title.lower()}"
        for section in sections
        if section.tasks and section.title != "No date"
    ]
    summary = " · ".join(counts) or "Nothing scheduled, but some tasks have no date"
    if not show_details:
        return PushMessage(title, summary)
    lines: list[str] = []
    for section in sections:
        if not section.tasks:
            continue
        lines.append(section.title)
        lines += [
            _digest_task_line(task, section.title, today)
            for task in section.tasks[:MAX_SECTION_TASKS]
        ]
        hidden = len(section.tasks) - MAX_SECTION_TASKS
        if hidden > 0:
            lines.append(f"+ {hidden} more")
        lines.append("")
    return PushMessage(title, _fit(lines), summary)


def capture_ready(
    proposals: Sequence[ExtractedTaskRecord],
    *,
    timezone: str,
    now: datetime,
    show_details: bool,
) -> PushMessage:
    if not proposals:
        return PushMessage("No tasks found", "Open Gust to check what was captured.")
    title = f"{_count(len(proposals), 'task')} ready to review"
    if not show_details:
        return PushMessage(title, "Open Gust to review and save.")
    today = now.astimezone(ZoneInfo(timezone)).date()
    lines = []
    for proposal in proposals[:MAX_SECTION_TASKS]:
        detail = [_day(proposal.due_date, today)] if proposal.due_date else []
        if proposal.group_name:
            detail.append(proposal.group_name)
        suffix = f" ({' · '.join(detail)})" if detail else ""
        lines.append(f"• {_clip(proposal.title, MAX_LINE_CHARS)}{suffix}")
    hidden = len(proposals) - MAX_SECTION_TASKS
    if hidden > 0:
        lines.append(f"+ {hidden} more")
    return PushMessage(title, _fit(lines))


TEST_MESSAGE = PushMessage(
    title="iPhone notifications are ready",
    subtitle="Hold this alert to see the long version",
    body=(
        "This is the short version. It shows the first few lines.\n"
        "\n"
        "Held alerts show everything:\n"
        "• Task notes\n"
        "• Checklist progress\n"
        "• How often a task repeats\n"
        "• Every task in your daily brief\n"
        "\n"
        "If you can read this line, the long version works."
    ),
)
