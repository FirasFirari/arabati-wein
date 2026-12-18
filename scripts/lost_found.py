"""Owners' own lost posts against the found lists (carhunt/lostfound.py).

    python scripts\\lost_found.py --scan              # recompute the candidates
    python scripts\\lost_found.py --verify 10         # Claude reads the best 10 unread
    python scripts\\lost_found.py --scan --verify 10 --notify    # what the daily lane runs
    python scripts\\lost_found.py --report            # matches to act on, with reply drafts
    python scripts\\lost_found.py --report --all      # every candidate and its verdict
    python scripts\\lost_found.py --mark 731942 "different car" --note "pickup, not a saloon"
    python scripts\\lost_found.py --told 731942 --note "replied under the comment"

Nothing here contacts anybody. `--told` records that a PERSON told the owner:
the match leaves the report and the lead enters the follow-up ledger
(carhunt/leadlog.py), so its outcome is asked for like any other lead's.
"""
import argparse
import pathlib
import sys

ROOT = pathlib.Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from carhunt import db, leadlog, lostfound  # noqa: E402
from carhunt.config import DATA_DIR  # noqa: E402

HAND_VERDICTS = ("match", "not owner post", "not found list", "different car", "unclear", "closed")


def report(show_all: bool) -> None:
    cands = lostfound.load_candidates()
    reviewed = lostfound.load_reviewed()
    if show_all:
        for c in cands:
            r = reviewed.get(c["chassis"]) or {}
            print(f"{c['chassis']:<18} {c['strength']:<9} lists {c['found_lists']:<3} "
                  f"newest {c['newest_found']}  {r.get('verdict') or 'NOT READ'}"
                  f"{'  · ' + r['note'][:90] if r.get('note') else ''}")
        print(f"\n{len(cands)} candidate(s); "
              f"{sum(1 for c in cands if lostfound.needs_reading(c, reviewed))} wait for a reading")
        return
    items = lostfound.matches(cands)
    if not items:
        print("no match waiting. (--all lists every candidate; --verify N reads more)")
        return
    for c, r in items:
        print("\n" + "=" * 78)
        print(f"{c['chassis']} · {c['strength']} · {r.get('by')} conf {r.get('conf')}: {r.get('note')}")
        for cl in c["claims"]:
            print(f"  OWNER  post {cl['post_id']} · {cl['kind']} · {cl['seen_at']} · {cl['source']}")
            print(f"         {cl['url'] or 'no saved link'}")
            print(f"         {cl['excerpt'][:300]}")
        for f in c["found"]:
            print(f"  FOUND  post {f['post_id']} · {f['seen_at']} · x{f['copies']} · {f['how']} · "
                  f"model {f['model']} · {f['source']}")
            print(f"         {f['url'] or 'no saved link'}")
            print(f"         …{f['ctx']}…")
        print("  --- reply draft (a person posts it, under the owner's own comment or post) ---")
        print("  " + lostfound.compose_reply(c).replace("\n", "\n  "))
        print(f"  after telling them: python scripts\\lost_found.py --told {c['chassis']} "
              f"--owner {c['claims'][0]['post_id']}")
    print(f"\n{len(items)} match(es) to act on.")


def show(cand: dict, r: dict) -> None:
    """Everything the candidate holds. `--mark` is a verdict on exactly this."""
    print(f"{cand['chassis']} · {cand['strength']} · stored verdict: {r.get('verdict') or 'none'}"
          f"{' by ' + r['by'] if r.get('by') else ''}")
    for c in cand["claims"]:
        print(f"\n  OWNER post {c['post_id']} · {c['kind']} · {c['seen_at']} · model {c['model_key']}")
        print(f"        {c['url'] or 'no saved link'}")
        print(f"        {c['excerpt'][:500]}")
    for f in cand["found"]:
        print(f"\n  FOUND line «{f['ctx']}» · {f['how']} · model {f['model']} · x{f['copies']}"
              f"{' · SAME NAME as the owner text' if f.get('same_name') else ''}"
              f"{' · end of post inferred' if f.get('inferred') else ''}")
        for m in f["members"]:
            print(f"        post {m['post_id']} · {m['seen_at']} · {m['url'] or 'no saved link'}")
            print(f"          {m['head']}")
    print(f"\n  a match names its pairs:  --mark {cand['chassis']} match --pair OWNERPOST:FOUNDPOST"
          f"\n  any other verdict covers everything printed above")


def main() -> int:
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--scan", action="store_true")
    ap.add_argument("--verify", type=int, metavar="N", default=0)
    ap.add_argument("--dry-run", action="store_true", help="with --verify: ask and log, store nothing")
    ap.add_argument("--notify", action="store_true", help="one Telegram line to the operator on new matches")
    ap.add_argument("--report", action="store_true")
    ap.add_argument("--all", action="store_true")
    ap.add_argument("--show", metavar="CHASSIS", help="everything one candidate holds")
    ap.add_argument("--mark", nargs=2, metavar=("CHASSIS", "VERDICT"))
    ap.add_argument("--pair", action="append", default=[], metavar="OWNERPOST:FOUNDPOST",
                    help="with --mark ... match: the pair that matches (repeatable)")
    ap.add_argument("--told", metavar="CHASSIS")
    ap.add_argument("--owner", type=int, metavar="OWNERPOST",
                    help="with --told: which owner was told, when a number has several")
    ap.add_argument("--note", default="")
    a = ap.parse_args()

    if (DATA_DIR / "PAUSED").exists() and (a.scan or a.verify):
        print("paused (data/PAUSED exists): nothing done")
        return 0
    if a.show or a.mark:
        chassis = a.show or a.mark[0]
        cand = next((c for c in lostfound.load_candidates() if c["chassis"] == chassis), None)
        if not cand:
            print(f"error: {chassis} is not a candidate (run --scan, see --report --all)",
                  file=sys.stderr)
            return 2
        if a.show:
            show(cand, lostfound.load_reviewed().get(chassis) or {})
            return 0
        if a.mark[1] not in HAND_VERDICTS:
            ap.error(f"verdict must be one of {HAND_VERDICTS}")
        if (a.mark[1] == "match") != bool(a.pair):
            ap.error("a match needs --pair OWNERPOST:FOUNDPOST (see --show), and only a match takes it")
        try:
            pairs = [lostfound.pair_of(cand, *(int(x) for x in p.split(":"))) for p in a.pair]
        except (LookupError, ValueError, TypeError) as e:
            print(f"error: {e}", file=sys.stderr)
            return 2
        # the verdict covers what --show prints: everything the candidate holds
        print(lostfound.set_reviewed(chassis, a.mark[1], a.note, by="hand",
                                     found_ctxs=[f["ctx"] for f in cand["found"]],
                                     claim_posts=[c["post_id"] for c in cand["claims"]],
                                     pairs=pairs))
        return 0
    if a.told:
        try:
            e = lostfound.mark_told(a.told, a.note, a.owner)
        except (LookupError, lostfound.VerdictKept) as err:
            print(f"error: {err} (see --report; a person can --mark it match first)",
                  file=sys.stderr)
            return 2
        print(f"recorded: lead {e['id']} for {a.told}; its follow-up is due in "
              f"{leadlog.FOLLOW_UP_DAYS} days")
        return 0

    cands = None
    if a.scan:
        conn = db.connect()
        cands = lostfound.scan(conn)
        lostfound.save_candidates(cands)
        print(f"scan: {lostfound.LAST_SCAN}")
    if a.verify:
        cands = lostfound.load_candidates() if cands is None else cands
        res = lostfound.judge(cands, a.verify, dry_run=a.dry_run)
        print(f"verify: read {res['read']}, failed {res['failed']}, not stored (a person's "
              f"verdict stands) {res['kept']}, new matches {len(res['matches'])}, "
              f"still waiting {res['waiting']}")
        if a.notify and res["matches"] and not a.dry_run:
            from carhunt import notify
            notify.send_telegram(lostfound.summary_line(res["matches"], res["waiting"]))
    if a.report:
        report(a.all)
    if not (a.scan or a.verify or a.report or a.show):
        ap.print_help()
    return 0


if __name__ == "__main__":
    sys.exit(main())
