from __future__ import annotations

import json

from app.ops import run_reminders as run_reminders_mod
from app.services.reminders import ReminderRunSummary


def test_run_reminders_cli_executes_mode_and_disposes_engines(monkeypatch, capsys) -> None:
    calls: list[str] = []
    disposed: list[bool] = []

    class _FakeWorker:
        def __init__(self, *, settings, reminder_delivery_service, pushover_service) -> None:
            del settings, reminder_delivery_service, pushover_service

        async def run_due_work(self, *, mode: str) -> ReminderRunSummary:
            calls.append(mode)
            return ReminderRunSummary(mode=mode, attempted=1, sent=1)  # type: ignore[arg-type]

    monkeypatch.setattr(
        run_reminders_mod, "get_settings", lambda: type("S", (), {"log_level": "INFO"})()
    )
    monkeypatch.setattr(run_reminders_mod, "configure_logging", lambda level: None)
    monkeypatch.setattr(run_reminders_mod, "ReminderWorkerService", _FakeWorker)
    monkeypatch.setattr(run_reminders_mod, "ResendReminderService", lambda s: object())
    monkeypatch.setattr(run_reminders_mod, "PushoverService", lambda s: object())
    monkeypatch.setattr(run_reminders_mod, "dispose_all_engines", lambda: disposed.append(True))

    rc = run_reminders_mod.main(["--mode", "task"])
    assert rc == 0
    assert calls == ["task"]
    assert disposed == [True]
    payload = json.loads(capsys.readouterr().out.strip())
    assert payload["mode"] == "task"
    assert payload["sent"] == 1
