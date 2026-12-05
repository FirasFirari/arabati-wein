"""Regressions for the audit of 2026-12-05.

Each block pins one defect that was live:

* the watchdog started a restart loop when it could not COUNT the loops, and its
  kill filter matched anything that mentioned the service's name;
* the launchers had no single-instance guard (330 stacked loops that day);
* a heartbeat or state file could be read half-written, and read as "nothing";
* a watch that gave chassis AND plate in one field lost its chassis;
* the target scan missed a number holding an invisible mark or written in groups;
* the hourly sweep marked a hit seen BEFORE it was queued for verification;
* the verifier saved its memory once, at the end, so a killed run sent its lead
  cards again.

Synthetic numbers and text only: this file is public.
"""
import json
import pathlib
import re
import sys

import pytest
import yaml

import raw_sweep
from carhunt import db, fsutil, health, verify, watchdog
from carhunt import watches as watchlib
from carhunt.prefilter import identifier_hit
from conftest import FIXTURES, ROOT

CAR = yaml.safe_load((FIXTURES / "config.test.yaml").read_text(encoding="utf-8"))["car"]


# ------------------------------------------------------------------ watchdog --
def _quiet(monkeypatch):
    monkeypatch.setattr(watchdog, "log", lambda m: None)
    monkeypatch.setattr(watchdog.time, "sleep", lambda s: None)


@pytest.mark.parametrize("task", sorted(watchdog.LOOP_SCRIPTS))
def test_an_unknown_loop_count_starts_no_loop(monkeypatch, task):
    _quiet(monkeypatch)
    made = []
    watchdog.restart(task, loops=lambda script: -1, run=made.append)
    assert not any(c[0] == "schtasks" for c in made)


def test_loop_count_is_unknown_when_powershell_fails_or_hangs(monkeypatch):
    _quiet(monkeypatch)
    monkeypatch.setattr(watchdog, "_run", lambda cmd: None)
    assert watchdog.loops_running("run_monitor.bat") == -1

    def hang(cmd, **kw):
        assert kw.get("timeout"), "every watchdog subprocess needs a timeout"
        raise watchdog.subprocess.TimeoutExpired(cmd, kw["timeout"])
    monkeypatch.undo()
    _quiet(monkeypatch)
    monkeypatch.setattr(watchdog.subprocess, "run", hang)
    assert watchdog.loops_running("run_monitor.bat") == -1


def _filters(module):
    """The two regexes of the kill command, as PowerShell applies them."""
    name, cmdline = re.findall(r"-match '([^']+)'", watchdog.kill_command(module)[-1])
    return re.compile(name, re.I), re.compile(cmdline, re.I)


@pytest.mark.parametrize("module, bat", [("telegram_monitor", "run_monitor.bat"),
                                         ("intake_bot", "run_intake_bot.bat"),
                                         ("fb_service", "run_fb_service.bat")])
def test_the_kill_filter_takes_the_service_python_and_nothing_else(module, bat):
    name, cmdline = _filters(module)
    hit = lambda exe, line: bool(name.search(exe) and cmdline.search(line))
    assert hit("python.exe", f"python  -m carhunt.{module} ")
    assert hit("pythonw.exe", f"C:\\Python314\\pythonw.exe -m carhunt.{module} --per-cycle 3")
    kill_line = watchdog.kill_command(module)[-1]
    for exe, line in [
            ("cmd.exe", f'C:\\WINDOWS\\system32\\cmd.exe /c ""C:\\x\\scripts\\{bat}" "'),
            ("powershell.exe", "powershell -NoProfile -Command " + kill_line),
            ("notepad.exe", f"notepad data\\logs\\{module}.log"),
            ("bash.exe", f"bash -c 'grep -n restart carhunt/{module}.py'"),
            ("python.exe", f"python -m pytest tests/test_{module}.py"),
            ("python.exe", f"python -m carhunt.{module}_other"),
            ("python.exe", "python -m carhunt.watchdog --loop")]:
        assert not hit(exe, line), (exe, line)


# ----------------------------------------------------------------- launchers --
LAUNCHERS = sorted((ROOT / "scripts").glob("run_*.bat"))


def test_every_launcher_is_single_instance():
    assert len(LAUNCHERS) == 5
    locks = set()
    for bat in LAUNCHERS:
        raw = bat.read_bytes()
        # cmd.exe mis-finds labels in LF-only files once they pass 512 bytes
        assert b"\n" not in raw.replace(b"\r\n", b""), f"{bat.name} must be CRLF"
        lines = raw.decode("utf-8").split("\r\n")
        guard = [i for i, l in enumerate(lines) if re.match(r'2>nul \( 9>"data\\locks\\\w+\.lock" call "%~f0" locked \)', l)]
        assert len(guard) == 1, bat.name
        g = guard[0]
        assert lines[g - 1] == 'if "%~1"=="locked" goto loop', bat.name
        assert lines[g + 1] == "exit /b" and lines[g + 2] == ":loop", bat.name
        assert lines.index(":loop") == g + 2, f"{bat.name}: nothing may start before the lock"
        assert not any(l.lstrip().startswith("python") for l in lines[:g]), bat.name
        locks.add(re.search(r"locks\\(\w+)\.lock", lines[g]).group(1))
    assert len(locks) == 5, "each service needs its own lock file"


def test_every_watched_loop_script_exists():
    for script in watchdog.LOOP_SCRIPTS.values():
        assert (ROOT / "scripts" / script).exists()


# -------------------------------------------------------------- atomic files --
def test_atomic_write_never_leaves_a_half_file(tmp_path, monkeypatch):
    target = tmp_path / "state.json"
    fsutil.write_text_atomic(target, '{"a": 1}')
    real = pathlib.Path.write_text

    def dies_midway(self, text, *a, **kw):
        real(self, text[: len(text) // 2], *a, **kw)
        raise OSError("killed")
    monkeypatch.setattr(pathlib.Path, "write_text", dies_midway)
    with pytest.raises(OSError):
        fsutil.write_text_atomic(target, '{"a": 2, "b": "' + "x" * 200 + '"}')
    monkeypatch.undo()
    assert json.loads(target.read_text(encoding="utf-8")) == {"a": 1}


def test_heartbeat_is_written_atomically(tmp_path, monkeypatch):
    monkeypatch.setattr(health, "HEALTH_DIR", tmp_path)
    health.beat("svc", "ok")
    assert health.age_seconds("svc") < 5
    calls = []
    monkeypatch.setattr(health, "write_text_atomic", lambda p, t: calls.append(p))
    health.beat("svc")
    assert calls == [tmp_path / "svc.json"]


# ------------------------------------------------- chassis + plate in a watch --
VIN = "KMHCT41BAFU731942"


@pytest.mark.parametrize("identifier, chassis", [
    (f"شاصي {VIN} لوحة 1/12345خ", VIN),
    ("رقم الشاسي 731942 رقم اللوحه 9999", "731942"),
    ("731942 - اللوحة: 12345 خ9", "731942"),
    (f"12345 خ 1 / {VIN}", VIN),
])
def test_a_watch_with_chassis_and_plate_keeps_its_chassis(identifier, chassis):
    qn, runs = watchlib.readings(identifier)
    assert qn == chassis
    assert watchlib.match_reason(qn, runs, VIN, "") in ("exact chassis", "chassis suffix 731942")
    assert watchlib.match_reason(qn, runs, "", "12345") or "9999" in runs


@pytest.mark.parametrize("identifier", ["41019 خ 9", "خ١١٢٣٤٥", "لوحة 12345", "31305 خ1",
                                         "218 / ج ك 9", "40141خ4", "اللوحة 12345 خ 9"])
def test_a_plain_plate_still_has_no_chassis_reading(identifier):
    assert watchlib.readings(identifier)[0] == ""          # the "410199" passport bug


# ------------------------------------------------------------- target scan --
@pytest.mark.parametrize("label, text", [
    ("LRM inside", "شاسي " + CAR["vin"][-7:-3] + "\u200e" + CAR["vin"][-3:]),
    ("RLM inside", "شاسي " + CAR["vin"][-8:-2] + "\u200f" + CAR["vin"][-2:]),
    ("zero-width joiner", CAR["vin"][-6:-3] + "\u200d" + CAR["vin"][-3:]),
    ("fullwidth digits", CAR["vin"][-7:].translate(str.maketrans("0123456789", "０１２３４５６７８９"))),
    ("one space", "شاسي " + CAR["vin"][-7:-4] + " " + CAR["vin"][-4:]),
    ("dash", CAR["vin"][-8:-4] + "-" + CAR["vin"][-4:]),
    ("three groups", CAR["vin"][-8:-6] + " " + CAR["vin"][-6:-3] + " " + CAR["vin"][-3:]),
    ("VIN in two groups", CAR["vin"][:8] + " " + CAR["vin"][8:]),
])
def test_target_number_is_found_however_it_is_broken_up(label, text):
    assert identifier_hit(text, CAR), label


@pytest.mark.parametrize("label, text", [
    ("two list lines", CAR["vin"][-7:-4] + "\n" + CAR["vin"][-4:]),
    ("slash between entries", CAR["vin"][-7:-4] + " / " + CAR["vin"][-4:]),
    ("two spaces (columns)", CAR["vin"][-7:-4] + "  " + CAR["vin"][-4:]),
    ("word in between", CAR["vin"][-7:-4] + " سيارة " + CAR["vin"][-4:]),
])
def test_separate_numbers_are_not_joined_into_the_target(label, text):
    assert identifier_hit(text, CAR) is None, label


# ------------------------------------------------- sweep: queue, then remember --
IDENT = "731942"
LIST_A = "قائمة موجودات رقم 5\nتوسان 118204\nاكسنت مضلع 731942\nكليك 220815\n"


@pytest.fixture()
def env(tmp_path, monkeypatch, test_config):
    monkeypatch.setattr(db, "DB_PATH", tmp_path / "carhunt.db")
    monkeypatch.setattr(db, "LOCK_LOG", tmp_path / "locks.log")
    monkeypatch.setattr(db, "GATE_LOG", tmp_path / "gate.log")
    monkeypatch.setattr(db, "_CFG", test_config)
    for name in ("QUEUE", "LOG", "VERDICTS", "LEADS", "LOCK", "TARGET_QUEUE"):
        monkeypatch.setattr(verify, name, tmp_path / f"verify_{name.lower()}")
    monkeypatch.setattr(watchlib, "REVIEWED_JSON", tmp_path / "watch_reviewed.json")
    monkeypatch.setattr(watchlib, "CLOSED_JSON", tmp_path / "watch_closed.json")
    monkeypatch.setattr(watchlib, "RAW_HITS_JSON", tmp_path / "raw_watch_hits.json")
    monkeypatch.setattr(verify, "_cfg", lambda: {"model": "test", "timeout_s": 5,
                                                 "max_groups_per_run": 12, "min_confidence": 0.6})
    out = {"telegram": [], "cards": []}
    monkeypatch.setattr(verify.notify, "send_telegram", lambda text: out["telegram"].append(text) or True)
    monkeypatch.setattr(verify.notify, "notify_watch_hit",
                        lambda watch, hit, conn, **kw: out["cards"].append(hit["post_id"]) or {})
    db.init()
    return tmp_path, out


def post(n, text):
    return db.add_post("telegram:@x", f"tg:@x:{n}", f"https://t.me/x/{n}", text, [])


@pytest.fixture()
def sweep(env, monkeypatch, test_config):
    tmp, out = env
    for name in ("STATE", "SEEN", "NEW_REPORT", "LOG"):
        monkeypatch.setattr(raw_sweep, name, tmp / f"sweep_{name.lower()}")
    monkeypatch.setattr(raw_sweep, "PAUSE_FLAG", tmp / "PAUSED")
    monkeypatch.setattr(raw_sweep, "load_config", lambda: test_config)
    monkeypatch.setattr(raw_sweep, "toast", lambda *a: None)
    monkeypatch.setattr(raw_sweep.watchlib, "load_watches",
                        lambda: [{"identifier": IDENT, "note": "", "contact": "", "created_at": ""}])
    monkeypatch.setattr(sys, "argv", ["raw_sweep.py", "--no-verify"])
    return tmp, out


def test_a_hit_that_could_not_be_queued_is_found_again(sweep, monkeypatch):
    tmp, _ = sweep
    pid = post(1, LIST_A)
    real = verify.enqueue

    def broken(pairs):
        raise OSError("queue file locked")
    monkeypatch.setattr(verify, "enqueue", broken)
    with pytest.raises(SystemExit) as stop:
        raw_sweep.main()
    assert stop.value.code == 1                             # the job must not report success
    assert not raw_sweep.SEEN.exists() and not raw_sweep.STATE.exists()

    monkeypatch.setattr(verify, "enqueue", real)
    raw_sweep.main()
    assert [(i["identifier"], i["post_id"]) for i in verify.load_queue()] == [(IDENT, pid)]
    assert [IDENT, pid] in json.loads(raw_sweep.SEEN.read_text(encoding="utf-8"))

    raw_sweep.main()                                        # and it is queued once only
    assert len(verify.load_queue()) == 1


# -------------------------------------------- verifier: state saved per group --
def test_a_run_killed_after_a_lead_card_does_not_send_it_twice(env):
    _, out = env
    other = "118204"
    a = post(1, LIST_A)
    verify.enqueue([(IDENT, {"post_id": a, "why": "raw text: exact chassis", "kind": "found list"}),
                    (other, {"post_id": a, "why": "raw text: exact chassis", "kind": "found list"})])
    watches = [{"identifier": IDENT, "note": "", "contact": ""},
               {"identifier": other, "note": "", "contact": ""}]
    asked = []

    class Killed(BaseException):                            # the scheduler's time limit
        pass

    def ask(ev, cfg):
        asked.append(1)
        if len(asked) == 2:
            raise Killed()
        return {"verdict": "possible sighting", "confidence": 0.9, "reason": "test", "model": "test"}

    con = db.connect()
    try:
        with pytest.raises(Killed):
            verify.run(con, watches, ask=ask)
        assert len(out["cards"]) == 1
        assert len(verify.load_queue()) == 1                # the judged group has left the queue
        assert len(verify.load_leads()) == 1                # and its lead is remembered on disk
        verify._release_lock()                              # the killed process cannot
        verify.run(con, watches, ask=lambda ev, cfg: {"verdict": "possible sighting", "confidence": 0.9,
                                                      "reason": "test", "model": "test"})
    finally:
        con.close()
    assert len(out["cards"]) == 2                          # one per watch, never a repeat
    assert verify.load_queue() == []


def test_target_lead_queued_during_a_target_run_is_not_lost(env):
    verify.enqueue_target([{"post_id": 1, "why": "chassis", "source": "text/OCR"}])

    def ask(ev, photos, cfg):
        verify.enqueue_target([{"post_id": 2, "why": "chassis", "source": "text/OCR"}])
        raise RuntimeError("call failed")                   # post 1 stays for a retry
    con = db.connect()
    try:
        verify.run_target(con, car=CAR, ask=ask)
    finally:
        con.close()
    assert sorted(i["post_id"] for i in verify._load(verify.TARGET_QUEUE)) == [1, 2]
