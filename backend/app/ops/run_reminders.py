"""Run due Gust reminders directly against the database without waking the web API."""

from __future__ import annotations

import argparse
import asyncio
import json
import sys

from app.core.logging import configure_logging
from app.core.settings import Settings, get_settings
from app.db.engine import dispose_all_engines
from app.services.pushover import PushoverService
from app.services.reminders import (
    DigestMode,
    ReminderRunSummary,
    ReminderWorkerService,
    ResendReminderService,
)


def run_reminders(settings: Settings, *, mode: DigestMode) -> ReminderRunSummary:
    service = ReminderWorkerService(
        settings=settings,
        reminder_delivery_service=ResendReminderService(settings),
        pushover_service=PushoverService(settings),
    )
    try:
        return asyncio.run(service.run_due_work(mode=mode))
    finally:
        dispose_all_engines()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument(
        "--mode",
        choices=("task", "daily", "weekly"),
        default="task",
        help="Reminder batch mode to execute.",
    )
    args = parser.parse_args(argv)

    settings = get_settings()
    configure_logging(settings.log_level)
    summary = run_reminders(settings, mode=args.mode)
    print(json.dumps(summary.to_dict(), sort_keys=True))
    return 0


if __name__ == "__main__":
    sys.exit(main())
