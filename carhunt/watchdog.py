"""Restart services that are running but not working, catch up missed jobs,
and tell the owner.

The .bat loops already handle a crashed process. This handles the quieter
failures:

* a service alive while its connection is dead (Telethon retries forever) --
  judged by heartbeat freshness, restarted;
* a scheduled JOB that has not succeeded for too long -- a trigger missed while
  paused, asleep or off -- started again with `schtasks /Run` (2026-11-02: a
  54-hour pause left the daily lane three days behind and nothing noticed);
* the owner hearing about it ONLY when this watchdog could not fix it
  (owner's rule, 2026-11-16: "monitored and dealt with by the system"). A
  restart or a catch-up that works is logged, not announced. One Telegram
  goes out when a service has stayed unhealthy through PERSISTENT_CYCLES
  restarts, or a job is still stale after GIVE_UP_AFTER catch-up attempts.

Every cycle also pings the dead-man checks (carhunt/deadman.py). Those are a
silent dashboard except `carhunt-alive`, which messages the owner when the PC
has been unreachable for 48 h while not paused (carhunt/hc.py holds that rule).

Usage:
    python -m carhunt.watchdog          # one check
    python -m carhunt.watchdog --loop   # keep checking every 5 minutes
"""
import argparse
import datetime
import json
import subprocess
import time

from . import deadman, health
from .config import DATA_DIR

LOG = DATA_DIR / "logs" / "watchdog.log"
STALE_AFTER = 300  # seconds without a heartbeat before we act

SERVICES = {
    "channel_monitor": "CarHunt Channel Monitor",
    "intake_bot": "CarHunt Intake Bot",
    "fb_service": "CarHunt Facebook Service",
}

# job stamp name -> (scheduled task, hours without a success before catch-up)
JOBS = {
    "daily_free_lane": ("CarHunt Daily Free Lane", 26),
    "raw_sweep": ("CarHunt Raw Sweep", 3),
    "photo_ocr": ("CarHunt Photo OCR", 6),
    "clarity": ("CarHunt Clarity Snapshot", 30),
    "gsc": ("CarHunt Search Console", 30),
    "backup": ("CarHunt Backup", 30),
}
CATCHUP_STATE = health.HEALTH_DIR / "catchup.json"
CATCHUP_RETRY_HOURS = 2
GIVE_UP_AFTER = 3          # failed catch-up attempts before the owner is told
PERSISTENT_CYCLES = 6      # consecutive unhealthy cycles (30 min) before the owner is told
LIGHT_PAUSE_REMIND_HOURS = 12

_unhealthy_streak: dict[str, int] = {}


def log(message: str) -> None:
    # print only: the launcher .bat redirects stdout to the log file, and
    # opening the same file here would fight it for the Windows lock
    stamp = datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    print(f"[{stamp}] {message}", flush=True)


def alert(text: str) -> None:
    try:
        from . import notify
        if not notify.send_telegram(text):
            log("alert NOT delivered (see notify log)")
    except Exception as e:
        log(f"could not send alert: {e}")


# Each service runs inside a .bat restart loop (scripts/run_*.bat) that relaunches python
# 60 s after it exits. The scheduled task only STARTS such a loop and returns at once.
LOOP_SCRIPTS = {
    "CarHunt Channel Monitor": "run_monitor.bat",
    "CarHunt Intake Bot": "run_intake_bot.bat",
    "CarHunt Facebook Service": "run_fb_service.bat",
}


# A hung PowerShell or schtasks must not hang the watchdog with it.
CMD_TIMEOUT = 60


def _run(cmd: list[str]):
    try:
        return subprocess.run(cmd, capture_output=True, text=True, timeout=CMD_TIMEOUT)
    except (subprocess.TimeoutExpired, OSError) as e:
        log(f"{cmd[0]} did not answer ({type(e).__name__})")
        return None


def loops_running(script: str) -> int:
    """How many cmd.exe restart loops for this script are alive. -1 when it cannot be told."""
    r = _run(
        ["powershell", "-NoProfile", "-Command",
         "(Get-CimInstance Win32_Process -Filter \"name='cmd.exe'\" | Where-Object "
         f"{{ $_.CommandLine -like '*{script}*' }} | Measure-Object).Count"])
    try:
        return int((r.stdout or "").strip()) if r else -1
    except ValueError:
        return -1


def kill_command(module: str) -> list[str]:
    """PowerShell that stops the service's own python process and nothing else.

    Until 2026-12-05 this matched ANY process whose command line mentioned the
    module name: the intake bot's and the Facebook service's own .bat loops
    (their file names contain it), an editor or a shell that happened to have the
    name on its command line, and the PowerShell running the filter. Only
    `python -m carhunt.<module>` is the service.
    """
    return ["powershell", "-NoProfile", "-Command",
            "Get-CimInstance Win32_Process | Where-Object { $_.Name -match "
            "'^pythonw?\\.exe$' -and $_.CommandLine -match "
            f"'-m\\s+carhunt\\.{module}(\\s|$)' "
            "} | ForEach-Object { Stop-Process -Id $_.ProcessId -Force "
            "-ErrorAction SilentlyContinue }"]


def restart(task_name: str, loops=None, run=None) -> None:
    """Kill the stuck python process; start the scheduled task only if no loop is alive.

    2026-12-05: this used to run `schtasks /Run` after every kill. The task starts a NEW
    .bat loop each time while the old loop is still alive and already restarting python, so
    a service that crashed on startup gained one more loop every watchdog cycle: 330 copies of
    run_monitor.bat in 28 hours, about 3.8 GB, every one of them crash-looping. Killing python
    is the restart; the surviving loop brings it back within 60 s.
    """
    module = {
        "CarHunt Channel Monitor": "telegram_monitor",
        "CarHunt Intake Bot": "intake_bot",
        "CarHunt Facebook Service": "fb_service",
    }[task_name]
    run = run or _run
    run(kill_command(module))
    alive = (loops or loops_running)(LOOP_SCRIPTS[task_name])
    if alive > 0:
        log(f"{task_name}: {alive} restart loop(s) alive, python killed; not starting another")
        return
    if alive < 0:
        # Not knowing is not zero. Starting a loop on a guess is how they stack,
        # and the count fails exactly when the PC is already out of memory.
        log(f"{task_name}: could not count restart loops; not starting one on a guess")
        return
    time.sleep(3)
    run(["schtasks", "/Run", "/TN", task_name])


def paused() -> bool:
    return (DATA_DIR / "PAUSED").exists()


def check_services() -> list[str]:
    """Restart unhealthy services; return their names."""
    unhealthy = []
    for name, task in SERVICES.items():
        # scripts/carhunt_control.ps1 pause [-Light]: a stopped service is
        # deliberate, not stuck — restarting it would undo the pause.
        if paused() or (name == "fb_service" and (DATA_DIR / "PAUSED_LIGHT").exists()):
            log(f"{name}: paused by the owner — left alone")
            continue
        age = health.age_seconds(name)
        if age is None:
            log(f"{name}: no heartbeat file yet — restarting")
        elif age > STALE_AFTER:
            log(f"{name}: last healthy {age / 60:.1f} min ago — restarting")
        else:
            log(f"{name}: healthy ({age:.0f}s ago)")
            continue
        restart(task)
        unhealthy.append(name)
    return unhealthy


def _load_state() -> dict:
    try:
        return json.loads(CATCHUP_STATE.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}


def _save_state(state: dict) -> None:
    try:
        CATCHUP_STATE.parent.mkdir(parents=True, exist_ok=True)
        CATCHUP_STATE.write_text(json.dumps(state), encoding="utf-8")
    except OSError:
        pass


def catch_up(now: float | None = None, run=None) -> list[str]:
    """Start any job whose last SUCCESS is older than its limit.

    A job that has never written a stamp is left alone (no evidence either
    way). A disabled task makes `schtasks /Run` fail, which is correct: paused
    means paused. One attempt per job per CATCHUP_RETRY_HOURS. Attempts are
    counted in the state file; given_up() reads the count.
    """
    if paused():
        return []
    now = time.time() if now is None else now
    run = run or (lambda task: getattr(_run(["schtasks", "/Run", "/TN", task]),
                                       "returncode", "timeout"))
    state = _load_state()
    started, dirty = [], False
    for job, (task, max_hours) in JOBS.items():
        age = health.job_age_seconds(job)
        if age is None or age < max_hours * 3600:
            # healthy again: forget the failed attempts
            for k in (f"_tries_{job}", f"_gave_up_{job}"):
                dirty = (state.pop(k, None) is not None) or dirty
            continue
        if now - state.get(job, 0) < CATCHUP_RETRY_HOURS * 3600:
            continue
        rc = run(task)
        state[job] = now
        state[f"_tries_{job}"] = state.get(f"_tries_{job}", 0) + 1
        log(f"catch-up: {job} last succeeded {age / 3600:.1f} h ago — "
            f"started {task!r} (schtasks exit {rc}, attempt {state[f'_tries_{job}']})")
        started.append(job)
    if started or dirty:
        _save_state(state)
    return started


def given_up() -> list[str]:
    """Jobs still stale after GIVE_UP_AFTER catch-ups, reported ONCE each.

    The count passes the limit only when a further attempt was needed, so a
    third attempt that works is never reported. Catch-up keeps retrying.
    """
    state = _load_state()
    out = [job for job in JOBS
           if state.get(f"_tries_{job}", 0) > GIVE_UP_AFTER and not state.get(f"_gave_up_{job}")]
    if out:
        state.update({f"_gave_up_{job}": True for job in out})
        _save_state(state)
    return out


def remind_light_pause(now: float | None = None) -> bool:
    """A light pause stops collection and scoring but not this watchdog, so a
    forgotten one is invisible from outside. Remind every 12 hours."""
    flag = DATA_DIR / "PAUSED_LIGHT"
    if not flag.exists():
        return False
    now = time.time() if now is None else now
    hours = (now - flag.stat().st_mtime) / 3600
    state = _load_state()
    if hours < LIGHT_PAUSE_REMIND_HOURS or now - state.get("_light_reminded", 0) < 12 * 3600:
        return False
    alert(f"⏸ Car Hunt has been in LIGHT pause for {hours:.0f} h: Facebook collection and "
          f"scoring are stopped. Resume with the 'CarHunt Resume' desktop shortcut.")
    state["_light_reminded"] = now
    _save_state(state)
    return True


def check_once(alerts: bool = True) -> list[str]:
    """One watchdog cycle. Returns the services found unhealthy."""
    global _unhealthy_streak
    if paused():
        log("paused (data/PAUSED) — nothing checked")
        return []
    deadman.ping("carhunt-alive")
    unhealthy = check_services()
    # A restart that works is not news: network outages restart the Telegram
    # services for half an hour and clear by themselves (2026-11-05). The
    # owner hears once, when a service has stayed unhealthy through
    # PERSISTENT_CYCLES restarts in a row.
    _unhealthy_streak = {s: _unhealthy_streak.get(s, 0) + 1 for s in unhealthy}
    stuck = sorted(s for s, n in _unhealthy_streak.items() if n == PERSISTENT_CYCLES)
    if stuck and alerts:
        alert("⚠️ CarHunt: still unhealthy after " + str(PERSISTENT_CYCLES)
              + " restarts, needs a look: " + ", ".join(stuck))
    # a service still unhealthy after a restart is broken, not hiccuping
    persistent = sorted(s for s, n in _unhealthy_streak.items() if n >= 2)
    if persistent:
        deadman.ping("services", False, "unhealthy after restart: " + ", ".join(persistent))
    elif not unhealthy:
        deadman.ping("services")
    catch_up()
    lost = given_up()
    if lost and alerts:
        alert("⚠️ CarHunt: " + ", ".join(lost) + " still has no successful run after "
              + str(GIVE_UP_AFTER) + " catch-up attempts, needs a look (data\\logs).")
    remind_light_pause()
    return unhealthy


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--loop", action="store_true")
    parser.add_argument("--interval", type=int, default=300)
    args = parser.parse_args()
    if not args.loop:
        check_once()
        return
    while True:
        try:
            check_once()
        except Exception as e:
            log(f"watchdog error: {e}")
        time.sleep(args.interval)


if __name__ == "__main__":
    main()
