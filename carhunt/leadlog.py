"""What happened after a lead was sent: the ledger, and the one follow-up.

Until 2026-12-17 a lead left this system the moment it was sent. Whether the
registrant reached the list's publisher, whether the car was theirs, whether
anybody asked them for money: known only when they happened to write back, and
then only in a session's notes. Two recoveries were learned that way. Nothing
could say how many leads end in a car, or where the others stop.

`data/lead_log.json` holds one entry per lead GIVEN TO A PERSON (a registrant
on WhatsApp or email, or an owner answered under their own post, see
carhunt/lostfound.py). It is written by hand-run commands, because a lead is
sent by a human or by a Claude session with the owner's go-ahead, never by a
scheduled job:

    python -m carhunt.leadlog sent 731942 --strength strong --post 190656 --source "list name"
    python -m carhunt.leadlog reply 731942 --note "contacting the publisher"
    python -m carhunt.leadlog outcome 731942 recovered --paid yes --note "..."
    python -m carhunt.leadlog due          # who is owed the follow-up, with the draft
    python -m carhunt.leadlog followed 731942
    python -m carhunt.leadlog stats

The follow-up rule (owner, 2026-12-17: "do 3"):
  * FOLLOW_UP_DAYS after the lead, or after the registrant's last word if they
    answered without an outcome, ONE follow-up is due. `due` prints the draft;
    a person sends it.
  * There is never a second one. GIVE_UP_DAYS after the follow-up with no
    answer, the entry becomes `no_reply`: an honest end, not a silence.
  * `recovered` also writes the watch into `data/watch_closed.json`, so the
    verifier stops reading hits for a car that is home.

The scheduled part (`remind`, run by the daily lane) only tells the OPERATOR,
once per lead, that a follow-up is due. It sends nothing to a registrant.
"""
from __future__ import annotations

import contextlib
import datetime
import json
import sys

from . import watches as watchlib
from .config import DATA_DIR
from .fsutil import locked, read_json, write_text_atomic

LOG_JSON = DATA_DIR / "lead_log.json"
FOLLOW_UP_DAYS = 7
GIVE_UP_DAYS = 14
REMIND_BATCH = 30          # leads named in one operator message
OPEN = ("awaiting", "in_progress")
OUTCOMES = ("recovered", "not_theirs", "publisher_unreachable", "no_reply", "closed")
STATUSES = OPEN + OUTCOMES
STRENGTHS = ("strong", "possible", "weak")
AI_LINE = "للعلم: هذه الرسالة كتبها مساعد آلي (ذكاء اصطناعي) يعمل لصالح الموقع."


def _now() -> datetime.datetime:
    return datetime.datetime.now()


def _iso(dt: datetime.datetime) -> str:
    return dt.isoformat(timespec="seconds")


def _parse(value) -> datetime.datetime | None:
    try:
        dt = datetime.datetime.fromisoformat(str(value))
    except (TypeError, ValueError):
        return None
    return _local(dt)


def _local(dt: datetime.datetime | None) -> datetime.datetime | None:
    """The ledger keeps local wall-clock times with no offset. A time that
    carries one is CONVERTED to local time, not stripped of it."""
    if dt is not None and dt.tzinfo is not None:
        return dt.astimezone().replace(tzinfo=None)
    return dt


def load() -> list[dict]:
    """Every entry, oldest first. A missing file is an empty ledger; an
    unreadable one raises, because writing over it would erase the history."""
    rows = read_json(LOG_JSON, [])
    if not isinstance(rows, list):
        raise ValueError(f"{LOG_JSON} is not a list")
    return rows


@contextlib.contextmanager
def _changing():
    """Read, change, write, as one step no other process can cut into: the
    rows are loaded INSIDE the lock and saved before it is released. Nothing
    is saved when the block raises."""
    with locked(LOG_JSON):
        rows = load()
        yield rows
        save(rows)


def save(rows: list[dict]) -> None:
    write_text_atomic(LOG_JSON, json.dumps(rows, ensure_ascii=False, indent=1))


def _event(entry: dict, kind: str, note: str = "", at: datetime.datetime | None = None) -> None:
    entry.setdefault("events", []).append(
        {"at": _iso(_local(at) or _now()), "kind": kind, "note": note})


def find(rows: list[dict], identifier: str, entry_id: int | None = None,
         open_only: bool = False, unambiguous: bool = False) -> dict:
    """The entry meant: by id (which must belong to this identifier), else
    the newest one for this identifier (open ones first). `unambiguous`: a
    number with several leads must be named by id. Every command that CHANGES
    an entry asks for that: "the newest open one" is a different entry the
    second time a half-finished command is run."""
    if entry_id is not None:
        for r in rows:
            if r.get("id") == entry_id:
                if r.get("identifier") != identifier:
                    raise LookupError(f"lead {entry_id} is for {r.get('identifier')!r}, "
                                      f"not {identifier!r}: nothing changed")
                if open_only and r.get("status") not in OPEN:
                    raise LookupError(f"lead {entry_id} is closed ({r.get('status')})")
                return r
        raise LookupError(f"no lead with id {entry_id}")
    mine = [r for r in rows if r.get("identifier") == identifier]
    live = [r for r in mine if r.get("status") in OPEN]
    pick = live or ([] if open_only else mine)
    if not pick:
        raise LookupError(f"no {'open ' if open_only else ''}lead logged for {identifier!r}")
    if unambiguous and len(mine) > 1:
        raise LookupError(
            f"{identifier!r} has {len(mine)} leads ("
            + ", ".join(f"id {r.get('id')}: {r.get('status')}" for r in mine)
            + "): say which one with --id")
    return max(pick, key=lambda r: (r.get("sent_at") or "", r.get("id") or 0))


def record_sent(identifier: str, strength: str = "possible", channel: str = "whatsapp",
                post_ids=None, source: str = "", note: str = "",
                at: datetime.datetime | None = None) -> dict:
    if strength not in STRENGTHS:
        raise ValueError(f"strength must be one of {STRENGTHS}")
    at = _local(at)
    with _changing() as rows:
        entry = {"id": max((r.get("id") or 0 for r in rows), default=0) + 1,
                 "identifier": identifier, "strength": strength, "channel": channel,
                 "post_ids": [int(p) for p in (post_ids or [])], "source": source,
                 "sent_at": _iso(at or _now()), "status": "awaiting",
                 "status_at": _iso(at or _now()), "paid": None, "follow_up_sent_at": None,
                 "reminded_at": None, "note": note, "events": []}
        _event(entry, "sent", note, at)
        rows.append(entry)
    return entry


def record_reply(identifier: str, note: str = "", entry_id: int | None = None,
                 at: datetime.datetime | None = None) -> dict:
    """The registrant answered, with no outcome yet ("contacting them")."""
    at = _local(at)
    with _changing() as rows:
        e = find(rows, identifier, entry_id, unambiguous=True)
        _event(e, "reply", note, at)
        if e["status"] in OPEN or e["status"] == "no_reply":
            e["status"], e["status_at"] = "in_progress", _iso(at or _now())
    return e


def record_follow_up(identifier: str, note: str = "", entry_id: int | None = None,
                     at: datetime.datetime | None = None) -> dict:
    at = _local(at)
    with _changing() as rows:
        e = find(rows, identifier, entry_id, open_only=True, unambiguous=True)
        if e.get("follow_up_sent_at") or any(
                ev.get("kind") == "follow_up" for ev in e.get("events") or []):
            raise ValueError(f"lead {e['id']} already had its follow-up"
                             f"{' on ' + e['follow_up_sent_at'][:10] if e.get('follow_up_sent_at') else ''}"
                             f"; there is no second one")
        e["follow_up_sent_at"] = _iso(at or _now())
        _event(e, "follow_up", note, at)
    return e


def record_outcome(identifier: str, status: str, paid: str | None = None, note: str = "",
                   entry_id: int | None = None, at: datetime.datetime | None = None) -> dict:
    if status not in OUTCOMES:
        raise ValueError(f"outcome must be one of {OUTCOMES}")
    if paid not in (None, "yes", "no", "unknown"):
        raise ValueError("paid must be yes, no or unknown")
    at = _local(at)
    if status == "recovered":
        _closed_rows()          # a damaged closed-list stops this BEFORE the ledger changes
    with _changing() as rows:
        e = find(rows, identifier, entry_id, unambiguous=True)
        # Saying the same outcome again changes nothing in the ledger: it is
        # how a `recovered` whose watch could not be closed (the step below
        # failed) is finished, without a second event.
        if e["status"] != status:
            e["status"], e["status_at"] = status, _iso(at or _now())
            _event(e, f"outcome: {status}", note, at)
        if paid is not None:
            e["paid"] = paid
    if status == "recovered":
        _close_watch(e["identifier"], e["status_at"][:10], note)
    return e


def _close_watch(identifier: str, date: str, note: str) -> None:
    """A recovered car leaves the verifier's reading list (watches.load_closed)."""
    with locked(watchlib.CLOSED_JSON):
        rows = _closed_rows()
        if any(r.get("identifier") == identifier for r in rows):
            return
        rows.append({"identifier": identifier, "status": "recovered", "date": date, "note": note})
        write_text_atomic(watchlib.CLOSED_JSON, json.dumps(rows, ensure_ascii=False, indent=1))


def _closed_rows() -> list:
    """`watch_closed.json` as it is. Missing = empty; damaged = an error, so
    the closures already in it are never replaced by one row."""
    rows = read_json(watchlib.CLOSED_JSON, [])
    if not isinstance(rows, list):
        raise ValueError(f"{watchlib.CLOSED_JSON} is not a list")
    return rows


# ------------------------------------------------------------- follow-ups --
def _last_word(e: dict) -> datetime.datetime | None:
    """When the clock for the follow-up started: the lead, or the registrant's
    last answer after it."""
    times = [_parse(e.get("sent_at"))]
    times += [_parse(ev.get("at")) for ev in e.get("events") or [] if ev.get("kind") == "reply"]
    times = [t for t in times if t]
    return max(times) if times else None


def due(rows: list[dict] | None = None, now: datetime.datetime | None = None) -> list[dict]:
    """Open leads owed their ONE follow-up."""
    now = _local(now) or _now()
    out = []
    for e in load() if rows is None else rows:
        if e.get("status") not in OPEN or e.get("follow_up_sent_at"):
            continue
        start = _last_word(e)
        if start and (now - start).days >= FOLLOW_UP_DAYS:
            out.append(e)
    return out


def expire(now: datetime.datetime | None = None) -> list[dict]:
    """Close as `no_reply` every lead whose follow-up went unanswered for
    GIVE_UP_DAYS. Returns the entries closed."""
    now = _local(now) or _now()
    closed = []
    with _changing() as rows:
        for e in rows:
            if e.get("status") not in OPEN or not e.get("follow_up_sent_at"):
                continue
            sent = _parse(e["follow_up_sent_at"])
            answered = any(ev.get("kind") == "reply" and (_parse(ev.get("at")) or sent) > sent
                           for ev in e.get("events") or [])
            if sent and not answered and (now - sent).days >= GIVE_UP_DAYS:
                e["status"], e["status_at"] = "no_reply", _iso(now)
                _event(e, "outcome: no_reply",
                       f"no answer {GIVE_UP_DAYS} days after the follow-up", now)
                closed.append(e)
    return closed


def _ago(days: int) -> str:
    if days <= 9:
        return "قبل نحو أسبوع"
    if days == 10:
        return "قبل 10 أيام"
    return f"قبل {days} يوماً"


def compose_follow_up(e: dict, now: datetime.datetime | None = None) -> str:
    """The follow-up a person sends. Short on purpose: the first lead was the
    long message, and long formal text was not understood (2026-11-15).
    No police line (owner, 2026-12-07). The AI line closes WhatsApp messages
    only (owner, 2026-11-23)."""
    now = _local(now) or _now()
    sent = _parse(e.get("sent_at")) or now
    lines = [
        "السلام عليكم ورحمة الله.",
        f"معك موقع «عربتي وين؟». {_ago((now - sent).days)} أرسلنا لك أن الرقم "
        f"({e['identifier']}) ظهر في قائمة عربات موجودة.",
        "نودّ أن نعرف ما حدث: هل تواصلت مع ناشر القائمة؟ وهل هي عربتك؟",
        "يكفي ردّ قصير: «استلمتها» أو «ليست عربتي» أو «لم يردّوا» أو «لم أتواصل بعد».",
        "ردّك يساعدنا في مساعدة غيرك. الخدمة مجانية ولا نطلب أي مبلغ، "
        "ولا تدفع لأحد قبل أن ترى العربة وتتأكد أنها عربتك.",
    ]
    if (e.get("channel") or "").lower() == "whatsapp":
        lines.append(AI_LINE)
    return "\n".join(lines)


def remind(now: datetime.datetime | None = None, send=None) -> dict:
    """The scheduled part. Closes the unanswered, then tells the OPERATOR once
    per lead that its follow-up is due. Identifiers only, never a contact."""
    now = _local(now) or _now()
    closed = expire(now)
    fresh = [e for e in due(load(), now) if not e.get("reminded_at")]
    delivered = 0
    if fresh and send is None:
        from .notify import send_telegram as send
    # Every lead is NAMED in a message that was delivered before it is marked
    # as told: batches of REMIND_BATCH, and a failed batch stops the rest.
    for i in range(0, len(fresh), REMIND_BATCH):
        batch = fresh[i:i + REMIND_BATCH]
        text = (f"CarHunt · {len(fresh)} lead(s) are owed their one follow-up "
                f"({FOLLOW_UP_DAYS} days with no outcome)"
                f"{f', part {i // REMIND_BATCH + 1}' if len(fresh) > REMIND_BATCH else ''}:\n"
                + "\n".join(f"· {e['identifier']} · {e['strength']} · sent {e['sent_at'][:10]}"
                            for e in batch)
                + "\nDrafts: python -m carhunt.leadlog due")
        if not send(text):
            break
        # Written down batch by batch, so a later batch that fails (or
        # raises) cannot make this one be sent twice. The ledger is read
        # AGAIN under the lock: whatever a person recorded while the message
        # was being sent (a follow-up, an outcome) stays.
        ids = {e["id"] for e in batch}
        with _changing() as rows:
            for e in rows:
                if e.get("id") in ids and not e.get("reminded_at"):
                    e["reminded_at"] = _iso(now)
        delivered += len(ids)
    return {"due": len(due(load(), now)), "reminded": delivered,
            "closed_no_reply": len(closed)}


def stats(rows: list[dict] | None = None) -> dict:
    """The funnel: how many leads, how many with a known end, how they ended."""
    rows = load() if rows is None else rows
    by: dict[str, int] = {}
    for e in rows:
        by[e.get("status") or "?"] = by.get(e.get("status") or "?", 0) + 1
    known = sum(by.get(s, 0) for s in ("recovered", "not_theirs", "publisher_unreachable"))
    out = {"leads": len(rows), "by_status": by, "outcome_known": known,
           "recovered": by.get("recovered", 0),
           "open": sum(by.get(s, 0) for s in OPEN),
           "follow_ups_sent": sum(1 for e in rows if e.get("follow_up_sent_at")),
           "paid": {k: sum(1 for e in rows if e.get("status") == "recovered" and (e.get("paid") or "unknown") == k)
                    for k in ("yes", "no", "unknown")}}
    out["by_strength"] = {
        s: {"leads": sum(1 for e in rows if e.get("strength") == s),
            "recovered": sum(1 for e in rows if e.get("strength") == s and e.get("status") == "recovered")}
        for s in STRENGTHS}
    return out


# -------------------------------------------------------------------- CLI --
def _contact_for(identifier: str) -> str:
    for w in watchlib.load_watches():
        if w["identifier"] == identifier:
            return w.get("contact") or ""
    return ""


def _main(argv) -> int:
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass
    import argparse
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)

    def common(p):
        p.add_argument("identifier")
        p.add_argument("--id", type=int, dest="entry_id", help="the entry, when one number has several leads")
        p.add_argument("--note", default="")
        p.add_argument("--at", help="when it happened (ISO date or datetime); default now")

    p = sub.add_parser("sent", help="a lead was given to a person")
    common(p)
    p.add_argument("--strength", choices=STRENGTHS, default="possible")
    p.add_argument("--channel", default="whatsapp")
    p.add_argument("--post", type=int, action="append", default=[])
    p.add_argument("--source", default="")
    common(sub.add_parser("reply", help="they answered, no outcome yet"))
    common(sub.add_parser("followed", help="the one follow-up was sent"))
    p = sub.add_parser("outcome", help="how it ended")
    common(p)
    p.add_argument("status", choices=OUTCOMES)
    p.add_argument("--paid", choices=("yes", "no", "unknown"))
    sub.add_parser("due", help="leads owed the follow-up, with the draft")
    sub.add_parser("remind", help="scheduled: tell the operator what is due")
    sub.add_parser("stats")
    sub.add_parser("list")
    a = ap.parse_args(argv)
    at = _parse(getattr(a, "at", None)) if getattr(a, "at", None) else None
    if getattr(a, "at", None) and not at:
        ap.error("--at is not an ISO date")

    try:
        if a.cmd == "sent":
            e = record_sent(a.identifier, a.strength, a.channel, a.post, a.source, a.note, at)
        elif a.cmd == "reply":
            e = record_reply(a.identifier, a.note, a.entry_id, at)
        elif a.cmd == "followed":
            e = record_follow_up(a.identifier, a.note, a.entry_id, at)
        elif a.cmd == "outcome":
            e = record_outcome(a.identifier, a.status, a.paid, a.note, a.entry_id, at)
        elif a.cmd == "remind":
            print(remind())
            return 0
        elif a.cmd == "stats":
            print(json.dumps(stats(), ensure_ascii=False, indent=1))
            return 0
        elif a.cmd == "list":
            for e in load():
                print(f"{e['id']:>3} {e['sent_at'][:10]} {e['status']:<22} {e['strength']:<9} "
                      f"{e['identifier']}  {e.get('source') or ''}")
            return 0
        else:                                           # due
            from . import notify
            items = due()
            if not items:
                print("no follow-up is due")
            for e in items:
                text = compose_follow_up(e)
                contact = _contact_for(e["identifier"])
                print(f"\n=== lead {e['id']} · {e['identifier']} · {e['strength']} · sent "
                      f"{e['sent_at'][:10]} · {e.get('source') or ''}")
                print(f"contact: {contact or 'not in watches.json (look in the session notes)'}")
                link = notify.whatsapp_link(contact, text) if e.get("channel") == "whatsapp" else None
                if link:
                    print(f"one-tap draft: {link}")
                print(text)
                print(f"after sending: python -m carhunt.leadlog followed {e['identifier']} --id {e['id']}")
            return 0
    except (LookupError, ValueError) as err:
        print(f"error: {err}", file=sys.stderr)
        return 2
    print(json.dumps({k: e[k] for k in ("id", "identifier", "status", "strength", "sent_at",
                                        "follow_up_sent_at", "paid")}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(_main(sys.argv[1:]))
