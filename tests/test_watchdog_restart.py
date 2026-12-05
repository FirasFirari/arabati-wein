"""The watchdog must never stack restart loops (2026-12-05: 330 copies of run_monitor.bat)."""
from carhunt import watchdog


def _calls():
    made = []
    return made, (lambda cmd: made.append(cmd))


def test_restart_kills_python_but_starts_no_new_loop_when_one_is_alive(monkeypatch):
    monkeypatch.setattr(watchdog, "log", lambda m: None)
    monkeypatch.setattr(watchdog.time, "sleep", lambda s: None)
    made, run = _calls()
    watchdog.restart("CarHunt Channel Monitor", loops=lambda script: 1, run=run)
    assert len(made) == 1 and made[0][0] == "powershell"
    assert "telegram_monitor" in made[0][-1]
    assert not any(c[0] == "schtasks" for c in made)


def test_restart_starts_the_task_when_no_loop_is_alive(monkeypatch):
    monkeypatch.setattr(watchdog, "log", lambda m: None)
    monkeypatch.setattr(watchdog.time, "sleep", lambda s: None)
    made, run = _calls()
    seen = []
    watchdog.restart("CarHunt Intake Bot", loops=lambda script: seen.append(script) or 0, run=run)
    assert seen == ["run_intake_bot.bat"]
    assert made[-1] == ["schtasks", "/Run", "/TN", "CarHunt Intake Bot"]


def test_every_restartable_task_has_a_loop_script():
    for task in ("CarHunt Channel Monitor", "CarHunt Intake Bot", "CarHunt Facebook Service"):
        assert watchdog.LOOP_SCRIPTS[task].endswith(".bat")
