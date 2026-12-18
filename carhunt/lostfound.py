"""Owners who never registered: their own "my car is missing" posts, matched
against the found lists.

A standing watch only exists for a family that found the site and filled the
form. Far more owners write their chassis number where they already are: as a
comment under a "send us your chassis" post, as a short "مفقود" post of their
own, or through a broker's loss-report list. Those numbers sit in the same
corpus as the recovery lists and nothing ever compared the two. Measured
2026-12-17 with a cruder rule than this one: about 950 such numbers also stood
in a found list with the same model, and ONE of their owners had a watch.

What this module does, and where it stops:

  1. CLAIMS. `claims_in_post` reads a post's own text and says which of its
     stored vehicle rows are an OWNER asking, not a car somebody holds:
       * a Facebook comment (the piece of text that ends in "Reply Share")
         with one to three numbers and no found wording;
       * a short post with loss wording and no found wording;
       * a row of a loss-report list (`gates.is_loss_list`): the owner is
         reachable through the list's publisher;
       * a row a human already labelled as the owner's own words.
     Found wording always wins. "موجود بوكسي ... من منهوبات الحرب" is a FOUND
     post that happens to say "looted", and pages are called "للعربات
     المفقودة".
  2. FOUND ENTRIES. The same number, as an exact stored chassis, in the BODY
     of another post that is a list (8+ vehicles) or says found, and is not a
     loss list. A number that sits in a comment under a list is another
     seeker, never a sighting.
  3. CANDIDATES. Each claim is compared with the found entry on its own and
     must not contradict it on the model. A number that already has a
     standing watch is left to the watch system.
  4. A headless Claude reads each candidate (`judge`, the same subscription
     call as `verify.py`, phones masked) and the verdict is stored WITH the
     evidence it was given on: a "match" covers the found entries that were
     read and no list that appeared later. A person's verdict is never
     replaced by a machine reading of the same evidence.
  5. The operator gets a report with a reply DRAFT. Nothing here contacts
     anybody, and nothing here changes a registry row.

Known limits, on purpose: only an exact stored chassis of 6+ characters is
matched (plus the 6-8 digit tail of a longer number the owner wrote, and then
only when the model agrees); plates are not matched at all (a plate serial is
five digits and collides with chassis tails: 174 of the first 175 watch hits
were noise of that kind).

    python scripts\\lost_found.py --scan            # recompute the candidates
    python scripts\\lost_found.py --verify 10       # Claude reads the best 10
    python scripts\\lost_found.py --report          # matches, with drafts
"""
from __future__ import annotations

import datetime
import functools
import hashlib
import json
import re

from . import watches as watchlib
from .aliases import model_keys_in
from .config import DATA_DIR
from .fsutil import locked, read_json, write_text_atomic
from .gates import LOSS_NOTE, _fold, is_loss_list
from .normalize import norm_chassis

CANDIDATES = DATA_DIR / "lostfound_candidates.json"
REVIEWED = DATA_DIR / "lostfound_reviewed.json"
VERDICTS = DATA_DIR / "lostfound_verdicts.jsonl"
LOG = DATA_DIR / "logs" / "lostfound.log"

MIN_CHASSIS = 6            # characters of the normalized number
MIN_DIGITS = 5
MAX_CLAIM_NUMBERS = 3      # more numbers in one comment or post = a pasted list
MAX_COMMENT_CHARS = 400
MAX_POST_CHARS = 1500
MIN_LIST_ROWS = 8          # vehicles in a post before it counts as a list
MAX_MEMBERS = 60           # copies of one list line kept by name (post, link, fingerprint)
MEMBER_KEYS = ("fp", "post_id", "url", "source", "seen_at", "head", "for_claims")
MAX_FOUND_POSTS = 60       # newest posts read per number (lists are copied hundreds of times)
TAIL_LENGTHS = (6, 7, 8)   # lists print the last digits of a long chassis

# Somebody HOLDS the car, or speaks FOR people who hold cars: a list, an office,
# a finder. Every phrase here was read off a real post that the first version
# of this rule took for an owner (2026-12-17): "موجود ... من منهوبات الحرب",
# "ربنا يجمع بسيدا", "اتعرفت عليها اتواصل معاي", "تسليم عربيتك بدون استغلال",
# "اي زول فاقد عربيتو يرسل لنا الشاسي", "يوجد في محلية ... 3 الف سيارة".
_HOLD = (r"موجود|متوفر|يوجد|توجد|لقين|لقيت|عثر|وجدنا|وجدت|حصر|حوش|استلام|تسليم|استغلال"
         r"|مضبوط|ضبط|(?<![اأ]نا )صاحب(?:ها|ه|ة)(?! [اأ]نا)|لصاحب|بسيد|لسيد|بحوز|طرفنا|نبشر"
         r"|يجمع|[اإ]تعرف|التعرف"
         r"|من (?:ال)?(?:مفقودات|منهوبات|مسروقات)|بحال[ةه] (?:جيد|ممتاز)")
# Words that say somebody HAS the car.
HOLD_MARK = re.compile(_HOLD)
# The same, plus the voice of a publisher: "كشف", an office, a platform, "send
# us your chassis". An owner's comment or post has none of them.
FOUND_MARK = re.compile(_HOLD + r"|كشف|[يت]?رسل لنا|مكتب|منص[ةه]|تواصل معنا|التواصل معنا")
# The writer is LOOKING for the car. Not "فاقد" (brokers address "اي زول فاقد
# عربية") and not "يا جامع يا رقيب" (a prayer every list is headed with).
LOSS_MARK = re.compile(
    r"مفقود|مسروق|سرقت|اتسرق|انسرق|منهوب|نهبت|اتنهب|فقدت|[اأ]بحث عن|ببحث|بفتش"
    r"|اتشال|شالو|مكاف[أا]")
# The writer speaks of the car as THEIRS: "انا صاحبها ... سرقت مني". With loss
# wording and no list, that is a loss report whatever else it says.
FIRST_PERSON = re.compile(r"مني(?![ء-ي])|عربيتي|عربتي|سيارتي|[اأ]نا صاحب|[اأ]نا مالك")
_FOR_SALE = re.compile(r"للبيع|للبدل")
# Names of groups and pages, which say "lost" about every post in them:
# "العربات المفقودة", "عربات مسروقة ومنهوبة", "للسيارات المفقوده".
_GROUP_NAME = re.compile(
    r"(?:ال|لل)?(?:عربات|عربيات|سيارات|مركبات)\s+(?:ال)?(?:مفقود|مسروق|منهوب)[ةه]?"
    r"(?:\s+و(?:ال)?(?:مفقود|مسروق|منهوب)[ةه]?)*")
# "#عربات_مفقودة #مفقودات_الحرب": tags a platform puts under every post
_HASHTAG = re.compile(r"#\S+")
# The footer Facebook prints under a shared post: "<group> · <author> · <date>".
_SHARE_FOOTER = re.compile(
    r"[^·\n]{2,80} · [^·\n]{2,60} · (?:[A-Z][a-z]{2} \d{1,2}(?:, \d{4})?|\d+ ?[smhdwy])\b")
# A list of loss REPORTS, whatever else its heading says ("كشف بلاغات").
_REPORTS_HEAD = re.compile(r"بلاغات")
# A heading that says "lost" and nothing about holding ("مفقودات الحرب" is how
# FOUND cars are spoken of, so it does not count).
_LOSS_HEAD = re.compile(r"مفقودات(?!\s*ال?حرب)")
# What a human wrote on a row after reading the post: the owner's own words.
OWNER_NOTES = (LOSS_NOTE, "تعليق من صاحب العربة")
MIN_SIGNIFICANT = 5        # "000037" is a serial dozens of vehicles share
LOSS_LISTING_WORDS = 3     # "مفقود برادو ... مفقوده شفروليت ... مفقود ...": somebody's own losses
SAME_WRITER_CHARS = 8

_COMMENT_END = re.compile(r"Reply(?:\s+See translation)?\s+Share")
# What Facebook prints between a post's own text and its comments. "Shared
# post from X" is the HEADER of a shared post, not the end of anything.
# What Facebook prints ABOVE the comments: where it stands, the post's own
# text has ended, whatever follows.
_COMMENTS_START = re.compile(r"View more (?:comments|answers)|Most relevant|All comments")
# Markers that end a post's text but ALSO end a long comment or sit inside a
# thread. One of them is the end of the body only when a whole comment (a
# name and words, not "1h" or "Like 1") stands between it and "Reply Share".
_WEAK_END = re.compile(
    r"View (?:all )?\d+ repl(?:y|ies)|See less|See translation|Shared post(?! from)")
_UI_JUNK = re.compile(
    r"View (?:all )?\d+ repl(?:y|ies)|See less|See translation|Shared post|Edited|Like|Author|Admin"
    r"|\b\d+\s?(?:[smhdwy]|min|mins|hr|hrs)?\b")
MIN_COMMENT_CHARS = 10
BODY = ("body", "body~")
_PIECE_LEAD = re.compile(
    r"(?:\s*(?:View more (?:comments|answers)|View (?:all )?\d+ repl(?:y|ies)"
    r"|Most relevant|All comments|Shared post(?! from)|See less|See translation))+")
# the post's author, a group admin or a page answering under their own post
_STAFF = re.compile(r"\b(?:Author|Admin|Moderator|Group expert)\b")
_TOKEN = re.compile(r"[0-9A-Za-z]+")
# A phone written in ONE piece. This strict form is what COUNTS numbers (is
# this comment one car or a pasted list?), so it must never eat a chassis.
_PHONE = re.compile(r"(?<![0-9A-Za-z])(?:\+|00)?(?:249|20|966|971|974|218|235)?0?[159]\d{8}(?![0-9A-Za-z])")
# What is HIDDEN from a reader is wider (`phone_spans`): digits in groups,
# with spaces, dashes, dots, brackets or a line break between them.
_CC = "249|20|966|971|974|218|235"
_CC_TAIL = "249|966|971|974|218|235"       # without 20: "2014 1234567" is a year and a chassis
_GAP = r"[ \t\r\n\u00a0\-.()]{0,3}"
_DIGIT_RUN = re.compile(r"(?<![0-9A-Za-z])(?:\+" + _GAP + r")?\d(?:" + _GAP + r"\d)*(?![A-Za-z])")
_GROUP = re.compile(r"\d+")
# "واتساب 91 2345678", "ت: 091234 5678": the WORD says what the digits are, so
# the grouping rules that protect unlabelled list numbers do not apply.
# The rule is not a list of phrases (people write "للاتصال والاستفسار", "رقم
# الواتساب الخاص بي", ...): after a contact word, up to CONTACT_GAP_WORDS
# ordinary words may stand before the digits. What stops it is a word that
# says the digits are a VEHICLE's: a model or body type, "شاسي", "لوحة".
# "<phone>" itself is not a contact word: masking twice must change nothing.
_CONTACT_WORD = re.compile(
    # written with a plain alef here; every alef also matches أ إ آ ("للإتصال")
    r"(?:واتس ?اب|واتس|وتساب|اتصال|اتصل|يتصل|تلفون|تليفون|هاتف|جوال|موبايل|تواصل|استفسار"
    r"|الرقم التالي".replace("ا", "[اأإآ]")
    + r"|(?<![A-Za-z<])(?:whats ?app|phone|mobile|tel|call))"
    r"[\u0621-\u064a]{0,3}", re.I)              # "تلفوني", "واتسابي", "هاتفه"
# up to CONTACT_GAP_WORDS words of ANY length (a count of characters would cut
# "للمعلومات والتفاصيل والمستجدات الاضافية" short); never across a "<phone>"
# that is already there
_CONTACT_GAP = re.compile(
    r"(?:[^0-9+<>A-Za-zء-ي]{0,12}[A-Za-zء-ي]+){0,4}"
    r"[^0-9+<>A-Za-zء-ي]{0,12}")
_WORD = re.compile(r"[A-Za-z\u0621-\u064a]+")
_VEHICLE_WORD = re.compile(
    r"شاسي|شاصي|شاسى|لوح[ةه]|نمر[ةه]|موديل|ماكين[ةه]|مكن[ةه]|vin|chassis|plate|model", re.I)
CONTACT_GAP_WORDS = 4
# "واتساب 91 2345678 / 92 3456789": what joins a second number to the first
_AND_ANOTHER = re.compile(r"\s{0,3}(?:/|\\|،|,|;|-|او|أو|و)\s{0,3}")
CONTACT_MIN_DIGITS = 7
CONTACT_MAX_NUMBERS = 5

LAST_SCAN: dict = {}     # counts of the last `scan` in this process, for the CLI

VERDICTS_OK = ("owner match", "not an owner post", "not a found list", "different car", "unclear")


def log(msg: str) -> None:
    try:
        LOG.parent.mkdir(parents=True, exist_ok=True)
        with LOG.open("a", encoding="utf-8") as fh:
            fh.write(f"{datetime.datetime.now():%Y-%m-%d %H:%M:%S} {msg}\n")
    except OSError:
        pass


def _is_phone(d: str, plus: bool, sizes: list[int], at_end: bool) -> bool:
    """Are these digit groups (their sizes in `sizes`, joined as `d`) a phone?"""
    one = len(sizes) == 1
    if plus:
        # "+" and a country code, any country: in one piece, or starting with
        # a short group ("+ 33 6 12 ..."); "+ 118204 731942" is not a phone.
        # Cut short at the very end of a text, it is still hidden.
        if not (one or sizes[0] <= 4):
            return False
        return len(d) >= 8 or at_end or bool(re.fullmatch(rf"(?:{_CC})\d*", d))
    if re.fullmatch(rf"(?:00)?(?:{_CC})0?[159]\d{{8}}", d):
        return one or sizes[0] <= 5
    if re.fullmatch(r"0[19]\d{8}", d):
        # in groups, a phone starts "09", "091", "0912", "09123"; "091165 2066" is two list numbers
        return one or sizes[0] <= 5
    if re.fullmatch(r"[159]\d{8}", d):
        # without its zero: one piece, or short groups of two to four digits
        # ("91 234 5678"); "1 2 3 4 5 6 7 8 9" is a numbered list
        return one or (len(sizes) >= 3 and max(sizes) <= 4 and min(sizes) >= 2)
    return False


def _phone_shape(d: str) -> bool:
    """Do these digits, joined, read as one phone number?"""
    return bool(re.fullmatch(rf"(?:(?:00)?(?:{_CC}))?0?[159]\d{{8}}|00\d{{9,13}}", d))


def phone_spans(t: str, protect=()) -> list[tuple[int, int]]:
    """(start, end) of every phone number in folded text `t`, however it is
    grouped. An OCCURRENCE of one of `protect` (the number under review) is
    never hidden; a longer phone that merely contains those digits is."""
    return list(_spans(t, tuple(sorted({str(x) for x in protect if x}))))


@functools.lru_cache(maxsize=512)
def _spans(t: str, keep: tuple) -> tuple:
    out = []
    own = [re.compile(r"(?<![0-9A-Za-z])" + r"[ \-.]{0,3}".join(map(re.escape, v))
                      + r"(?![0-9A-Za-z])", re.I) for v in keep if len(v) >= MIN_DIGITS]
    for word in _CONTACT_WORD.finditer(t):
        gap = _CONTACT_GAP.match(t, word.end())
        at = gap.end()
        if at >= len(t) or not (t[at].isdigit() or t[at] == "+"):
            continue
        between = gap.group()
        words = _WORD.findall(between)
        if (len(words) > CONTACT_GAP_WORDS or _VEHICLE_WORD.search(between)
                or (words and model_keys_in(between))):
            continue
        for nth in range(CONTACT_MAX_NUMBERS):
            run = _DIGIT_RUN.match(t, at)
            if not run or any(o.match(t, run.start()) for o in own):
                break      # the number under review, whole, however it is grouped
            end, digits = None, ""
            for g in _GROUP.finditer(t, run.start(), run.end()):
                piece = g.group()
                if (end is not None and len(digits) >= CONTACT_MIN_DIGITS
                        and "\n" in t[end:g.start()]):
                    break                      # a whole number, then a new line: the next list row
                if piece in keep and not (digits and re.fullmatch(
                        rf"(?:(?:00)?(?:{_CC_TAIL}))?0?[19]\d{{8}}", digits + piece)):
                    break                      # the number under review, not the tail of a phone
                if len(digits) + len(piece) > 15:
                    if end is None:            # two numbers typed as one: still a contact
                        digits, end = piece, g.end()
                    break
                digits += piece
                end = g.end()
            if end is None or len(digits) < CONTACT_MIN_DIGITS:
                break
            if nth == 0 and "\n" in between and not _phone_shape(digits):
                break      # "اتصال -----" as a heading of its own, list rows under it
            out.append((run.start(), end))
            more = _AND_ANOTHER.match(t, end)
            if not more:
                break
            at = more.end()
    labelled = bool(out)
    for run in _DIGIT_RUN.finditer(t):
        groups = list(_GROUP.finditer(t, run.start(), run.end()))
        i = 0
        while i < len(groups):
            plus = i == 0 and t[run.start()] == "+"
            best, digits, sizes = None, "", []
            for j in range(i, min(len(groups), i + 14)):
                g = groups[j].group()
                if len(digits) + len(g) > 15:
                    break
                # the number under review ends a phone only as the tail of a
                # local number on one line ("091 2345678"); a model year and
                # a chassis ("2015\n1234567") are two things
                if g in keep and not (
                        digits and re.fullmatch(r"0[19]\d{8}", digits + g) and sizes[0] <= 5
                        and "\n" not in t[groups[i].start():groups[j].start()]):
                    break
                digits += g
                sizes.append(len(g))
                if _is_phone(digits, plus, sizes, groups[j].end() == len(t)):
                    best = j
                    if plus and len(digits) >= (12 if digits.startswith("249") else 11):
                        break
            if best is None:
                i += 1
                continue
            out.append((run.start() if plus else groups[i].start(), groups[best].end()))
            i = best + 1
    # The number under review, also when it is WRITTEN in groups ("091 2345678"
    # for chassis 0912345678): a span that is nothing but that occurrence is
    # not a phone. A span that reaches beyond it ("091 234 5678" around
    # chassis 2345678) is a longer number and stays hidden.
    for pattern in own:
        for m in pattern.finditer(t):
            out = [(a, b) for a, b in out if not (m.start() <= a and b <= m.end())]
    if not labelled:
        return tuple(out)
    merged: list[tuple[int, int]] = []         # the two passes may name one number twice
    for a, b in sorted(out):
        if merged and a < merged[-1][1]:
            merged[-1] = (merged[-1][0], max(b, merged[-1][1]))
        else:
            merged.append((a, b))
    return tuple(merged)


def mask_phones(text: str, protect=()) -> str:
    """The text with every phone number replaced. Digits are folded first
    (Arabic-Indic numerals, full-width forms), so a number is masked however
    it was typed."""
    t = _fold(text or "")
    out, last = [], 0
    for a, b in phone_spans(t, protect):
        out += [t[last:a], "<phone>"]
        last = b
    return "".join(out) + t[last:]


def cut(t: str, lo: int, hi: int) -> str:
    """t[lo:hi], widened so that no phone number is cut in two: half a number
    is not recognised as one, and would pass the mask. Phones are found in
    the WHOLE text first, then the cut is moved off them."""
    lo, hi = max(0, lo), min(len(t), hi)
    for a, b in phone_spans(t):
        if a < lo < b:
            lo = a
        if a < hi < b:
            hi = b
    return t[lo:hi]


def shown_cut(t: str, lo: int, hi: int, protect=()) -> str:
    """t[lo:hi] as a READER is shown it: phones replaced, and found in the
    WHOLE text, not in the cut: the word that says "this is a contact"
    ("واتساب") may stand outside it, any distance before the fifth number it
    labels. A cut that kept the digits and dropped that word would leave a
    number no rule can recognise any more."""
    lo, hi = max(0, lo), min(len(t), hi)
    spans = phone_spans(t, protect)
    for a, b in spans:
        if a < lo < b:
            lo = a
        if a < hi < b:
            hi = b
    out, last = [], lo
    for a, b in spans:
        if a >= lo and b <= hi:
            out += [t[last:a], "<phone>"]
            last = b
    return "".join(out) + t[last:hi]


def eligible(chassis_norm) -> bool:
    c = chassis_norm or ""
    return len(c) >= MIN_CHASSIS and sum(ch.isdigit() for ch in c) >= MIN_DIGITS


# --------------------------------------------------------------- segments --
def split_post(text) -> tuple[str, list[tuple[str, int, int]]]:
    """(folded text, [(kind, start, end)]) for one stored post.

    Kinds: `body` (the post's own text), `body~` (the same, but its end was
    INFERRED from a weak marker, see below), `comment`, `staff` (the author or
    an admin answering), `unknown` (body and comments cannot be told apart),
    `tail` (what follows the last comment). A post with no comments is one
    `body`.

    The scraper stores a post and the comments Facebook showed under it as one
    string. A comment ends in "Reply Share"; the first one starts after the
    marker Facebook prints above the comments ("View more comments"). Without
    one, "See less" and its kind end the body only when a whole comment
    follows them: "... See less Reply Share" and "... See less 1h Reply Share"
    are the end of a long COMMENT, and taking them as the end of the body
    would turn an owner's comment into a line of the list above it. Then the
    whole stretch is `unknown`: neither a claim nor a found entry.

    The weak path stays, marked `body~`, because it is how most lists are
    stored (measured 2026-12-17: 1,637 of the 2,381 lists with comments have
    no "View more comments"; making them `unknown` would hide 225,000 rows).
    What is found in a `body~` is flagged to the reader as inferred.
    """
    t = _fold(text).replace("ـ", "")          # tatweel: "فاقـد", "هايلوكـس"
    ends = list(_COMMENT_END.finditer(t))
    if not ends:
        strong = _COMMENTS_START.search(t)
        if strong:          # comments begin here, even with no "Reply Share" stored after them
            return t, [("body", 0, strong.start()), ("unknown", strong.end(), len(t))]
        return t, [("body", 0, len(t))]
    segs: list[tuple[str, int, int]] = []
    start = 0
    for i, m in enumerate(ends):
        s, e = start, m.start()
        if i == 0:
            strong = _COMMENTS_START.search(t, 0, e)
            if strong:
                segs.append(("body", 0, strong.start()))
                s = strong.end()
            else:
                weak = [b for b in _WEAK_END.finditer(t, 0, e)
                        if len(_UI_JUNK.sub("", t[b.end():e]).strip()) >= MIN_COMMENT_CHARS]
                if not weak:
                    segs.append(("unknown", 0, e))
                    start = m.end()
                    continue
                # the FIRST such marker: a later one may close the comment itself
                segs.append(("body~", 0, weak[0].start()))
                s = weak[0].end()
            lead = _PIECE_LEAD.match(t, s, e)
            if lead:
                s = lead.end()
        else:
            lead = _PIECE_LEAD.match(t, s, e)
            if lead:
                s = lead.end()
        piece = t[s:e]
        segs.append(("staff" if _STAFF.search(piece[:80]) else "comment", s, e))
        start = m.end()
    segs.append(("tail", start, len(t)))
    return t, segs


def numbers_in(piece: str) -> set[str]:
    return {norm_chassis(tok) for tok in _TOKEN.findall(piece)}


def _identifier_like(piece: str) -> int:
    """How many numbers in the piece could be a chassis or a plate serial
    (phones do not count: an owner signs with one)."""
    n = 0
    for tok in _TOKEN.findall(_PHONE.sub(" ", piece)):
        if sum(ch.isdigit() for ch in tok) >= MIN_DIGITS:
            n += 1
    return n


def says_loss(piece: str) -> bool:
    """Loss wording in the writer's own words, not in a group's name."""
    piece = _HASHTAG.sub(" ", _SHARE_FOOTER.sub(" ", piece))
    return bool(LOSS_MARK.search(_GROUP_NAME.sub(" ", piece)))


_NAME_NOISE = re.compile(
    r"^(?:\s*(?:Shared post from|Edited|View (?:all )?\d+ repl(?:y|ies)|Anonymous participant))+\s*")


def author_of(t: str) -> str:
    """How a stored post or a comment begins: the writer's name."""
    return re.sub(r"\s+", " ", _NAME_NOISE.sub("", t[:160]))[:40].strip()


def same_writer(a: str, b: str) -> bool:
    """Do two texts begin with the same name? Then a claim and a "found" entry
    are one person's two posts (their comment and their own list of losses),
    not a sighting. At least two whole words and SAME_WRITER_CHARS characters
    in common, so that two people called محمد are not one."""
    n = 0
    for x, y in zip(a, b):
        if x != y:
            break
        n += 1
    common = a[:n]
    if n < len(a) and n < len(b) and not common.endswith(" "):
        common = common.rsplit(" ", 1)[0] if " " in common else ""
    return len(common.strip()) >= SAME_WRITER_CHARS and len(common.split()) >= 2


def context(t: str, pos: int, length: int) -> str:
    """The words around a number: equal for two copies of one text."""
    return re.sub(r"\s+", " ", t[max(0, pos - 30):pos + length + 15]).strip()


def find_token(t: str, raw, norm: str) -> int:
    """Where the number stands in the folded text, or -1. The number as the
    lane stored it first, then its normalized form."""
    for needle in (_fold(raw).strip(), norm, norm.lstrip("0")):
        if needle and len(needle) >= 4:
            m = re.search(r"(?<![0-9A-Za-z])" + re.escape(needle) + r"(?![0-9A-Za-z])", t, re.I)
            if m:
                return m.start()
    return -1


# ----------------------------------------------------------------- claims --
def claims_in_post(text, rows: list[dict]) -> list[dict]:
    """The rows of one post that are an owner asking for their car.

    `rows`: the post's vehicle rows (dicts with chassis, chassis_norm,
    model_key, description ...). Returns one dict per claimed number:
    {chassis, kind, excerpt, row}.
    """
    by_norm: dict[str, dict] = {}
    for r in rows:
        if eligible(r.get("chassis_norm")):
            by_norm.setdefault(r["chassis_norm"], r)
    if not by_norm:
        return []
    t, segs = split_post(text)
    out: list[dict] = []

    def claim(c: str, kind: str, excerpt: str | None = None) -> None:
        pos = find_token(t, by_norm[c].get("chassis"), c)
        keep = [c, _fold(by_norm[c].get("chassis")).strip()]
        if excerpt is None:
            excerpt = cut(t, pos - 80, pos + 60).strip() if pos >= 0 else ""
            shown_ = shown_cut(t, pos - 80, pos + 60, keep).strip() if pos >= 0 else ""
        else:
            # the reader must SEE the number: in a long piece, the 500
            # characters around it, not the first 500
            at = find_token(excerpt, by_norm[c].get("chassis"), c)
            lo = 0 if at < 250 else at - 250
            shown_ = shown_cut(excerpt, lo, lo + 500, keep)
        out.append({"chassis": c, "kind": kind, "row": by_norm[c], "excerpt": excerpt,
                    "shown": shown_,
                    "ctx": context(t, pos, len(c)) if pos >= 0 else "",
                    "author": author_of(excerpt if kind == "comment" else t)})

    if is_loss_list(t):
        for c in by_norm:
            claim(c, "loss list")
        return out

    seen: set[str] = set()
    for c, r in by_norm.items():        # a row a human already labelled as the owner's
        if (r.get("description") or "").startswith(OWNER_NOTES):
            seen.add(c)
            claim(c, "labelled by hand")
    for kind, s, e in segs:
        piece = t[s:e].strip()
        if kind == "comment":
            if len(piece) > MAX_COMMENT_CHARS or FOUND_MARK.search(piece):
                continue
        elif kind in BODY:
            if (len(piece) > MAX_POST_CHARS or len(rows) > MAX_CLAIM_NUMBERS
                    or not says_loss(piece) or FOUND_MARK.search(piece)):
                continue
        else:
            continue
        if not 0 < _identifier_like(piece) <= MAX_CLAIM_NUMBERS:
            continue
        for c in numbers_in(piece) & by_norm.keys():
            if c not in seen:
                seen.add(c)
                claim(c, "comment" if kind == "comment" else "post", piece)
    return out


# ---------------------------------------------------------- found entries --
def found_entry(text, row: dict, n_rows: int) -> dict | None:
    """This row as a car somebody holds, or None.

    The number must stand in the post's own text (not a comment under it), in
    a post that is a list or says found, and that is not a list of losses.
    """
    c = row.get("chassis_norm") or ""
    if (row.get("description") or "").startswith(OWNER_NOTES):
        return None
    t, segs = split_post(text)
    if is_loss_list(t):
        return None
    pos = find_token(t, row.get("chassis"), c)
    if pos < 0:
        return None
    seg = next(((k, s, e) for k, s, e in segs if s <= pos < e), None)
    if not seg or seg[0] not in BODY:
        return None
    body = t[seg[1]:seg[2]]
    head = body[:300]
    listing = n_rows >= MIN_LIST_ROWS
    said_found = bool(FOUND_MARK.search(body))
    if not listing and not said_found:
        return None
    # "موجود سيارات للبيع": available FOR SALE. Sale wording is never cancelled
    # by a holding word next to it.
    if row.get("status") == "for_sale" or _FOR_SALE.search(head):
        return None
    if not listing and FIRST_PERSON.search(body) and says_loss(body):
        return None             # "انا صاحبها ... سرقت مني": another owner's loss report
    if _REPORTS_HEAD.search(head) or (_LOSS_HEAD.search(head) and not HOLD_MARK.search(head)):
        return None
    if (not HOLD_MARK.search(body)
            and len(LOSS_MARK.findall(_GROUP_NAME.sub(" ", _HASHTAG.sub(" ", body)))) >= LOSS_LISTING_WORDS):
        return None
    excerpt = cut(t, pos - 250, pos + len(c) + 250)
    head120 = re.sub(r"\s+", " ", cut(body, 0, 120)).strip()
    keep = [c, _fold(row.get("chassis")).strip()]
    return {"ctx": context(t, pos, len(c)), "author": author_of(t), "excerpt": excerpt,
            "head": head120, "listing": listing, "inferred": seg[0] == "body~",
            # the same two pieces as a READER gets them (see `shown_cut`)
            "shown": shown_cut(t, pos - 250, pos + len(c) + 250, keep),
            # line breaks kept: the mask reads them (a heading line, then list rows)
            "head_shown": shown_cut(body, 0, 120, keep).strip(),
            # what a reader is shown of THIS post: an approval is given to it,
            # not to another post that happens to print the same line
            # every word of the post's own text counts: a line added at the end
            # ("تم تسليم هذه العربة") is another post as far as an approval goes
            "fp": hashlib.sha1(f"{body}\x1f{excerpt}".encode()).hexdigest()[:16]}


# Body-type keys ("pickup (بوكس)") name a shape, not a model. A shape cannot
# contradict a model of that shape ("بوكس" and Hilux), but it does contradict
# a model of another one ("بوكس 83" and an i10: measured 2026-12-17, two of a
# sample of fourteen candidates were exactly that).
_SHAPES = {
    "pickup (بوكس)": "pickup", "light truck (دفار)": "truck", "truck (لوري)": "truck",
    "van/minibus (شريحة)": "van", "minivan (امجاد)": "van", "bus (حافلة)": "van",
    "sedan (صالون)": "car",
    "toyota hilux": "pickup", "hyundai porter": "truck",
    "toyota hiace": "van", "hyundai grace": "van", "hyundai starex": "van", "hyundai h1": "van",
    "rickshaw": "rickshaw",
    "toyota land cruiser": "4x4", "nissan patrol": "4x4", "mitsubishi pajero": "4x4",
    "toyota fortuner": "4x4", "hyundai tucson": "4x4", "hyundai santa fe": "4x4",
    "kia sportage": "4x4", "toyota rav4": "4x4", "renault duster": "4x4",
    "daihatsu terios": "4x4", "hyundai creta": "4x4",
}
# Shapes a compiler may write for one and the same vehicle: a Land Cruiser
# pickup is "بوكس", and a small SUV is often listed under "صالون".
_SHAPES_MAY_MEET = {frozenset(("pickup", "4x4")), frozenset(("car", "4x4")),
                    frozenset(("pickup", "truck"))}


def _shape(key: str) -> str:
    return _SHAPES.get(key) or ("car" if "(" not in key else "")


def model_relation(claim_keys: set, found_keys: set) -> str:
    """'agree', 'conflict' or 'unknown'. Nothing contradicts a missing model.
    Two different models contradict; a body-type word contradicts only a
    vehicle of another shape."""
    a = {k for k in claim_keys if k}
    b = {k for k in found_keys if k}
    if not a or not b:
        return "unknown"
    if a & b:
        return "agree"
    if not any("(" in k for k in a | b):
        return "conflict"
    for x in a:
        for y in b:
            sx, sy = _shape(x), _shape(y)
            if not sx or not sy or sx == sy or frozenset((sx, sy)) in _SHAPES_MAY_MEET:
                return "unknown"
    return "conflict"


# ------------------------------------------------------------------- scan --
def _rows_of(conn, post_id: int) -> list[dict]:
    cur = conn.execute(
        "SELECT id, post_id, make, model, color, year, chassis, chassis_norm, status, "
        "contact, description, model_key FROM vehicles WHERE post_id = ?", (post_id,))
    cols = [d[0] for d in cur.description]
    return [dict(zip(cols, r)) for r in cur]


def _claim_posts(conn):
    """(id, source, url, text, seen_at) of every post that could hold a claim:
    it has stored vehicles, and it has comments, loss wording or a loss list."""
    noted = {r[0] for r in conn.execute(
        "SELECT DISTINCT post_id FROM vehicles WHERE "
        + " OR ".join("description LIKE ?" for _ in OWNER_NOTES),
        [n + "%" for n in OWNER_NOTES])}
    cur = conn.execute(
        "SELECT p.id, p.source, p.url, p.text, p.seen_at FROM posts p "
        "WHERE p.text IS NOT NULL AND p.extracted = 1 "
        "AND EXISTS (SELECT 1 FROM vehicles v WHERE v.post_id = p.id)")
    for pid, source, url, text, seen_at in cur:
        # every door `claims_in_post` has: a comment, loss wording, a row a
        # human labelled, a list of loss reports
        if pid in noted or "Reply" in text or LOSS_MARK.search(text) or is_loss_list(text):
            yield pid, source, url, text, seen_at


def collect_claims(conn) -> dict[str, list[dict]]:
    """Every claim in the corpus, by normalized chassis."""
    out: dict[str, list[dict]] = {}
    for pid, source, url, text, seen_at in _claim_posts(conn):
        rows = _rows_of(conn, pid)
        for c in claims_in_post(text, rows):
            r = c["row"]
            out.setdefault(c["chassis"], []).append({
                "post_id": pid, "kind": c["kind"], "excerpt": c["excerpt"],
                "shown": c["shown"], "ctx": c["ctx"],
                "author": c["author"],
                "source": source, "url": url, "seen_at": (seen_at or "")[:10],
                "model_key": r.get("model_key"), "color": r.get("color"),
                "year": r.get("year")})
    return out


def _watched(watches) -> list[str]:
    out = []
    for w in watches:
        qn, _ = watchlib.readings(w["identifier"])
        if qn and len(qn) >= 5:
            out.append(qn)
    return out


def has_watch(chassis: str, watched: list[str]) -> bool:
    return any(chassis == w or chassis.endswith(w) or w.endswith(chassis) for w in watched)


def _keys_for(chassis: str) -> list[tuple[str, str]]:
    """(stored number to look up, how it relates to the claim)."""
    keys = [(chassis, "exact")]
    for n in TAIL_LENGTHS:
        tail = chassis[-n:]
        if n < len(chassis) and tail.isdigit():
            keys.append((tail, "tail"))
    return keys


def scan(conn, watches=None) -> list[dict]:
    """Every candidate: an owner's claim whose number also stands in a found
    list, with no model contradiction and no standing watch."""
    watches = watchlib.load_watches() if watches is None else watches
    watched = _watched(watches)
    claims = collect_claims(conn)
    n_rows = functools.lru_cache(maxsize=4096)(
        lambda pid: conn.execute("SELECT count(*) FROM vehicles WHERE post_id = ?",
                                 (pid,)).fetchone()[0])
    text_of = functools.lru_cache(maxsize=1024)(
        lambda pid: tuple(conn.execute(
            "SELECT text, source, url, seen_at FROM posts WHERE id = ?", (pid,)).fetchone()))
    stats = {"claims": len(claims), "watched": 0, "no_found": 0, "conflict": 0}
    out = []
    for chassis, cl in claims.items():
        if has_watch(chassis, watched):
            stats["watched"] += 1
            continue
        claim_posts = {c["post_id"] for c in cl}
        claim_ctxs = {c["ctx"] for c in cl if c["ctx"]}
        claim_authors = {c["author"] for c in cl if c["author"]}
        low_serial = len(chassis.lstrip("0")) < MIN_SIGNIFICANT
        entries: list[dict] = []
        dropped_conflict = False
        for key, how in _keys_for(chassis):
            cur = conn.execute(
                "SELECT id, post_id, chassis, chassis_norm, status, description, model_key "
                "FROM vehicles WHERE chassis_norm = ? ORDER BY post_id DESC", (key,))
            cols = [d[0] for d in cur.description]
            seen_posts: set[int] = set()
            for r in cur:
                row = dict(zip(cols, r))
                pid = row["post_id"]
                if pid in claim_posts or pid in seen_posts:
                    continue
                if len(seen_posts) >= MAX_FOUND_POSTS:
                    break
                seen_posts.add(pid)
                text, source, url, seen_at = text_of(pid)
                fe = found_entry(text, row, n_rows(pid))
                if not fe or fe["ctx"] in claim_ctxs:      # the same text again is no sighting
                    continue
                # Each claim is compared on its own: two people may have
                # written one short number, and the Hilux owner has no part
                # in a match between an Accent and an Accent.
                rels = {c["post_id"]: model_relation({c["model_key"]}, {row["model_key"]})
                        for c in cl}
                need_agree = how == "tail" or low_serial
                fits = sorted(p for p, r in rels.items()
                              if r == "agree" or (r == "unknown" and not need_agree))
                if not fits:
                    dropped_conflict = dropped_conflict or "conflict" in rels.values()
                    continue
                rel = "agree" if any(rels[p] == "agree" for p in fits) else "unknown"
                entries.append(dict(fe, post_id=pid, how=how, model=rel, stored=key,
                                    model_key=row["model_key"], source=source, url=url,
                                    seen_at=(seen_at or "")[:10], for_claims=fits,
                                    # begins with the claimant's name: maybe their own
                                    # other post. Not proof (names share their first
                                    # words), so it is shown to the reader, not dropped.
                                    same_name=any(same_writer(a, fe["author"])
                                                  for a in claim_authors)))
        if not entries:
            stats["conflict" if dropped_conflict else "no_found"] += 1
            continue
        lists: dict[str, dict] = {}
        for e in sorted(entries, key=lambda e: (e["seen_at"], e["post_id"]), reverse=True):
            first = lists.setdefault(e["ctx"], dict(e, copies=0, members=[]))
            first["copies"] += 1
            if len(first["members"]) < MAX_MEMBERS:
                first["members"].append({k: e[k] for k in MEMBER_KEYS})
        found = sorted(lists.values(), key=lambda f: f["same_name"])     # stable: doubtful ones last
        solid = [f for f in found if not f["same_name"]]
        exact_agree = any(f["how"] == "exact" and f["model"] == "agree" for f in solid)
        strength = ("strong" if exact_agree and len(chassis) >= 7 else
                    "good" if exact_agree or any(f["model"] == "agree" for f in solid) else
                    "possible")
        fitting = {p for f in found for m in f["members"] for p in m["for_claims"]}
        by_post: dict[int, dict] = {}
        for c in sorted(cl, key=lambda c: c["seen_at"]):
            if c["post_id"] in fitting:
                by_post.setdefault(c["post_id"], c)
        out.append({"chassis": chassis, "strength": strength,
                    "claims": list(by_post.values())[:8], "claim_posts": len(by_post),
                    "found": found[:8], "found_lists": len(found),
                    "newest_found": max(f["seen_at"] for f in found),
                    "newest_claim": max(c["seen_at"] or "" for c in by_post.values())})
    # Read order (owner, 2026-12-18): the owner who wrote most RECENTLY first.
    # An old plea has most likely been answered already; a fresh one is where
    # a reply still helps. Within one month: strength, then the newest list.
    rank = {"strong": 0, "good": 1, "possible": 2}
    out.sort(key=lambda c: c["newest_found"], reverse=True)
    out.sort(key=lambda c: rank[c["strength"]])
    out.sort(key=lambda c: c["newest_claim"][:7], reverse=True)
    stats["candidates"] = len(out)
    log(f"scan: {stats}")
    LAST_SCAN.clear()
    LAST_SCAN.update(stats)
    return out


def save_candidates(cands: list[dict]) -> None:
    write_text_atomic(CANDIDATES, json.dumps(
        {"generated_at": datetime.datetime.now().isoformat(timespec="seconds"),
         "candidates": cands}, ensure_ascii=False, indent=1))


def load_candidates() -> list[dict]:
    try:
        return json.loads(CANDIDATES.read_text(encoding="utf-8")).get("candidates", [])
    except (OSError, json.JSONDecodeError, AttributeError):
        return []


# --------------------------------------------------------------- verdicts --
SHOWN = 3                  # claims and found entries a reader is shown at once
CLOSED_FOR_GOOD = ("told", "closed")
MACHINE = "claude-auto"
TOLD_SOURCE = "owner's own post matched to a found list"


class VerdictKept(Exception):
    """A machine reading was not stored: a person's decision, or a newer
    verdict than the one the reading started from, stands instead."""


def load_reviewed() -> dict[str, dict]:
    """Verdicts by chassis. `data/lostfound_reviewed.json` is a list of

        {chassis, verdict, note, by, at, conf,
         found_ctxs, claim_posts,     every list line and claim post a reader was shown
         pairs,                       a match: [{claim, found, fp, ctx}]: ONE owner post with ONE
                                      found post (its id AND the fingerprint of its text as read)
         told_claims,                 owner posts whose writer a person has told
         hand_no_ctxs, hand_no_claims what a PERSON rejected; no machine reading approves it}

    Missing file = nothing yet; a damaged one raises and is left as it is."""
    rows = read_json(REVIEWED, [])
    if not isinstance(rows, list):
        raise ValueError(f"{REVIEWED} is not a list")
    return {r["chassis"]: r for r in rows if r.get("chassis")}


def shown(cand: dict, r: dict | None = None) -> tuple[list[dict], list[dict]]:
    """(claims, found entries) a machine reader is shown: SHOWN of each, those
    no reader has seen first, so every reading covers something new."""
    r = r or {}
    seen_c, seen_f = set(r.get("claim_posts") or []), set(r.get("found_ctxs") or [])
    claims = sorted(cand["claims"], key=lambda c: c["post_id"] in seen_c)       # stable
    found = sorted(cand["found"], key=lambda f: f["ctx"] in seen_f)
    return claims[:SHOWN], found[:SHOWN]


def _pair(claim_post: int, found: dict) -> dict:
    """One approved pair as it is stored: the owner post, the found post (id
    and fingerprint), and where that post is, so that what was approved can
    be recorded as told whatever a later scan holds."""
    return {"claim": claim_post, "found": found["post_id"], "fp": found["fp"],
            "ctx": found["ctx"], "found_url": found.get("url"),
            "found_source": found.get("source"), "found_seen_at": found.get("seen_at")}


def pair_of(cand: dict, claim_post: int, found_post: int) -> dict:
    """The pair (owner post, one post of a found list) as it is stored, or
    LookupError / ValueError when the candidate does not hold it."""
    if not any(c["post_id"] == claim_post for c in cand["claims"]):
        raise LookupError(f"post {claim_post} is not an owner post of {cand['chassis']}")
    for f in cand["found"]:
        for m in f["members"]:
            if m["post_id"] == found_post:
                if claim_post not in m["for_claims"]:
                    raise ValueError(f"post {claim_post} and post {found_post} contradict "
                                     f"each other on the model")
                return _pair(claim_post, dict(f, **m))
    raise LookupError(f"post {found_post} is not a found entry of {cand['chassis']}")


def set_reviewed(chassis: str, verdict: str, note: str = "", by: str = "hand",
                 found_ctxs=(), claim_posts=(), pairs=(), conf=None, expect_at=...,
                 lapsed: bool = False, keep_pairs=()) -> dict:
    """Store a verdict on the evidence in `found_ctxs` / `claim_posts`.

    "match" needs `pairs`: it is given to named pairs and to nothing else.

    A machine (`by` starting with MACHINE) may not replace
      * anything, when the stored verdict is not the one its reading started
        from (`expect_at`): a person, or another run, decided meanwhile;
      * "told" or "closed", ever;
      * a person's verdict, unless it read a list line or a claim post that
        person never saw, or that verdict was a match whose pairs the
        candidate no longer holds (`lapsed`). It raises VerdictKept instead.
    `expect_at` binds ANY writer to the verdict it started from.

    `keep_pairs`: pairs of the stored match that the candidate still holds.
    A machine re-reading (one owner's list changed) never removes them, nor
    the pairs of an owner who was already told: it only adds pairs or drops
    the ones that lapsed, and the verdict stays "match" while an approved
    owner is still to be told.
    And it never approves what a person rejected: such pairs are dropped, and
    a match left with no pair is stored as "unclear".
    """
    pairs = [dict(p) for p in pairs]
    if verdict == "match" and not pairs:
        raise ValueError("a match must name its pairs (owner post, found post)")
    machine = by.startswith(MACHINE)
    with locked(REVIEWED):
        rows = load_reviewed()
        old = rows.get(chassis) or {}
        seen_f, seen_c = set(old.get("found_ctxs") or []), set(old.get("claim_posts") or [])
        no_f, no_c = set(old.get("hand_no_ctxs") or []), set(old.get("hand_no_claims") or [])
        if expect_at is not ... and old.get("at") != expect_at:
            raise VerdictKept(f"{chassis}: the verdict changed meanwhile "
                              f"(now {old.get('verdict')!r} by {old.get('by')})")
        if machine:
            if old.get("verdict") in CLOSED_FOR_GOOD:
                raise VerdictKept(f"{chassis}: already {old['verdict']}")
            if (old.get("by") == "hand" and not set(found_ctxs) - seen_f
                    and not set(claim_posts) - seen_c
                    and not (lapsed and old.get("verdict") == "match")):
                raise VerdictKept(f"{chassis}: a person said {old.get('verdict')!r} on this evidence")
            pairs = [p for p in pairs if p["ctx"] not in no_f and p["claim"] not in no_c]
            if verdict == "match" and not pairs:
                verdict, note = "unclear", "only pairs a person had rejected: " + note
        else:
            if verdict in ("different car", "not found list"):
                no_f |= set(found_ctxs)
            elif verdict == "not owner post":
                no_c |= set(claim_posts)
            elif verdict == "match":            # the person's own later word wins
                no_f -= {p["ctx"] for p in pairs}
                no_c -= {p["claim"] for p in pairs}
        told = set(old.get("told_claims") or [])
        if machine:
            same = [(p["claim"], p["found"], p["fp"]) for p in keep_pairs]
            kept = [p for p in old.get("pairs") or []
                    if p["claim"] in told or (p["claim"], p.get("found"), p["fp"]) in same]
            final = kept + [p for p in (pairs if verdict == "match" else []) if p not in kept]
            if {p["claim"] for p in final} - told and verdict != "match":
                # the reading settled nothing new, and an approval still stands
                verdict, by, conf = "match", old.get("by") or by, old.get("conf")
                note = f"{old.get('note') or ''} | re-read, nothing added: {note}"
        elif verdict == "match":
            final = pairs
        else:
            final = old.get("pairs") or [] if verdict in CLOSED_FOR_GOOD else []
        rec = {"chassis": chassis, "verdict": verdict, "note": mask_phones(note)[:400], "by": by,
               "conf": conf, "at": datetime.datetime.now().isoformat(timespec="microseconds"),
               "found_ctxs": sorted(seen_f | set(found_ctxs)),
               "claim_posts": sorted(seen_c | set(claim_posts)),
               "pairs": final,
               "told_claims": sorted(told),
               "hand_no_ctxs": sorted(no_f), "hand_no_claims": sorted(no_c)}
        rows[chassis] = rec
        write_text_atomic(REVIEWED, json.dumps(list(rows.values()), ensure_ascii=False, indent=1))
        return rec


def approved(cand: dict, r: dict | None) -> list[tuple[dict, list[dict]]]:
    """[(owner post, [found posts approved FOR THAT OWNER])] for the pairs a
    match was given to and that the candidate still holds.

    A found post is the very post that was read: the same post id AND the
    same text (fingerprint). A newer copy of its line is another post. When
    the approved post is gone from the candidate, nothing stands in for it:
    the pair is not here and the candidate is read again. Each owner keeps
    their own found posts: two people who wrote one short number never share
    a list that was approved for the other."""
    out: dict[int, tuple[dict, list[dict]]] = {}
    for p in (r or {}).get("pairs") or []:
        claim = next((c for c in cand["claims"] if c["post_id"] == p["claim"]), None)
        group = next((f for f in cand["found"] if f["ctx"] == p["ctx"]), None)
        member = next((m for m in (group or {}).get("members", [])
                       if m["post_id"] == p.get("found") and m["fp"] == p["fp"]
                       and p["claim"] in m["for_claims"]), None)
        if claim and member:
            entry = dict(group, **member)
            mine = out.setdefault(claim["post_id"], (claim, []))[1]
            if all(x["post_id"] != entry["post_id"] for x in mine):
                mine.append(entry)
    return list(out.values())


def needs_reading(cand: dict, reviewed: dict) -> bool:
    """Not judged yet; or the evidence the verdict was given on is no longer
    what the candidate holds."""
    r = reviewed.get(cand["chassis"])
    if not r:
        return True
    if r["verdict"] in CLOSED_FOR_GOOD:
        return False
    if r["verdict"] == "match":
        # Stands while every owner still to be told has a pair the candidate
        # holds. An owner who was told already does not keep it "read" for
        # another one whose list changed.
        owed = {p["claim"] for p in r.get("pairs") or []} - set(r.get("told_claims") or [])
        return bool(owed - {claim["post_id"] for claim, _ in approved(cand, r)})
    new_claims = {c["post_id"] for c in cand["claims"]} - set(r.get("claim_posts") or [])
    if r["verdict"] == "not owner post":    # about the owner side: another list changes nothing
        return bool(new_claims)
    return bool(new_claims or {f["ctx"] for f in cand["found"]} - set(r.get("found_ctxs") or []))


def evidence(cand: dict, r: dict | None = None) -> dict:
    """What a reader needs. Phones are masked in every text: the reader
    judges text, and must never be handed a way to reach anybody."""
    claims, found = shown(cand, r)
    keep = [cand["chassis"]] + [f["stored"] for f in found]
    return {
        "number": cand["chassis"],
        "owner_side": [{"id": f"A{i}", "where": c["kind"], "date": c["seen_at"],
                        "model_read_by_the_registry": c["model_key"],
                        "text": mask_phones(c["shown"], keep)}
                       for i, c in enumerate(claims, 1)],
        "owner_side_posts": cand["claim_posts"],
        "found_side": [{"id": f"B{i}", "date": f["seen_at"], "copies": f["copies"],
                        "matched_as": f["how"], "stored_number": f["stored"],
                        "model_read_by_the_registry": f["model_key"],
                        "is_a_list_of_8_or_more_vehicles": f["listing"],
                        "begins_with_the_same_name_as_the_owner_text": bool(f.get("same_name")),
                        "end_of_post_was_inferred": bool(f.get("inferred")),
                        "start_of_post": mask_phones(f["head_shown"], keep),
                        "text_around_the_number": mask_phones(f["shown"], keep)}
                       for i, f in enumerate(found, 1)],
        "found_side_distinct_lists": cand["found_lists"],
    }


PROMPT = """You are checking ONE automated pairing for a free lost-car registry in Sudan. A rule found the same chassis number on two sides of the scraped Facebook/Telegram corpus: (A) `owner_side`: texts it believes were written by the car's OWNER, who is looking for it; (B) `found_side`: entries it believes are a FOUND / held / impounded car in a recovery list. If both readings are right, the owner should be told. Read the evidence like a careful human and choose exactly one:

- "owner match": an A text is somebody looking for THEIR OWN missing vehicle (a comment giving their car and chassis under a search post, a "مفقود / سرقت / نهبت" post, a line of a loss-report list), AND a B entry lists the same number as a vehicle that someone HAS (حصر, كشف, موجودات, لقيناها, موجود, الحوش), AND the vehicle types do not contradict each other. You MUST then name each such pair in `pairs`, e.g. [{"owner": "A1", "found": "B2"}]. Only the pairs you name are approved: an A or a B you do not name is treated as NOT matching. Name a pair only if you checked that A text against that B entry.
- "not an owner post": no A text is an owner asking. They are found posts ("موجود ... على صاحبها الاتصال"), an office, admin or broker announcing cars, for-sale ads, or pasted lists.
- "not a found list": no B entry is a held car. They are lists of loss reports (بلاغات, "تعال الخاص أسلمك رقم المالك"), another seeker's comment, a for-sale ad or list (للبيع), or a repost of A itself.
- "different car": a concrete contradiction between the two sides: different vehicle type or make, a plate on one side and a chassis on the other, or B's number is only part of a longer number.
- "unclear": the excerpts cannot settle it.

Rules: 0. `begins_with_the_same_name_as_the_owner_text: true` means B may be the SAME PERSON's other post (their own list of losses): do not pair it unless B plainly says the cars are held. `end_of_post_was_inferred: true` means the line may be a COMMENT under the list, not a line of it: pair it only if it reads as one more line of the list. 1. Copies of one list are not independent evidence. 2. `matched_as: tail` means B prints only the last digits of A's longer number: accept it only when the vehicle type clearly agrees. 3. A short number (6 digits) shared by a pickup and a saloon is two cars. 4. Be conservative about "owner match"; "unclear" is an acceptable answer and a human will look. 5. Never speculate about people and never mention or infer contact details.

Answer with JSON: {"verdict": one of the five strings, "pairs": [] unless the verdict is "owner match", "confidence": 0.0-1.0, "reason": at most 300 characters, in English, quoting the decisive Arabic words or numbers}.

EVIDENCE (JSON):
"""

SCHEMA = json.dumps({
    "type": "object",
    "properties": {"verdict": {"type": "string", "enum": list(VERDICTS_OK)},
                   "pairs": {"type": "array", "items": {
                       "type": "object",
                       "properties": {"owner": {"type": "string"}, "found": {"type": "string"}},
                       "required": ["owner", "found"]}},
                   "confidence": {"type": "number"},
                   "reason": {"type": "string"}},
    "required": ["verdict", "confidence", "reason"]})

_STORE_AS = {"owner match": "match", "not an owner post": "not owner post",
             "not a found list": "not found list", "different car": "different car",
             "unclear": "unclear"}


def _named_pairs(v: dict, claims: list[dict], found: list[dict]) -> list[dict]:
    """The pairs the reader named, as stored pairs. A pair that names nothing
    it was shown, or that the model rule had already ruled out, is dropped."""
    out = []
    named = v.get("pairs")
    for p in named if isinstance(named, list) else []:
        try:
            a, b = str(p["owner"]).strip().upper(), str(p["found"]).strip().upper()
            ia, ib = int(a[1:]), int(b[1:])
        except (KeyError, TypeError, ValueError):
            continue
        if not (a.startswith("A") and b.startswith("B")
                and 1 <= ia <= len(claims) and 1 <= ib <= len(found)):
            continue
        claim, f = claims[ia - 1], found[ib - 1]
        if claim["post_id"] in f["for_claims"]:
            pair = _pair(claim["post_id"], f)
            if pair not in out:
                out.append(pair)
    return out


def judge(cands: list[dict], limit: int, ask=None, min_confidence: float = 0.7,
          dry_run: bool = False, cfg: dict | None = None) -> dict:
    """Have Claude read up to `limit` candidates that need it. Returns counts
    and the chassis of every new match. A "match" below `min_confidence`, or
    one that names no valid pair, is stored as unclear. Nothing here tells
    anybody anything."""
    if ask is None:
        from . import verify
        cfg = verify._cfg() if cfg is None else cfg

        def ask(ev, cfg):
            return verify.ask_claude(ev, cfg, prompt=PROMPT, schema=SCHEMA,
                                     verdicts=VERDICTS_OK)
    reviewed = load_reviewed()
    waiting = [c for c in cands if needs_reading(c, reviewed)]
    todo = waiting[:max(0, limit)]
    stats = {"read": 0, "failed": 0, "kept": 0, "matches": [], "waiting": len(waiting) - len(todo)}
    for cand in todo:
        before = reviewed.get(cand["chassis"]) or {}
        claims, found = shown(cand, before)
        try:
            v = ask(evidence(cand, before), cfg)
            verdict, conf = v["verdict"], float(v.get("confidence") or 0)
            stored = _STORE_AS[verdict] if conf >= min_confidence else "unclear"
        except Exception as e:
            stats["failed"] += 1
            log(f"FAILED {cand['chassis']}: {mask_phones(str(e))[:300]}")
            if stats["failed"] >= 3:          # the login expired or the limit is hit
                log("three failures in one run: stopping, the rest waits for the next run")
                break
            continue
        stats["read"] += 1
        reason = mask_phones(v.get("reason") or "")
        pairs = _named_pairs(v, claims, found) if stored == "match" else []
        if stored == "match" and not pairs:
            stored, reason = "unclear", "said match but named no valid pair: " + reason
        log(f"{cand['chassis']} [{cand['strength']}] -> {verdict} ({conf:.2f}) "
            f"stored as {stored}{' (dry run)' if dry_run else ''}, {len(pairs)} pair(s): {reason[:140]}")
        if dry_run:
            continue
        try:
            rec = set_reviewed(cand["chassis"], stored, reason, by=f"{MACHINE} ({v.get('model')})",
                               found_ctxs=[f["ctx"] for f in found],
                               claim_posts=[c["post_id"] for c in claims],
                               pairs=pairs, conf=conf, expect_at=before.get("at"),
                               # a match (a person's too) whose posts are gone decides nothing now
                               lapsed=before.get("verdict") == "match",
                               keep_pairs=[_pair(claim["post_id"], f)
                                           for claim, fs in approved(cand, before) for f in fs])
        except VerdictKept as e:
            stats["kept"] += 1
            log(f"not stored: {e}")
            continue
        try:
            VERDICTS.parent.mkdir(parents=True, exist_ok=True)
            with VERDICTS.open("a", encoding="utf-8") as fh:
                fh.write(json.dumps({"at": datetime.datetime.now().isoformat(timespec="seconds"),
                                     "chassis": cand["chassis"], "strength": cand["strength"],
                                     "verdict": dict(v, reason=reason), "stored": rec["verdict"],
                                     "pairs": rec["pairs"]}, ensure_ascii=False) + "\n")
        except OSError as e:
            log(f"verdict log not written: {e}")
        if rec["verdict"] == "match":
            stats["matches"].append(cand["chassis"])
    return stats


# ----------------------------------------------------------------- report --
def compose_reply(cand: dict) -> str:
    """A reply the OPERATOR may post under the owner's own comment or post.
    `cand` is a view as `matches` returns it: ONE owner post and the found
    posts approved for it.

    Same rules as a lead to a registrant: say where the number appeared, that
    it is a possibility, that we are not the list's publisher, pay nothing
    before seeing the car, tell us what happens. The list's text is never
    quoted (it carries the publisher's phone)."""
    from . import notify
    f = cand["found"][0]
    where = notify._source_label(f.get("source"), "ar")
    link = f"الرابط: {f['url']}" if f.get("url") else "لا يوجد رابط محفوظ؛ ابحث عن الرقم داخل المجموعة نفسها."
    n = len({x["ctx"] for x in cand["found"]})
    lists = "" if n < 2 else f" (وظهر في {n} قوائم مختلفة)"
    return (
        f"السلام عليكم. نحن موقع «عربتي وين؟» المجاني ({notify.SITE}).\n"
        f"الرقم الذي كتبته ({cand['chassis']}) ظهر في قائمة عربات موجودة على {where}"
        f"{' بتاريخ ' + f['seen_at'] if f.get('seen_at') else ''}{lists}.\n{link}\n"
        f"هذا احتمال وليس تأكيداً، ونحن لسنا ناشر القائمة. اطلب من ناشرها صورة العربة "
        f"وصورة رقم الشاسي، ولا تدفع أي مبلغ قبل أن ترى العربة وتتأكد أنها عربتك.\n"
        f"ونرجو أن تخبرنا بما يحدث، سواء وجدتها أم لا. ردّك يساعدنا في مساعدة غيرك.")


def matches(cands: list[dict] | None = None, include_told: bool = False) -> list[tuple[dict, dict]]:
    """(view, stored verdict) for every match still to act on: ONE VIEW PER
    OWNER POST. A view is the candidate holding only that owner post and the
    found posts approved for it, so its report and its reply draft speak to
    one person about their own pairs. Nothing that was not read, and no owner
    the match was not about, is shown or linked as if it had been. Owners who
    were already told are left out unless `include_told`."""
    reviewed = load_reviewed()
    want = ("match", "told") if include_told else ("match",)
    out = []
    for c in load_candidates() if cands is None else cands:
        r = reviewed.get(c["chassis"])
        if not r or r["verdict"] not in want:
            continue
        for claim, found in approved(c, r):
            if include_told or claim["post_id"] not in (r.get("told_claims") or []):
                out.append((dict(c, claims=[claim], claim_posts=1, found=found,
                                 found_lists=len({f["ctx"] for f in found})), r))
    return out


def mark_told(chassis: str, note: str = "", owner_post: int | None = None) -> dict:
    """A PERSON told one owner: the lead enters the ledger and that owner
    post is marked as told (the verdict becomes "told" when every approved
    owner has been).

    It works from the STORED approval (the pairs, with their post ids), not
    from the current candidates: the message was sent on what was approved,
    and a scan since then (a list re-shared sixty times, a post edited) must
    neither change what is recorded nor stop it being recorded.

    Two files change. The whole step runs under one lock, so two calls cannot
    both find the ledger empty; the ledger is written first (a damaged ledger
    stops everything before anything changed) and its entry is found again by
    a retry, which then only completes the verdict; and the verdict is
    updated only if it is still the one this call started from, so a decision
    a person made in between is not overwritten (VerdictKept)."""
    from . import leadlog
    with locked(REVIEWED.with_name(REVIEWED.name + ".told")):
        r = load_reviewed().get(chassis) or {}
        pairs = [p for p in r.get("pairs") or []       # a retry may come after the verdict moved on
                 if r.get("verdict") in ("match", "told") or p["claim"] in (r.get("told_claims") or [])]
        owners = sorted({p["claim"] for p in pairs})
        if owner_post is not None:
            owners = [o for o in owners if o == owner_post]
        if not owners:
            raise LookupError(f"{chassis} is not an approved match"
                              f"{'' if owner_post is None else f' for owner post {owner_post}'}")
        if len(owners) > 1:
            open_ = [o for o in owners if o not in (r.get("told_claims") or [])]
            if len(open_) != 1:
                raise LookupError(f"{chassis} has {len(owners)} approved owner posts "
                                  f"({', '.join(map(str, owners))}): say which one with --owner")
            owners = open_
        owner = owners[0]
        source = f"{TOLD_SOURCE} (owner post {owner})"
        entry = next((e for e in leadlog.load() if e.get("identifier") == chassis
                      and e.get("source") == source), None)
        if not entry:
            cand = next((c for c in load_candidates() if c["chassis"] == chassis), None)
            entry = leadlog.record_sent(
                chassis, "strong" if (cand or {}).get("strength") == "strong" else "possible",
                channel="public reply",
                post_ids=sorted({p["found"] for p in pairs if p["claim"] == owner}),
                source=source, note=note)
        _set_told(chassis, owner, note, r["at"])
        return entry


def _set_told(chassis: str, owner_post: int, note: str, expect_at: str) -> None:
    with locked(REVIEWED):
        rows = load_reviewed()
        r = rows.get(chassis) or {}
        if owner_post in (r.get("told_claims") or []):
            return                                  # a retry: already done
        if r.get("at") != expect_at or r.get("verdict") not in ("match", "told"):
            raise VerdictKept(f"{chassis}: the verdict changed meanwhile (now "
                              f"{r.get('verdict')!r} by {r.get('by')}); the lead IS in the "
                              f"ledger, the verdict was left as it is")
        r["told_claims"] = sorted(set(r.get("told_claims") or []) | {owner_post})
        if {p["claim"] for p in r.get("pairs") or []} <= set(r["told_claims"]):
            r["verdict"] = "told"
        r["at"] = datetime.datetime.now().isoformat(timespec="microseconds")
        r["note"] = (mask_phones(note)[:400] or r.get("note") or "")
        r["by"] = "hand"
        write_text_atomic(REVIEWED, json.dumps(list(rows.values()), ensure_ascii=False, indent=1))


def summary_line(new_matches: list[str], waiting: int) -> str:
    return (f"CarHunt · owners' own posts · {len(new_matches)} new match(es) between an owner's "
            f"lost post and a found list: {', '.join(new_matches[:12])}"
            f"{' …' if len(new_matches) > 12 else ''}\n"
            f"Nobody has been told. Read them: python scripts\\lost_found.py --report"
            + (f"\n{waiting} more candidate(s) wait for a reading." if waiting else ""))
