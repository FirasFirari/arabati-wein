"""The lead ledger and its one follow-up (carhunt/leadlog.py).

What these pin:

* a lead with no outcome is owed ONE follow-up after seven days, and never a
  second one;
* an answer without an outcome restarts the seven days;
* fourteen silent days after the follow-up end the lead as `no_reply`;
* `recovered` closes the watch for the verifier;
* the operator is reminded once per lead, with no contact in the message;
* the follow-up draft keeps the owner's standing rules.

Synthetic numbers only: this file is public.
"""
import datetime
import json

import pytest

from carhunt import leadlog
from carhunt import watches as watchlib

T0 = datetime.datetime(2026, 12, 1, 9, 0)


def day(n):
    return T0 + datetime.timedelta(days=n)


@pytest.fixture()
def env(tmp_path, monkeypatch):
    monkeypatch.setattr(leadlog, "LOG_JSON", tmp_path / "lead_log.json")
    monkeypatch.setattr(watchlib, "CLOSED_JSON", tmp_path / "watch_closed.json")
    monkeypatch.setattr(watchlib, "WATCHES_JSON", tmp_path / "watches.json")
    monkeypatch.setattr(watchlib, "WATCHES_CSV", tmp_path / "watches.csv")
    return tmp_path


def test_a_lead_is_due_after_seven_days_not_before(env):
    leadlog.record_sent("731942", "strong", at=T0)
    assert leadlog.due(now=day(6)) == []
    assert [e["identifier"] for e in leadlog.due(now=day(7))] == ["731942"]


def test_there_is_exactly_one_follow_up(env):
    leadlog.record_sent("731942", at=T0)
    leadlog.record_follow_up("731942", at=day(7))
    assert leadlog.due(now=day(30)) == []
    with pytest.raises(ValueError):
        leadlog.record_follow_up("731942", at=day(9))


def test_an_answer_without_an_outcome_restarts_the_clock(env):
    leadlog.record_sent("731942", at=T0)
    e = leadlog.record_reply("731942", "contacting the publisher", at=day(5))
    assert e["status"] == "in_progress"
    assert leadlog.due(now=day(8)) == []
    assert len(leadlog.due(now=day(12))) == 1


def test_an_outcome_ends_the_follow_ups(env):
    leadlog.record_sent("731942", at=T0)
    leadlog.record_outcome("731942", "not_theirs", note="a pickup, theirs is a saloon", at=day(2))
    assert leadlog.due(now=day(30)) == []


def test_silence_after_the_follow_up_becomes_no_reply(env):
    leadlog.record_sent("731942", at=T0)
    leadlog.record_follow_up("731942", at=day(7))
    assert leadlog.expire(now=day(20)) == []
    assert [e["status"] for e in leadlog.expire(now=day(21))] == ["no_reply"]
    assert leadlog.stats()["by_status"] == {"no_reply": 1}


def test_an_answer_to_the_follow_up_keeps_the_lead_open(env):
    leadlog.record_sent("731942", at=T0)
    leadlog.record_follow_up("731942", at=day(7))
    leadlog.record_reply("731942", "they did not answer the phone", at=day(8))
    assert leadlog.expire(now=day(40)) == []


def test_a_late_answer_reopens_a_no_reply_lead(env):
    leadlog.record_sent("731942", at=T0)
    leadlog.record_follow_up("731942", at=day(7))
    leadlog.expire(now=day(21))
    assert leadlog.record_reply("731942", "found it", at=day(25))["status"] == "in_progress"


def test_recovered_closes_the_watch_once(env):
    leadlog.record_sent("731942", "strong", at=T0)
    leadlog.record_outcome("731942", "recovered", paid="yes", at=day(3))
    leadlog.record_outcome("731942", "recovered", paid="yes", at=day(4))
    closed = json.loads(watchlib.CLOSED_JSON.read_text(encoding="utf-8"))
    assert [(r["identifier"], r["status"]) for r in closed] == [("731942", "recovered")]
    assert watchlib.load_closed()["731942"]["date"] == "2026-12-04"


def test_two_leads_for_one_number_are_told_apart(env):
    a = leadlog.record_sent("731942", "weak", source="list A", at=T0)
    leadlog.record_outcome("731942", "not_theirs", at=day(1))
    b = leadlog.record_sent("731942", "strong", source="list B", at=day(2))
    with pytest.raises(LookupError, match="--id"):          # two leads: the entry must be named
        leadlog.record_reply("731942", at=day(3))
    assert leadlog.record_reply("731942", entry_id=b["id"], at=day(3))["id"] == b["id"]
    assert leadlog.record_reply("731942", entry_id=a["id"], at=day(3))["id"] == a["id"]


def test_a_retried_recovery_never_lands_on_the_other_lead(env, monkeypatch):
    a = leadlog.record_sent("731942", source="list A", at=T0)
    b = leadlog.record_sent("731942", source="list B", at=day(1))
    with pytest.raises(LookupError, match="--id"):
        leadlog.record_outcome("731942", "recovered", at=day(2))
    real = leadlog._close_watch
    monkeypatch.setattr(leadlog, "_close_watch", lambda *x: (_ for _ in ()).throw(OSError("disk")))
    with pytest.raises(OSError):
        leadlog.record_outcome("731942", "recovered", entry_id=b["id"], at=day(2))
    monkeypatch.setattr(leadlog, "_close_watch", real)
    leadlog.record_outcome("731942", "recovered", entry_id=b["id"], at=day(3))
    by_id = {e["id"]: e["status"] for e in leadlog.load()}
    assert by_id == {a["id"]: "awaiting", b["id"]: "recovered"}


def test_an_unknown_number_is_an_error_not_a_new_entry(env):
    with pytest.raises(LookupError):
        leadlog.record_reply("000000")
    assert leadlog.load() == []


def test_a_damaged_ledger_is_never_overwritten(env):
    leadlog.LOG_JSON.write_text("{not json", encoding="utf-8")
    with pytest.raises(ValueError):
        leadlog.record_sent("731942")
    assert leadlog.LOG_JSON.read_text(encoding="utf-8") == "{not json"


def test_the_operator_is_reminded_once_and_sees_no_contact(env):
    watchlib.WATCHES_JSON.write_text(json.dumps(
        [{"identifier": "731942", "contact": "0912345678", "created_at": "2026-11-01"}]),
        encoding="utf-8")
    leadlog.record_sent("731942", "strong", at=T0)
    sent = []
    res = leadlog.remind(now=day(8), send=lambda t: sent.append(t) or True)
    assert res["reminded"] == 1 and "731942" in sent[0] and "0912345678" not in sent[0]
    assert leadlog.remind(now=day(9), send=lambda t: sent.append(t) or True)["reminded"] == 0
    assert len(sent) == 1


def test_a_reminder_that_was_not_delivered_is_tried_again(env):
    leadlog.record_sent("731942", at=T0)
    assert leadlog.remind(now=day(8), send=lambda t: False)["reminded"] == 0
    assert leadlog.remind(now=day(9), send=lambda t: True)["reminded"] == 1


def test_the_follow_up_draft_keeps_the_standing_rules(env):
    e = leadlog.record_sent("731942", "strong", at=T0)
    text = leadlog.compose_follow_up(e, now=day(7))
    assert "731942" in text and "لا تدفع" in text and "مجانية" in text
    assert "الشرطة" not in text
    assert text.splitlines()[-1] == leadlog.AI_LINE          # WhatsApp: the AI line closes it
    mail = leadlog.record_sent("118204", channel="email", at=T0)
    assert leadlog.AI_LINE not in leadlog.compose_follow_up(mail, now=day(7))


def test_the_funnel_counts_what_is_known(env):
    leadlog.record_sent("731942", "strong", at=T0)
    leadlog.record_sent("118204", "weak", at=T0)
    leadlog.record_sent("220815", "weak", at=T0)
    leadlog.record_outcome("731942", "recovered", paid="yes", at=day(4))
    leadlog.record_outcome("118204", "not_theirs", at=day(1))
    s = leadlog.stats()
    assert (s["leads"], s["outcome_known"], s["recovered"], s["open"]) == (3, 2, 1, 1)
    assert s["paid"]["yes"] == 1 and s["by_strength"]["strong"] == {"leads": 1, "recovered": 1}


# ------------------------------------------- the independent audit, 2026-12-17 --
def test_a_follow_up_recorded_while_the_reminder_was_being_sent_is_kept(env):
    leadlog.record_sent("731942", "strong", at=T0)

    def send(text):
        leadlog.record_follow_up("731942", at=day(8))       # a person, meanwhile
        return True
    leadlog.remind(now=day(8), send=send)
    e, = leadlog.load()
    assert e["follow_up_sent_at"] and e["reminded_at"]
    with pytest.raises(ValueError):
        leadlog.record_follow_up("731942", at=day(9))


def test_an_id_that_belongs_to_another_number_changes_nothing(env):
    leadlog.record_sent("731942", at=T0)
    two = leadlog.record_sent("118204", at=T0)
    with pytest.raises(LookupError):
        leadlog.record_outcome("731942", "recovered", entry_id=two["id"], at=day(1))
    assert [e["status"] for e in leadlog.load()] == ["awaiting", "awaiting"]
    assert not watchlib.CLOSED_JSON.exists()


def test_every_due_lead_is_named_before_it_is_marked_as_told(env):
    for i in range(31):
        leadlog.record_sent(str(700000 + i), at=T0)
    sent = []
    res = leadlog.remind(now=day(8), send=lambda text: sent.append(text) or True)
    assert res["reminded"] == 31 and len(sent) == 2
    assert all(str(700000 + i) in "".join(sent) for i in range(31))
    assert all(e["reminded_at"] for e in leadlog.load())


def test_a_batch_that_was_not_delivered_is_not_marked(env):
    for i in range(31):
        leadlog.record_sent(str(700000 + i), at=T0)
    calls = []
    res = leadlog.remind(now=day(8), send=lambda text: calls.append(text) or len(calls) == 1)
    assert res["reminded"] == 30
    left = [e["identifier"] for e in leadlog.load() if not e["reminded_at"]]
    assert len(left) == 1 and left[0] not in calls[0]


def test_a_damaged_closed_list_is_never_overwritten_and_nothing_is_recorded(env):
    leadlog.record_sent("731942", at=T0)
    watchlib.CLOSED_JSON.write_text("{damaged", encoding="utf-8")
    with pytest.raises(ValueError):
        leadlog.record_outcome("731942", "recovered", at=day(1))
    assert watchlib.CLOSED_JSON.read_text(encoding="utf-8") == "{damaged"
    assert leadlog.load()[0]["status"] == "awaiting"


def test_times_with_an_offset_are_converted_not_stripped(env):
    utc = datetime.timezone.utc
    aware = datetime.datetime(2026, 12, 1, 9, 0, tzinfo=utc)
    assert leadlog._parse(aware.isoformat()) == aware.astimezone().replace(tzinfo=None)
    leadlog.record_sent("731942", at=aware)
    assert leadlog.due(now=aware + datetime.timedelta(days=8))          # an aware clock does not crash
    assert not leadlog.due(now=aware + datetime.timedelta(days=6))
    assert "731942" in leadlog.compose_follow_up(leadlog.load()[0], aware + datetime.timedelta(days=8))


def test_two_leads_in_one_second_the_later_entry_is_the_newest(env):
    leadlog.record_sent("731942", source="A", at=T0)
    leadlog.record_sent("731942", source="B", at=T0)
    assert leadlog.find(leadlog.load(), "731942")["source"] == "B"


def test_the_lock_is_the_operating_systems_and_nobody_removes_anothers(env):
    from carhunt import fsutil
    leadlog.record_sent("731942", at=T0)
    with fsutil.locked(leadlog.LOG_JSON):
        with pytest.raises(TimeoutError):                   # held: a second taker waits, then gives up
            with fsutil.locked(leadlog.LOG_JSON, timeout=0.2):
                pass
        with pytest.raises(TimeoutError):                   # however old the lock file looks
            import os
            lock = leadlog.LOG_JSON.with_name(leadlog.LOG_JSON.name + ".lock")
            os.utime(lock, (0, 0))
            with fsutil.locked(leadlog.LOG_JSON, timeout=0.2):
                pass
    with fsutil.locked(leadlog.LOG_JSON, timeout=0.2):      # released: free again
        pass
    with pytest.raises(RuntimeError):                       # an error inside releases it too
        with fsutil.locked(leadlog.LOG_JSON):
            raise RuntimeError("boom")
    leadlog.record_sent("118204", at=T0)
    assert len(leadlog.load()) == 2


def test_a_lock_held_by_another_process_is_respected_and_freed_when_it_dies(env):
    import subprocess
    import sys
    import time
    code = ("import sys, time; sys.path.insert(0, sys.argv[2]); from carhunt import fsutil\n"
            "with fsutil.locked(sys.argv[1]):\n    print('held', flush=True); time.sleep(60)")
    import pathlib
    root = str(pathlib.Path(leadlog.__file__).resolve().parents[1])
    child = subprocess.Popen([sys.executable, "-c", code, str(leadlog.LOG_JSON), root],
                             stdout=subprocess.PIPE, text=True)
    try:
        assert child.stdout.readline().strip() == "held"
        with pytest.raises(TimeoutError):
            from carhunt import fsutil
            with fsutil.locked(leadlog.LOG_JSON, timeout=0.3):
                pass
    finally:
        child.kill()
        child.wait()
    time.sleep(0.2)
    leadlog.record_sent("731942", at=T0)                    # the dead holder's lock is gone with it
    assert len(leadlog.load()) == 1


def test_a_recovery_whose_watch_was_not_closed_is_finished_by_saying_it_again(env, monkeypatch):
    leadlog.record_sent("731942", at=T0)
    real = leadlog._close_watch
    monkeypatch.setattr(leadlog, "_close_watch", lambda *a: (_ for _ in ()).throw(OSError("disk")))
    with pytest.raises(OSError):
        leadlog.record_outcome("731942", "recovered", paid="no", at=day(2))
    monkeypatch.setattr(leadlog, "_close_watch", real)
    leadlog.record_outcome("731942", "recovered", at=day(3))
    e, = leadlog.load()
    assert e["status"] == "recovered" and e["status_at"].startswith("2026-12-03")
    assert [ev["kind"] for ev in e["events"]].count("outcome: recovered") == 1
    assert "731942" in watchlib.load_closed()


def test_a_batch_that_raises_does_not_forget_the_ones_already_delivered(env):
    for i in range(31):
        leadlog.record_sent(str(700000 + i), at=T0)
    calls = []

    def send(text):
        calls.append(text)
        if len(calls) == 2:
            raise OSError("network")
        return True
    with pytest.raises(OSError):
        leadlog.remind(now=day(8), send=send)
    assert sum(1 for e in leadlog.load() if e["reminded_at"]) == 30
    again = []
    leadlog.remind(now=day(8), send=lambda text: again.append(text) or True)
    assert len(again) == 1 and again[0].count("·") >= 3 and "700000" not in again[0]
