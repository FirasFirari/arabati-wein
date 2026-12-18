"""Owners' own lost posts matched against found lists (carhunt/lostfound.py).

What these pin:

* a comment under a post is an owner asking; the post's own list is not;
* found wording always wins: "موجود ... من منهوبات الحرب" is a found post;
* a number that stands in a COMMENT under a list is another seeker, never a
  found entry, also when the comment is long and ends in "See less";
* a model contradiction drops the pair, a body-type word cannot contradict;
* a number with a standing watch is left to the watch system;
* the reader's verdict is stored, and a judged pair is not read again unless
  a list that was not there then has appeared.

Synthetic numbers, names and text only: this file is public.
"""
import pytest

from carhunt import db, lostfound
from carhunt import watches as watchlib

FOUND_LIST = ("مكتب الامل حصر جديد عربات موجودة\n"
              "توسان 118204\nاكسنت مضلع 731942\nكليك 220815\nبوكس 440913\n"
              "كورولا 5512077\nافانتي 660318\nسوناتا 771204\nهايس 882615\n")
SEARCH_POST = ("فتش لي عربيتي اي زول فاقد سيارة يرسل نوع السيارة ورقم الشاسي "
               "View more comments سارة احمد 10m اكسنت مضلع ابيض شاسي 731942 Reply Share "
               "خالد عمر كليك شاسي 990001 Reply Share Answer as Tester")


@pytest.fixture()
def env(tmp_path, monkeypatch, test_config):
    monkeypatch.setattr(db, "DB_PATH", tmp_path / "carhunt.db")
    monkeypatch.setattr(db, "LOCK_LOG", tmp_path / "locks.log")
    monkeypatch.setattr(db, "GATE_LOG", tmp_path / "gate.log")
    monkeypatch.setattr(db, "_CFG", test_config)
    for name in ("CANDIDATES", "REVIEWED", "VERDICTS", "LOG"):
        monkeypatch.setattr(lostfound, name, tmp_path / f"lf_{name.lower()}")
    monkeypatch.setattr(watchlib, "WATCHES_JSON", tmp_path / "watches.json")
    monkeypatch.setattr(watchlib, "WATCHES_CSV", tmp_path / "watches.csv")
    db.init()
    return tmp_path


_N = [0]


def post(text, vehicles):
    _N[0] += 1
    pid = db.add_post("facebook:1", f"fb:1:{_N[0]}", f"https://example.org/p/{_N[0]}", text, [])
    db.add_vehicles(pid, vehicles)
    return pid


def link(post_id):
    return db.connect().execute("SELECT url FROM posts WHERE id = ?", (post_id,)).fetchone()[0]


def car(chassis, make=None, model=None, status="found", **kw):
    return dict({"chassis": chassis, "make": make, "model": model, "status": status}, **kw)


def found_list():
    return post(FOUND_LIST, [
        car("118204", "Hyundai", "Tucson"), car("731942", "Hyundai", "Accent"),
        car("220815", "Hyundai", "Click"), car("440913", None, "بوكس"),
        car("5512077", "Toyota", "Corolla"), car("660318", "Hyundai", "Avante"),
        car("771204", "Hyundai", "Sonata"), car("882615", "Toyota", "Hiace")])


def search_post():
    return post(SEARCH_POST, [car("731942", "Hyundai", "Accent"),
                              car("990001", "Hyundai", "Click")])


# ---------------------------------------------------------------- segments --
def test_a_post_without_comments_is_one_body():
    t, segs = lostfound.split_post("بوكس ابيض شاسي 440913 مفقود")
    assert segs == [("body", 0, len(t))]


def test_comments_are_cut_from_the_post_above_them():
    t, segs = lostfound.split_post(SEARCH_POST)
    kinds = [k for k, _, _ in segs]
    assert kinds == ["body", "comment", "comment", "tail"]
    first = t[segs[1][1]:segs[1][2]]
    assert "731942" in first and "فتش لي" not in first


def test_a_long_first_comment_is_not_swallowed_by_the_body():
    text = ("حصر عربات موجودة توسان 118204 See less "
            "سارة احمد اكسنت شاسي 731942 والله تعبنا See less Reply Share")
    t, segs = lostfound.split_post(text)
    assert [k for k, _, _ in segs][:2] == ["body~", "comment"]       # the end is inferred
    assert "731942" in t[segs[1][1]:segs[1][2]] and "731942" not in t[segs[0][1]:segs[0][2]]


def test_no_marker_between_body_and_first_comment_is_unknown():
    _, segs = lostfound.split_post("نص بلا فاصل شاسي 731942 Reply Share")
    assert segs[0][0] == "unknown"


def test_shared_post_header_is_not_the_end_of_the_body():
    text = "Shared post from مكتب الامل حصر عربات موجودة اكسنت 731942 View more comments احمد شكرا Reply Share"
    t, segs = lostfound.split_post(text)
    assert "731942" in t[segs[0][1]:segs[0][2]]


def test_the_authors_own_answer_is_not_a_claim():
    _, segs = lostfound.split_post("بوكس مفقود See less View more comments علي Author تم Reply Share")
    assert segs[1][0] == "staff"


# ------------------------------------------------------------------ claims --
def rows_for(*chassis):
    return [{"chassis": c, "chassis_norm": c, "model_key": None, "description": ""} for c in chassis]


def test_a_comment_with_a_number_is_a_claim():
    got = lostfound.claims_in_post(SEARCH_POST, rows_for("731942", "990001"))
    assert {c["chassis"] for c in got} == {"731942", "990001"}
    assert {c["kind"] for c in got} == {"comment"}


def test_found_wording_wins_over_loss_wording():
    text = "موجود بوكسي دبل رقم الشاسي 440913 من منهوبات الحرب على صاحبها الاتصال"
    assert lostfound.claims_in_post(text, rows_for("440913")) == []


def test_a_page_called_lost_cars_does_not_make_a_post_a_claim():
    text = "المجتهد للعربات المفقوده بوكس موديل 17 متوفر الان في كردفان رقم الشاسي 440913"
    assert lostfound.claims_in_post(text, rows_for("440913")) == []


def test_a_short_loss_post_is_a_claim():
    got = lostfound.claims_in_post("سلام عليكم بوكس 2010 ابيض رقم الشاسي 440913 مفقود",
                                   rows_for("440913"))
    assert [(c["chassis"], c["kind"]) for c in got] == [("440913", "post")]


def test_a_list_is_never_a_claim_even_with_loss_words():
    assert lostfound.claims_in_post("عربات مفقودة\n" + FOUND_LIST,
                                    rows_for("118204", "731942", "220815", "440913")) == []


def test_a_comment_from_a_finder_is_not_a_claim():
    text = "بوست View more comments احمد اكسنت شاسي 731942 موجودة عندي في بحري Reply Share"
    assert lostfound.claims_in_post(text, rows_for("731942")) == []


def test_a_pasted_list_in_a_comment_is_not_a_claim():
    text = ("بوست View more comments احمد 731942 118204 220815 440913 660318 Reply Share")
    assert lostfound.claims_in_post(text, rows_for("731942", "118204")) == []


def test_rows_of_a_loss_list_are_claims_through_the_publisher():
    text = "البلاغات اليوميه تعال الخاص أسلمك رقم المالك\nاكسنت 731942\nتوسان 118204"
    got = lostfound.claims_in_post(text, rows_for("731942", "118204"))
    assert {c["kind"] for c in got} == {"loss list"} and len(got) == 2


def test_short_numbers_are_not_claims():
    text = "بوست View more comments احمد ركشة شاسي 4091 Reply Share"
    assert lostfound.claims_in_post(text, rows_for("4091")) == []


# ----------------------------------------------------------- found entries --
def test_a_list_line_is_a_found_entry():
    fe = lostfound.found_entry(FOUND_LIST, {"chassis": "731942", "chassis_norm": "731942"}, 8)
    assert fe and "731942" in fe["ctx"] and fe["listing"]


def test_a_comment_under_a_list_is_not_a_found_entry():
    text = FOUND_LIST + " View more comments منى توسان شاسي 909090 Reply Share"
    assert lostfound.found_entry(text, {"chassis": "909090", "chassis_norm": "909090"}, 9) is None


def test_a_loss_list_is_not_a_found_entry():
    text = "البلاغات اليوميه تعال الخاص أسلمك رقم المالك\nاكسنت 731942\n"
    assert lostfound.found_entry(text, {"chassis": "731942", "chassis_norm": "731942"}, 30) is None


def test_a_list_of_reports_is_not_a_found_entry():
    text = "بلاغات اليوم\nاكسنت 731942\nتوسان 118204\n"
    assert lostfound.found_entry(text, {"chassis": "731942", "chassis_norm": "731942"}, 30) is None


def test_a_single_found_post_is_a_found_entry():
    text = "موجود اكسنت مضلع شاسي 731942 على صاحبها الاتصال"
    assert lostfound.found_entry(text, {"chassis": "731942", "chassis_norm": "731942"}, 1)


def test_a_single_post_that_does_not_say_found_is_not():
    text = "اكسنت مضلع شاسي 731942 للبيع"
    assert lostfound.found_entry(text, {"chassis": "731942", "chassis_norm": "731942",
                                        "status": "for_sale"}, 1) is None


def test_model_relation():
    rel = lostfound.model_relation
    assert rel({"hyundai accent"}, {"hyundai accent"}) == "agree"
    assert rel({"hyundai accent"}, {"toyota hilux"}) == "conflict"
    assert rel({"pickup (بوكس)"}, {"toyota hilux"}) == "unknown"     # a Hilux is a بوكس
    assert rel({"pickup (بوكس)"}, {"toyota land cruiser"}) == "unknown"
    assert rel({"pickup (بوكس)"}, {"hyundai i10"}) == "conflict"      # a بوكس is not an i10
    assert rel({"sedan (صالون)"}, {"rickshaw"}) == "conflict"
    assert rel({"sedan (صالون)"}, {"hyundai accent"}) == "unknown"
    assert rel({None}, {"toyota hilux"}) == "unknown"


def test_a_platforms_hashtags_and_a_groups_name_are_not_loss_wording():
    assert not lostfound.says_loss("تريكان 440913 #عربات_مفقودة #مفقودات_الحرب")
    assert not lostfound.says_loss("بوكس ابيض شاسي 440913 اتصال عربات مسروقة ومنهوبة · علي · Sep 21")
    assert not lostfound.says_loss("للعربات المفقوده بوكس موديل 17")
    assert lostfound.says_loss("بوكس 2010 ابيض رقم الشاسي 440913 مفقود")
    assert lostfound.says_loss("سرقت مني في امدرمان")


def test_a_finders_blessing_is_found_wording():
    for text in ("يارس 2016 ربنا يجمع بسيدا الشاسي 440913 اتصال",
                 "فيستو أسود رقم الشاسي 440913 إتعرفته عليها اتواصل معاي",
                 "اوتلاند 2016 من المفقودات رقم الشاسي 440913 تلفون",
                 "هايلوكـس 440913 ربنــا يجمع لكـــل فاقـد مفقود"):
        assert lostfound.claims_in_post(text + " مفقود", rows_for("440913")) == [], text


def test_a_list_of_loss_reports_is_not_found_even_when_called_a_kashf():
    text = "كشف بلاغات تحديث رقم 2\nاكسنت 731942\nتوسان 118204\n"
    assert lostfound.found_entry(text, {"chassis": "731942", "chassis_norm": "731942"}, 30) is None


def test_the_claimants_own_list_is_doubted_not_trusted(env):
    post("علي حسن عبدالله السلام عليكم مفقود اكسنت مضلع رقم الشاسي 731942",
         [car("731942", "Hyundai", "Accent")])
    post("علي حسن عبدالله السلام عليكم عربات الحي موجود منها واحدة\n" + FOUND_LIST.split("\n", 1)[1],
         [car("118204"), car("731942", "Hyundai", "Accent"), car("220815"), car("440913"),
          car("5512077"), car("660318"), car("771204"), car("882615")])
    c, = lostfound.scan(db.connect(), watches=[])
    # the same name opens both texts: never better than "possible", and the reader is told
    assert c["strength"] == "possible" and c["found"][0]["same_name"]
    assert lostfound.evidence(c)["found_side"][0]["begins_with_the_same_name_as_the_owner_text"]


def test_a_low_serial_needs_the_model(env):
    post("حصر عربات موجودة\nدفار 000037\nتوسان 118204\nكليك 220815\nبوكس 440913\n"
         "كورولا 5512077\nافانتي 660318\nسوناتا 771204\nهايس 882615\n",
         [car("000037", None, "دفار"), car("118204"), car("220815"), car("440913"),
          car("5512077"), car("660318"), car("771204"), car("882615")])
    post("مفقود موتر رقم الشاسي 000037", [car("000037")])
    assert lostfound.scan(db.connect(), watches=[]) == []


def test_a_row_a_human_labelled_as_the_owners_is_a_claim_and_only_that_row():
    rows = rows_for("731942", "118204")
    rows[0]["description"] = "بلاغ فقدان من صاحب العربة، ليست مشاهدة: اكسنت"
    got = lostfound.claims_in_post(FOUND_LIST, rows)
    assert [(c["chassis"], c["kind"]) for c in got] == [("731942", "labelled by hand")]


# -------------------------------------------------------------------- scan --
def test_scan_pairs_the_owner_comment_with_the_list(env):
    lst, ask = found_list(), search_post()
    cands = lostfound.scan(db.connect(), watches=[])
    assert [c["chassis"] for c in cands] == ["731942"]
    c = cands[0]
    assert c["claims"][0]["post_id"] == ask and c["claims"][0]["kind"] == "comment"
    assert c["found"][0]["post_id"] == lst and c["found"][0]["model"] == "agree"
    assert c["strength"] == "good"                       # six digits: never "strong"


def test_copies_of_one_list_are_one_found_list(env):
    found_list(), found_list(), search_post()
    c = lostfound.scan(db.connect(), watches=[])[0]
    assert c["found_lists"] == 1 and c["found"][0]["copies"] == 2


def test_the_owners_comment_under_another_list_is_not_a_sighting(env):
    search_post()
    post("حصر عربات موجودة\nتوسان 118204\nكليك 220815\nبوكس 440913\nكورولا 5512077\n"
         "افانتي 660318\nسوناتا 771204\nهايس 882615\nهايس 882616\n"
         " View more comments سارة احمد اكسنت مضلع شاسي 731942 Reply Share",
         [car("118204"), car("220815"), car("440913"), car("5512077"), car("660318"),
          car("771204"), car("882615"), car("882616"), car("731942", "Hyundai", "Accent")])
    assert lostfound.scan(db.connect(), watches=[]) == []


def test_a_model_contradiction_drops_the_pair(env):
    found_list()
    post("بوست View more comments علي بوكس هايلوكس شاسي 731942 Reply Share",
         [car("731942", "Toyota", "Hilux")])
    assert lostfound.scan(db.connect(), watches=[]) == []
    assert lostfound.LAST_SCAN["conflict"] == 1


def test_a_number_with_a_standing_watch_is_left_alone(env):
    found_list(), search_post()
    assert lostfound.scan(db.connect(), watches=[{"identifier": "731942"}]) == []
    assert lostfound.LAST_SCAN["watched"] == 1


def test_a_long_number_finds_the_tail_a_list_prints_only_with_the_model(env):
    found_list()
    post("بوست View more comments منى اكسنت شاسي KMHCT41BAFU731942 Reply Share",
         [car("KMHCT41BAFU731942", "Hyundai", "Accent")])
    post("بوست View more comments هدى عربية شاسي KMHCT41BAFU118204 Reply Share",
         [car("KMHCT41BAFU118204")])                       # no model: a tail is not enough
    cands = lostfound.scan(db.connect(), watches=[])
    assert [c["chassis"] for c in cands] == ["KMHCT41BAFU731942"]
    assert cands[0]["found"][0]["how"] == "tail"


# ------------------------------------------------------------------- judge --
def answer(verdict, conf=0.8, seen=None, pairs=None):
    def ask(ev, cfg):
        if seen is not None:
            seen.append(ev)
        return {"verdict": verdict, "confidence": conf, "reason": "test", "model": "test",
                "pairs": [{"owner": "A1", "found": "B1"}] if pairs is None else pairs}
    return ask


def test_a_match_is_stored_and_not_read_again(env):
    found_list(), search_post()
    cands = lostfound.scan(db.connect(), watches=[])
    seen = []
    res = lostfound.judge(cands, 10, ask=answer("owner match", seen=seen))
    assert res["matches"] == ["731942"] and len(seen) == 1
    assert lostfound.judge(cands, 10, ask=answer("owner match", seen=seen))["read"] == 0
    assert [c["chassis"] for c, _ in lostfound.matches(cands)] == ["731942"]


def test_the_reader_never_sees_a_phone(env):
    found_list()
    post("بوست View more comments سارة اكسنت مضلع شاسي 731942 اتصال 0912345678 Reply Share",
         [car("731942", "Hyundai", "Accent")])
    seen = []
    lostfound.judge(lostfound.scan(db.connect(), watches=[]), 10, ask=answer("unclear", seen=seen))
    assert "0912345678" not in str(seen) and "<phone>" in str(seen)


def test_a_low_confidence_verdict_is_stored_as_unclear(env):
    found_list(), search_post()
    cands = lostfound.scan(db.connect(), watches=[])
    assert lostfound.judge(cands, 10, ask=answer("owner match", conf=0.4))["matches"] == []
    assert lostfound.load_reviewed()["731942"]["verdict"] == "unclear"


def test_a_dismissed_pair_is_read_again_only_when_a_new_list_appears(env):
    found_list(), search_post()
    conn = db.connect()
    cands = lostfound.scan(conn, watches=[])
    lostfound.judge(cands, 10, ask=answer("not a found list"))
    assert lostfound.judge(lostfound.scan(conn, watches=[]), 10, ask=answer("owner match"))["read"] == 0
    post("موجودات ولاية اخرى\n7- اكسنت مضلع رمادي شاسي 731942 موديل 2015 على صاحبها الاتصال",
         [car("731942", "Hyundai", "Accent")])
    assert lostfound.judge(lostfound.scan(conn, watches=[]), 10,
                           ask=answer("owner match"))["matches"] == ["731942"]


def test_not_an_owner_post_is_final(env):
    found_list(), search_post()
    conn = db.connect()
    lostfound.judge(lostfound.scan(conn, watches=[]), 10, ask=answer("not an owner post"))
    post("موجودات اخرى\nاكسنت مضلع شاسي 731942 على صاحبها الاتصال", [car("731942", "Hyundai", "Accent")])
    assert lostfound.judge(lostfound.scan(conn, watches=[]), 10, ask=answer("owner match"))["read"] == 0


def test_a_failing_reader_stops_the_run_and_stores_nothing(env):
    found_list(), search_post()

    def boom(ev, cfg):
        raise RuntimeError("claude rc=1")
    res = lostfound.judge(lostfound.scan(db.connect(), watches=[]), 10, ask=boom)
    assert res["failed"] == 1 and lostfound.load_reviewed() == {}


def test_the_reply_draft_quotes_no_list_text_and_asks_for_the_outcome(env):
    found_list(), search_post()
    c = lostfound.scan(db.connect(), watches=[])[0]
    text = lostfound.compose_reply(c)
    assert "731942" in text and "118204" not in text and "مكتب الامل" not in text
    assert "لا تدفع" in text and "تخبرنا بما يحدث" in text
    assert "الشرطة" not in text and "ذكاء اصطناعي" not in text


def test_a_translated_comment_still_ends_a_comment():
    text = ("حصر عربات موجودة توسان 118204 View more comments "
            "منى توسان 2016 بيضاء رقم الشاسي 909090 Reply See translation Share")
    assert lostfound.found_entry(text, {"chassis": "909090", "chassis_norm": "909090"}, 9) is None
    assert [c["chassis"] for c in lostfound.claims_in_post(text, rows_for("909090"))] == ["909090"]


def test_same_writer_needs_two_words_in_common():
    same = lostfound.same_writer
    assert same("كمال فوزي 5092641 لاندكروزر مفقوده", "كمال فوزي مفقود برادو 216632")
    assert not same("محمد احمد توسان", "محمد عثمان حصر جديد")
    assert not same("محمد توسان 118204", "محمد توسان 118204"[:5])


def test_a_commenters_own_list_of_losses_is_not_a_sighting(env):
    post("بوست View more comments كمال فوزي عبدالله 731942 اكسنت مضلع مفقوده Reply Share",
         [car("731942", "Hyundai", "Accent")])
    post("كمال فوزي عبدالله مفقود توسان 118204 مفقوده اكسنت مضلع 731942 مفقود كليك 220815 "
         "مفقود بوكس 440913 مفقوده كورولا 5512077 مفقود افانتي 660318 مفقود سوناتا 771204 "
         "مفقود هايس 882615",
         [car("118204"), car("731942", "Hyundai", "Accent"), car("220815"), car("440913"),
          car("5512077"), car("660318"), car("771204"), car("882615")])
    assert lostfound.scan(db.connect(), watches=[]) == []


def test_a_list_made_of_loss_wording_is_not_found():
    text = ("مفقود توسان 118204 مفقوده اكسنت 731942 مفقود كليك 220815 مفقود بوكس 440913")
    assert lostfound.found_entry(text, {"chassis": "731942", "chassis_norm": "731942"}, 30) is None


# ------------------------------------------- the independent audit, 2026-12-17 --
@pytest.mark.parametrize("phone", [
    "0912345678", "+249912345678", "+249 91 234 5678", "00249 912 345 678", "091-234-5678",
    "0912 345 678", "091 2345678", "249 91 234 5678", "٠٩١٢٣٤٥٦٧٨", "+249-91-234-5678",
    "+33612345678", "+90 532 123 45 67"])
def test_every_way_of_typing_a_phone_is_masked(phone):
    out = lostfound.mask_phones(f"اكسنت 731942 اتصال {phone} شكرا")
    assert "<phone>" in out and "731942" in out
    assert not any(ch.isdigit() for ch in out.replace("731942", ""))


def test_chassis_numbers_in_a_list_are_not_masked_as_phones():
    text = "توسان 118204 اكسنت 731942 كليك 220815 كورولا 5512077 شاسي 894030448"
    assert "<phone>" not in lostfound.mask_phones(text)


def test_a_spaced_phone_never_reaches_the_reader(env):
    found_list()
    post("بوست View more comments سارة اكسنت مضلع شاسي 731942 اتصال +249 91 234 5678 Reply Share",
         [car("731942", "Hyundai", "Accent")])
    seen = []
    lostfound.judge(lostfound.scan(db.connect(), watches=[]), 10, ask=answer("unclear", seen=seen))
    assert seen and "5678" not in str(seen)


def test_a_readers_reason_is_stored_without_a_phone(env):
    found_list(), search_post()

    def ask(ev, cfg):
        return {"verdict": "unclear", "confidence": 0.9, "reason": "call 0912345678", "model": "t"}
    lostfound.judge(lostfound.scan(db.connect(), watches=[]), 10, ask=ask)
    assert "0912345678" not in str(lostfound.load_reviewed())
    assert "0912345678" not in lostfound.VERDICTS.read_text(encoding="utf-8")
    assert "0912345678" not in lostfound.LOG.read_text(encoding="utf-8")


def test_a_match_whose_list_is_gone_is_read_again(env):
    found_list(), search_post()
    cands = lostfound.scan(db.connect(), watches=[])
    lostfound.judge(cands, 10, ask=answer("owner match"))
    cands[0]["found"] = [dict(cands[0]["found"][0], ctx="another list entirely 731942")]
    assert lostfound.matches(cands) == []
    assert lostfound.needs_reading(cands[0], lostfound.load_reviewed())


def test_a_sales_list_is_not_a_found_list():
    rows = 9
    assert lostfound.found_entry(FOUND_LIST, {"chassis": "731942", "chassis_norm": "731942",
                                              "status": "for_sale"}, rows) is None
    text = "سيارات للبيع\n" + FOUND_LIST.split("\n", 1)[1]
    assert lostfound.found_entry(text, {"chassis": "731942", "chassis_norm": "731942"}, rows) is None


def test_a_verdict_given_while_the_reader_was_reading_is_kept(env):
    found_list(), search_post()
    cands = lostfound.scan(db.connect(), watches=[])

    def slow(ev, cfg):
        lostfound.set_reviewed("731942", "closed", "the owner has the car", by="hand")
        return {"verdict": "owner match", "confidence": 0.9, "reason": "x", "model": "t"}
    res = lostfound.judge(cands, 10, ask=slow)
    assert res["kept"] == 1 and res["matches"] == []
    assert lostfound.load_reviewed()["731942"]["verdict"] == "closed"


def test_a_damaged_verdict_file_is_never_overwritten(env):
    lostfound.REVIEWED.write_text("{damaged", encoding="utf-8")
    with pytest.raises(ValueError):
        lostfound.set_reviewed("731942", "match")
    assert lostfound.REVIEWED.read_text(encoding="utf-8") == "{damaged"


@pytest.mark.parametrize("tail", ["See less 1h Reply Share", "See translation Like 1 Reply Share",
                                  "See less Reply Share", "See less 2 d Edited Reply Share"])
def test_ui_markers_inside_a_comment_do_not_move_it_into_the_body(tail):
    text = f"حصر عربات موجودة توسان 118204 View more comments سارة احمد اكسنت شاسي 731942 {tail}"
    row = {"chassis": "731942", "chassis_norm": "731942"}
    assert lostfound.found_entry(text, row, 9) is None
    assert lostfound.found_entry(text, {"chassis": "118204", "chassis_norm": "118204"}, 9)
    # and with no "View more comments" at all, the stretch is nobody's
    bare = f"حصر عربات موجودة توسان 118204 سارة احمد اكسنت شاسي 731942 {tail}"
    assert lostfound.found_entry(bare, row, 9) is None


def test_i_am_its_owner_is_a_loss_report_not_a_found_post(env):
    text = "انا صاحبها اكسنت شاسي 731942 سرقت مني"
    row = {"chassis": "731942", "chassis_norm": "731942"}
    assert lostfound.found_entry(text, row, 1) is None
    assert [c["chassis"] for c in lostfound.claims_in_post(text, rows_for("731942"))] == ["731942"]
    assert lostfound.found_entry("اكسنت شاسي 731942 موجود على صاحبها الاتصال", row, 1)
    post(text, [car("731942", "Hyundai", "Accent")]), search_post()
    assert lostfound.scan(db.connect(), watches=[]) == []


def test_each_claim_is_compared_with_the_list_on_its_own(env):
    found_list()
    accent = search_post()
    hilux = post("مفقود هايلوكس دبل رقم الشاسي 731942", [car("731942", "Toyota", "Hilux")])
    c, = lostfound.scan(db.connect(), watches=[])
    assert [cl["post_id"] for cl in c["claims"]] == [accent] and c["claim_posts"] == 1
    assert hilux not in c["found"][0]["for_claims"]


def test_a_loss_list_and_a_hand_labelled_row_pass_the_prefilter(env):
    found_list()
    post("البلاغات اليومية تعال الخاص أسلمك رقم المالك اكسنت 731942", [car("731942", "Hyundai", "Accent")])
    post("توسان 118204", [car("118204", "Hyundai", "Tucson",
                               description="تعليق من صاحب العربة: توسان")])
    got = {c["chassis"]: c["claims"][0]["kind"] for c in lostfound.scan(db.connect(), watches=[])}
    assert got == {"731942": "loss list", "118204": "labelled by hand"}


def test_judging_with_a_given_reader_needs_no_private_config(env, monkeypatch):
    from carhunt import verify
    monkeypatch.setattr(verify, "_cfg", lambda: (_ for _ in ()).throw(FileNotFoundError("config.yaml")))
    found_list(), search_post()
    assert lostfound.judge(lostfound.scan(db.connect(), watches=[]), 10,
                           ask=answer("unclear"))["read"] == 1


def test_names_that_share_two_words_do_not_hide_a_match(env):
    post("محمد احمد حسن السلام عليكم مفقود اكسنت مضلع رقم الشاسي 731942",
         [car("731942", "Hyundai", "Accent")])
    post("محمد احمد علي حصر عربات موجودة\n" + FOUND_LIST.split("\n", 1)[1],
         [car("118204"), car("731942", "Hyundai", "Accent"), car("220815"), car("440913"),
          car("5512077"), car("660318"), car("771204"), car("882615")])
    assert [c["chassis"] for c in lostfound.scan(db.connect(), watches=[])] == ["731942"]


def test_a_phone_at_the_edge_of_an_excerpt_is_not_cut_in_half():
    text = "حصر عربات موجودة " + "ا" * 232 + " اكسنت 731942 " + "ب" * 238 + " +249 91 234 5678 توسان"
    fe = lostfound.found_entry(text, {"chassis": "731942", "chassis_norm": "731942"}, 9)
    assert "5678" in fe["excerpt"] and "5678" not in lostfound.mask_phones(fe["excerpt"])
    assert not any(ch.isdigit() for ch in lostfound.mask_phones("اتصال +249 91"))


# ----------------------------------------- the independent audit, round 2 --
def list_post(head, chassis="731942", make="Hyundai", model="Accent", line=None, filler=""):
    """A found list of eight whose line for `chassis` reads the same under any heading."""
    line = line or f"اكسنت مضلع {chassis} رمادي"
    return post(f"{head}\n{filler}{line}\nتوسان 300001\nكليك 300002\nبوكس 300003\n"
                "كورولا 300004\nافانتي 300005\nسوناتا 300006\nهايس 300007\n",
                [car(chassis, make, model)] + [car(str(300001 + i)) for i in range(7)])


def owner_post(text="مفقود اكسنت مضلع رقم الشاسي 731942", make="Hyundai", model="Accent"):
    return post(text, [car("731942", make, model)])


def test_a_match_is_given_to_one_owner_post_not_to_whoever_claims_later(env):
    found_list()
    first = search_post()
    conn = db.connect()
    lostfound.judge(lostfound.scan(conn, watches=[]), 10, ask=answer("owner match"))
    second = owner_post("مفقود اكسنت مضلع ابيض رقم الشاسي 731942 الرجاء المساعدة")
    cands = lostfound.scan(conn, watches=[])
    assert {c["post_id"] for c in cands[0]["claims"]} == {first, second}
    (view, _), = lostfound.matches(cands)
    assert [c["post_id"] for c in view["claims"]] == [first] and view["claim_posts"] == 1
    # and when the approved owner post is gone, nothing is shown and it is read again
    cands[0]["claims"] = [c for c in cands[0]["claims"] if c["post_id"] == second]
    assert lostfound.matches(cands) == []
    assert lostfound.needs_reading(cands[0], lostfound.load_reviewed())


def test_approving_one_model_pair_does_not_show_the_other_claimant(env):
    hilux_list = list_post("حصر عربات موجودة بالحوش", model="Hilux", make="Toyota",
                           line="هايلوكس دبل 731942 ابيض")
    found_list()
    accent, hilux = search_post(), owner_post("مفقود هايلوكس دبل رقم الشاسي 731942", "Toyota", "Hilux")
    cand, = lostfound.scan(db.connect(), watches=[])
    assert {c["post_id"] for c in cand["claims"]} == {accent, hilux}
    lostfound.set_reviewed("731942", "match", by="hand",
                           pairs=[lostfound.pair_of(cand, hilux, hilux_list)])
    (view, _), = lostfound.matches([cand])
    assert [c["post_id"] for c in view["claims"]] == [hilux]
    assert [f["post_id"] for f in view["found"]] == [hilux_list]
    # both pairs approved: each owner gets their OWN list and their own draft
    accent_list = next(m["post_id"] for f in cand["found"] for m in f["members"]
                       if accent in m["for_claims"])
    lostfound.set_reviewed("731942", "match", by="hand",
                           pairs=[lostfound.pair_of(cand, hilux, hilux_list),
                                  lostfound.pair_of(cand, accent, accent_list)])
    views = {v["claims"][0]["post_id"]: v for v, _ in lostfound.matches([cand])}
    assert set(views) == {accent, hilux}
    for owner, theirs, other in ((accent, accent_list, hilux_list), (hilux, hilux_list, accent_list)):
        assert [f["post_id"] for f in views[owner]["found"]] == [theirs]
        draft = lostfound.compose_reply(views[owner])
        assert link(theirs) in draft and link(other) not in draft and "قوائم مختلفة" not in draft
    with pytest.raises(ValueError):
        lostfound.pair_of(cand, accent, hilux_list)             # the model rule ruled it out


def test_a_readers_match_covers_only_the_pairs_it_names(env):
    a = found_list()
    b = list_post("موجودات ولاية اخرى", line="7- اكسنت مضلع رمادي شاسي 731942 موديل 2015")
    search_post()
    cands = lostfound.scan(db.connect(), watches=[])
    ids = {f["post_id"]: f"B{i}" for i, f in enumerate(lostfound.shown(cands[0])[1], 1)}
    lostfound.judge(cands, 10, ask=answer("owner match", pairs=[{"owner": "A1", "found": ids[b]}]))
    (view, r), = lostfound.matches(cands)
    assert [f["post_id"] for f in view["found"]] == [b] and len(r["pairs"]) == 1
    assert link(a) not in lostfound.compose_reply(view) and link(view["found"][0]["post_id"]) in lostfound.compose_reply(view)


@pytest.mark.parametrize("pairs", [[], [{"owner": "A9", "found": "B1"}], [{"owner": "B1", "found": "A1"}],
                                   [{"owner": "A1"}], "nonsense"])
def test_a_match_that_names_no_valid_pair_is_unclear(env, pairs):
    found_list(), search_post()
    cands = lostfound.scan(db.connect(), watches=[])
    assert lostfound.judge(cands, 10, ask=answer("owner match", pairs=pairs))["matches"] == []
    assert lostfound.load_reviewed()["731942"]["verdict"] == "unclear"


def test_new_evidence_cannot_reapprove_what_a_person_rejected(env):
    a = found_list()
    search_post()
    conn = db.connect()
    cands = lostfound.scan(conn, watches=[])
    hand(cands[0], "different car")
    d = list_post("موجودات ولاية اخرى", line="7- اكسنت مضلع رمادي شاسي 731942 موديل 2015")
    cands = lostfound.scan(conn, watches=[])
    assert lostfound.needs_reading(cands[0], lostfound.load_reviewed())      # D is new
    both = [{"owner": "A1", "found": "B1"}, {"owner": "A1", "found": "B2"}]
    lostfound.judge(cands, 10, ask=answer("owner match", pairs=both))
    (view, r), = lostfound.matches(cands)
    assert [f["post_id"] for f in view["found"]] == [d] and a not in [f["post_id"] for f in view["found"]]
    # and when the reader names ONLY the rejected list, there is no match at all
    lostfound.REVIEWED.unlink()
    hand(cands[0], "different car")
    cands[0]["found"].append(dict(cands[0]["found"][0], ctx="a third line 731942", members=[]))
    rejected = next(f"B{i}" for i, f in enumerate(lostfound.shown(cands[0], lostfound.load_reviewed()["731942"])[1], 1)
                    if f["post_id"] == a)
    lostfound.judge(cands, 10, ask=answer("owner match", pairs=[{"owner": "A1", "found": rejected}]))
    assert lostfound.load_reviewed()["731942"]["verdict"] == "unclear"


def hand(cand, verdict, pairs=()):
    """What `scripts/lost_found.py --mark` stores: a verdict on everything `--show` prints."""
    return lostfound.set_reviewed(cand["chassis"], verdict, by="hand", pairs=pairs,
                                  found_ctxs=[f["ctx"] for f in cand["found"]],
                                  claim_posts=[c["post_id"] for c in cand["claims"]])


def test_a_hand_match_must_name_its_pair(env):
    a = found_list()
    owner = search_post()
    cand, = lostfound.scan(db.connect(), watches=[])
    with pytest.raises(ValueError):
        hand(cand, "match")
    with pytest.raises(LookupError):
        lostfound.pair_of(cand, owner, 999999)
    hand(cand, "match", [lostfound.pair_of(cand, owner, a)])
    assert [c["chassis"] for c, _ in lostfound.matches([cand])] == ["731942"]


def test_the_same_line_under_a_sale_heading_does_not_inherit_the_approval(env):
    filler = "ا" * 90 + "\n"
    a = list_post("حصر عربات موجودة", filler=filler)
    search_post()
    conn = db.connect()
    lostfound.judge(lostfound.scan(conn, watches=[]), 10, ask=answer("owner match"))
    newer = list_post("عربات موجودة بالمعرض", filler=filler)       # same line, another post
    cands = lostfound.scan(conn, watches=[])
    assert cands[0]["found"][0]["post_id"] == newer and cands[0]["found"][0]["copies"] == 2
    (view, _), = lostfound.matches(cands)
    assert [f["post_id"] for f in view["found"]] == [a]           # the post that was read
    urls = {m["post_id"]: m["url"] for m in cands[0]["found"][0]["members"]}
    assert urls[a] in lostfound.compose_reply(view) and urls[newer] not in lostfound.compose_reply(view)


@pytest.mark.parametrize("head", ["موجود سيارات للبيع", "سيارات موجودة للبيع", "حصر عربات للبيع والبدل"])
def test_sale_wording_is_never_cancelled_by_a_holding_word(head):
    text = head + "\n" + FOUND_LIST.split("\n", 1)[1]
    assert lostfound.found_entry(text, {"chassis": "731942", "chassis_norm": "731942"}, 9) is None


def test_comments_begin_at_the_marker_even_without_a_reply_share():
    text = "حصر عربات موجودة توسان 118204 View more comments سارة احمد اكسنت شاسي 731942"
    assert lostfound.found_entry(text, {"chassis": "731942", "chassis_norm": "731942"}, 9) is None
    assert lostfound.found_entry(text, {"chassis": "118204", "chassis_norm": "118204"}, 9)
    assert lostfound.claims_in_post(text, rows_for("731942")) == []      # nor is it a claim: unknown


def test_an_inferred_end_of_post_is_flagged_to_the_reader(env):
    post("مكتب الامل حصر جديد عربات موجودة\nتوسان 118204\nاكسنت مضلع 731942\nكليك 220815\nبوكس 440913\n"
         "كورولا 5512077\nافانتي 660318\nسوناتا 771204\nهايس 882615 See less "
         "خالد عمر الله يجمع كل فاقد Reply Share",
         [car("118204"), car("731942", "Hyundai", "Accent"), car("220815"), car("440913"),
          car("5512077"), car("660318"), car("771204"), car("882615")])
    search_post()
    cand, = lostfound.scan(db.connect(), watches=[])
    assert cand["found"][0]["inferred"]
    assert lostfound.evidence(cand)["found_side"][0]["end_of_post_was_inferred"] is True
    assert "end_of_post_was_inferred" in lostfound.PROMPT


@pytest.mark.parametrize("phone", [
    "09 1234 5678", "+249\n91 234 5678", "+ 2 4 9 9 1 2 3 4 5 6 7 8", "+2  4  9  9  1  2  3  4  5  6  7  8",
    "0 9 1 2 3 4 5 6 7 8", "(091) 234-5678", "00249 91 234 5678", "0912\n345678"])
def test_phones_in_groups_and_across_lines_are_masked(phone):
    out = lostfound.mask_phones(f"اكسنت 731942 اتصال {phone} شكرا")
    assert "731942" in out and not any(ch.isdigit() for ch in out.replace("731942", ""))


def test_a_phone_typed_digit_by_digit_is_not_cut_in_half():
    phone = "+2  4  9  9  1  2  3  4  5  6  7  8"
    text = "حصر عربات موجودة اكسنت 731942 " + "ب" * 215 + " " + phone + " توسان"
    for hi in range(len(text) - len(phone) - 8, len(text) - 4):
        piece = lostfound.cut(text, 0, hi)
        assert not any(ch.isdigit() for ch in lostfound.mask_phones(piece).replace("731942", "")), hi


@pytest.mark.parametrize("text", [
    "شاسي 001234 567890", "001234", "002001", "00441234", "توسان 091165 2066 كليك",
    "118204 731942 220815 440913 5512077", "كشف 1 2 3 4 5 6 7 8 9 10 11 12", "+15 Shared post"])
def test_list_numbers_are_not_masked_as_phones(text):
    assert lostfound.mask_phones(text) == text


def test_the_number_under_review_is_never_masked(env):
    assert "<phone>" in lostfound.mask_phones("شاسي 912345678")
    assert lostfound.mask_phones("شاسي 912345678", ["912345678"]) == "شاسي 912345678"
    assert lostfound.mask_phones("+249 92 765 4321 912345678", ["912345678"]) == "<phone> 912345678"


def test_a_short_loss_post_with_two_six_digit_numbers_is_still_a_claim():
    got = lostfound.claims_in_post("مفقود شاسي 001234 567890", rows_for("001234", "567890"))
    assert sorted(c["chassis"] for c in got) == ["001234", "567890"]


def test_told_is_finished_by_a_retry_and_never_logged_twice(env, monkeypatch):
    from carhunt import leadlog
    monkeypatch.setattr(leadlog, "LOG_JSON", env / "lead_log.json")
    found_list(), search_post()
    cands = lostfound.scan(db.connect(), watches=[])
    lostfound.save_candidates(cands)
    lostfound.judge(cands, 10, ask=answer("owner match"))
    leadlog.LOG_JSON.write_text("{damaged", encoding="utf-8")
    with pytest.raises(ValueError):
        lostfound.mark_told("731942")
    assert lostfound.load_reviewed()["731942"]["verdict"] == "match"        # nothing changed
    leadlog.LOG_JSON.unlink()
    # the ledger was written and the verdict was not: the second call completes it
    real = lostfound._set_told
    monkeypatch.setattr(lostfound, "_set_told",
                        lambda *a, **k: (_ for _ in ()).throw(OSError("disk")))
    with pytest.raises(OSError):
        lostfound.mark_told("731942")
    monkeypatch.setattr(lostfound, "_set_told", real)
    e = lostfound.mark_told("731942")
    assert len(leadlog.load()) == 1 and e["channel"] == "public reply"
    assert lostfound.load_reviewed()["731942"]["verdict"] == "told"
    lostfound.mark_told("731942")                                            # and again: no second lead
    assert len(leadlog.load()) == 1
    with pytest.raises(LookupError):
        lostfound.mark_told("118204")


def test_four_owner_posts_are_all_read_and_then_it_stops(env):
    found_list()
    for i in range(4):
        owner_post(f"مفقود اكسنت مضلع رقم الشاسي 731942 الرجاء المساعدة {'ي' * i}")
    conn = db.connect()
    reads = [lostfound.judge(lostfound.scan(conn, watches=[]), 10,
                             ask=answer("not an owner post"))["read"] for _ in range(4)]
    assert reads == [1, 1, 0, 0]
    assert len(lostfound.load_reviewed()["731942"]["claim_posts"]) == 4


def test_a_match_does_not_cover_a_list_nobody_read(env):
    a = found_list()
    search_post()
    conn = db.connect()
    lostfound.judge(lostfound.scan(conn, watches=[]), 10, ask=answer("owner match"))
    newer = list_post("حصر جديد عربات موجودة بالحوش", line="اكسنت مضلع 731942 رمادي غامق")
    cands = lostfound.scan(conn, watches=[])
    assert cands[0]["found"][0]["post_id"] == newer            # the unread list is first now
    (view, _), = lostfound.matches(cands)
    assert [f["post_id"] for f in view["found"]] == [a]
    assert link(newer) not in lostfound.compose_reply(view) and link(view["found"][0]["post_id"]) in lostfound.compose_reply(view)


def test_a_machine_never_replaces_a_persons_verdict_on_the_same_evidence(env):
    found_list(), search_post()
    cands = lostfound.scan(db.connect(), watches=[])
    hand(cands[0], "different car")
    res = lostfound.judge(cands, 10, ask=answer("owner match"))
    assert res["read"] == 0 and lostfound.load_reviewed()["731942"]["verdict"] == "different car"
    with pytest.raises(lostfound.VerdictKept):
        lostfound.set_reviewed("731942", "unclear", by="claude-auto (t)",
                               found_ctxs=[f["ctx"] for f in cands[0]["found"]])


def test_told_and_closed_are_never_read_again(env):
    found_list(), search_post()
    conn = db.connect()
    cands = lostfound.scan(conn, watches=[])
    lostfound.judge(cands, 10, ask=answer("owner match"))
    lostfound.set_reviewed("731942", "told", by="hand")
    assert lostfound.load_reviewed()["731942"]["pairs"]              # what was told stays on record
    list_post("موجودات اخرى", line="اكسنت مضلع شاسي 731942 على صاحبها الاتصال")
    assert lostfound.judge(lostfound.scan(conn, watches=[]), 10, ask=answer("owner match"))["read"] == 0
    with pytest.raises(lostfound.VerdictKept):
        lostfound.set_reviewed("731942", "unclear", by="claude-auto (t)", found_ctxs=["new"])


# ----------------------------------------- the independent audit, round 3 --
@pytest.mark.parametrize("phone", [
    "+ 33 6 12 34 56 78", "+ 249 91 234 5678", "+\n249 912 345 678", "91 234 5678", "912 345 678",
    "09123 45678", "0912 34 56 78"])
def test_spaced_prefixes_and_grouped_local_numbers_never_reach_the_reader(env, phone):
    found_list()
    post(f"بوست View more comments سارة اكسنت مضلع شاسي 731942 اتصال {phone} Reply Share",
         [car("731942", "Hyundai", "Accent")])
    cand, = lostfound.scan(db.connect(), watches=[])
    text = lostfound.evidence(cand)["owner_side"][0]["text"]
    assert "731942" in text and "<phone>" in text
    assert not any(ch.isdigit() for ch in text.replace("731942", ""))


def test_a_plus_sign_before_list_numbers_is_not_a_phone():
    for text in ("+ 118204 731942 220815", "توسان + 5512077 660318"):
        assert lostfound.mask_phones(text) == text


def test_an_identical_newer_copy_does_not_take_over_an_approval(env):
    a = found_list()
    search_post()
    conn = db.connect()
    lostfound.judge(lostfound.scan(conn, watches=[]), 10, ask=answer("owner match"))
    copy = found_list()                                              # the same text, word for word
    cands = lostfound.scan(conn, watches=[])
    assert cands[0]["found"][0]["post_id"] == copy and cands[0]["found"][0]["copies"] == 2
    (view, _), = lostfound.matches(cands)
    assert [f["post_id"] for f in view["found"]] == [a]
    assert link(a) in lostfound.compose_reply(view) and link(copy) not in lostfound.compose_reply(view)
    # the approved post gone from the candidate: no stand-in, and it is read again
    for f in cands[0]["found"]:
        f["members"] = [m for m in f["members"] if m["post_id"] != a]
    assert lostfound.matches(cands) == []
    assert lostfound.needs_reading(cands[0], lostfound.load_reviewed())


def test_a_line_added_anywhere_in_the_post_is_another_text():
    row = {"chassis": "731942", "chassis_norm": "731942"}
    one = lostfound.found_entry(FOUND_LIST + "ب" * 400, row, 9)
    two = lostfound.found_entry(FOUND_LIST + "ب" * 400 + " تنبيه: تم تسليم هذه العربة", row, 9)
    assert one["excerpt"] == two["excerpt"] and one["fp"] != two["fp"]


def test_a_hand_match_whose_post_is_gone_is_read_once_not_forever(env):
    a = found_list()
    owner = search_post()
    cands = lostfound.scan(db.connect(), watches=[])
    hand(cands[0], "match", [lostfound.pair_of(cands[0], owner, a)])
    for f in cands[0]["found"]:                                      # same line, other posts only
        f["members"] = [dict(m, post_id=m["post_id"] + 1000, fp="0" * 16) for m in f["members"]]
        f["post_id"], f["fp"] = f["members"][0]["post_id"], f["members"][0]["fp"]
    reads = [lostfound.judge(cands, 10, ask=answer("unclear")) for _ in range(3)]
    assert [(r["read"], r["kept"]) for r in reads] == [(1, 0), (0, 0), (0, 0)]


@pytest.mark.parametrize("pairs", [1, True, "A1:B1", {"owner": "A1", "found": "B1"}, [1, None, "x"]])
def test_malformed_pairs_do_not_stop_the_run(env, pairs):
    found_list(), search_post()
    res = lostfound.judge(lostfound.scan(db.connect(), watches=[]), 10,
                          ask=answer("owner match", pairs=pairs))
    assert res["read"] == 1 and res["matches"] == []
    assert lostfound.load_reviewed()["731942"]["verdict"] == "unclear"


def told_setup(env, monkeypatch):
    from carhunt import leadlog
    monkeypatch.setattr(leadlog, "LOG_JSON", env / "lead_log.json")
    found_list(), search_post()
    cands = lostfound.scan(db.connect(), watches=[])
    lostfound.save_candidates(cands)
    lostfound.judge(cands, 10, ask=answer("owner match"))
    return leadlog, cands


def test_a_decision_made_while_telling_is_not_overwritten(env, monkeypatch):
    leadlog, cands = told_setup(env, monkeypatch)
    real = leadlog.record_sent

    def sent_then_a_person_rejects(*a, **k):
        e = real(*a, **k)
        hand(cands[0], "different car")
        return e
    monkeypatch.setattr(leadlog, "record_sent", sent_then_a_person_rejects)
    with pytest.raises(lostfound.VerdictKept):
        lostfound.mark_told("731942")
    assert lostfound.load_reviewed()["731942"]["verdict"] == "different car"
    assert len(leadlog.load()) == 1                                   # the lead that WAS told is on record


def test_two_owners_of_one_number_are_told_one_at_a_time(env, monkeypatch):
    from carhunt import leadlog
    monkeypatch.setattr(leadlog, "LOG_JSON", env / "lead_log.json")
    a = found_list()
    one = search_post()
    two = owner_post("مفقود اكسنت مضلع ابيض رقم الشاسي 731942 الرجاء المساعدة")
    cands = lostfound.scan(db.connect(), watches=[])
    lostfound.save_candidates(cands)
    hand(cands[0], "match", [lostfound.pair_of(cands[0], one, a), lostfound.pair_of(cands[0], two, a)])
    with pytest.raises(LookupError, match="--owner"):
        lostfound.mark_told("731942")
    lostfound.mark_told("731942", owner_post=one)
    assert lostfound.load_reviewed()["731942"]["verdict"] == "match"          # the other is still owed
    assert [v["claims"][0]["post_id"] for v, _ in lostfound.matches()] == [two]
    lostfound.mark_told("731942", owner_post=one)                             # again: nothing new
    lostfound.mark_told("731942", owner_post=two)
    assert lostfound.load_reviewed()["731942"]["verdict"] == "told" and lostfound.matches() == []
    assert sorted(e["source"] for e in leadlog.load()) == sorted(
        f"{lostfound.TOLD_SOURCE} (owner post {x})" for x in (one, two))
    assert len(leadlog.load()) == 2


def test_two_told_calls_at_once_log_one_lead(env, monkeypatch):
    import threading
    leadlog, _ = told_setup(env, monkeypatch)
    errors = []

    def go():
        try:
            lostfound.mark_told("731942")
        except Exception as e:                                         # pragma: no cover
            errors.append(e)
    threads = [threading.Thread(target=go) for _ in range(4)]
    [t.start() for t in threads]
    [t.join() for t in threads]
    assert not errors and len(leadlog.load()) == 1
    assert lostfound.load_reviewed()["731942"]["verdict"] == "told"


# ----------------------------------------- the independent audit, round 4 --
@pytest.mark.parametrize("contact", [
    "واتساب 91 2345678", "واتساب 091234 5678", "واتس: 91 2345678", "اتصال على 091234 5678",
    "للتواصل 9123 45678", "ت تلفون 91-2345678", "اتصل على الرقم 091234 5678", "WhatsApp 91 2345678",
    "تواصل واتساب 912 3456 78"])
def test_digits_after_a_contact_word_never_reach_the_reader(env, contact):
    found_list()
    post(f"مفقود اكسنت مضلع شاسي 731942 {contact} شكرا", [car("731942", "Hyundai", "Accent")])
    seen = []
    lostfound.judge(lostfound.scan(db.connect(), watches=[]), 10, ask=answer("unclear", seen=seen))
    text = seen[0]["owner_side"][0]["text"]
    assert "731942" in text and "<phone>" in text
    assert not any(ch.isdigit() for ch in text.replace("731942", ""))


def test_a_contact_word_does_not_hide_the_number_under_review_or_a_short_one():
    assert lostfound.mask_phones("للتواصل 731942 شاسي", ["731942"]) == "للتواصل 731942 شاسي"
    assert lostfound.mask_phones("اتصال موديل 2015") == "اتصال موديل 2015"
    assert lostfound.mask_phones("اتصال 2015") == "اتصال 2015"
    assert lostfound.mask_phones("hotel 1234567") == "hotel 1234567"
    # the number under review right after the phone stays, the phone goes
    assert lostfound.mask_phones("واتساب 91 2345678 731942", ["731942"]) == "واتساب <phone> 731942"


def test_what_was_told_is_recorded_from_the_approval_not_from_a_later_scan(env, monkeypatch):
    from carhunt import leadlog
    monkeypatch.setattr(leadlog, "LOG_JSON", env / "lead_log.json")
    a = found_list()
    b = list_post("موجودات ولاية اخرى", line="7- اكسنت مضلع رمادي شاسي 731942 موديل 2015")
    owner = search_post()
    cands = lostfound.scan(db.connect(), watches=[])
    hand(cands[0], "match", [lostfound.pair_of(cands[0], owner, a), lostfound.pair_of(cands[0], owner, b)])
    pair = lostfound.load_reviewed()["731942"]["pairs"][0]
    assert pair["found"] == a and pair["found_url"] == link(a)
    # a later scan no longer holds the first post, and holds the second with another text
    for f in cands[0]["found"]:
        f["members"] = [dict(m, fp="0" * 16) for m in f["members"] if m["post_id"] != a]
    cands[0]["found"] = [f for f in cands[0]["found"] if f["members"]]
    lostfound.save_candidates(cands)
    assert lostfound.matches() == []
    e = lostfound.mark_told("731942", owner_post=owner)
    assert e["post_ids"] == sorted([a, b])
    assert lostfound.load_reviewed()["731942"]["verdict"] == "told"
    # and with no candidates file at all, a retry still finds its entry
    lostfound.CANDIDATES.unlink()
    assert lostfound.mark_told("731942")["id"] == e["id"] and len(leadlog.load()) == 1


def test_an_interrupted_told_is_finished_after_a_rescan_changed_the_candidate(env, monkeypatch):
    leadlog, cands = told_setup(env, monkeypatch)
    real = lostfound._set_told
    monkeypatch.setattr(lostfound, "_set_told", lambda *a, **k: (_ for _ in ()).throw(OSError("disk")))
    with pytest.raises(OSError):
        lostfound.mark_told("731942")
    monkeypatch.setattr(lostfound, "_set_told", real)
    lostfound.save_candidates([])                                     # the rescan dropped it
    lostfound.mark_told("731942")
    assert len(leadlog.load()) == 1
    assert lostfound.load_reviewed()["731942"]["told_claims"]


def test_a_told_owner_does_not_keep_another_owners_changed_list_unread(env):
    hilux_list = list_post("حصر عربات موجودة بالحوش", model="Hilux", make="Toyota",
                           line="هايلوكس دبل 731942 ابيض")
    accent_list = found_list()
    accent, hilux = search_post(), owner_post("مفقود هايلوكس دبل رقم الشاسي 731942", "Toyota", "Hilux")
    cand, = lostfound.scan(db.connect(), watches=[])
    hand(cand, "match", [lostfound.pair_of(cand, accent, accent_list),
                         lostfound.pair_of(cand, hilux, hilux_list)])
    lostfound._set_told("731942", accent, "", lostfound.load_reviewed()["731942"]["at"])
    assert not lostfound.needs_reading(cand, lostfound.load_reviewed())
    for f in cand["found"]:                                           # the Hilux list was edited
        for m in f["members"]:
            if m["post_id"] == hilux_list:
                m["fp"] = "0" * 16
    assert lostfound.matches([cand]) == []
    assert lostfound.needs_reading(cand, lostfound.load_reviewed())
    res = lostfound.judge([cand], 10, ask=answer("unclear"))
    assert (res["read"], res["kept"]) == (1, 0)
    assert lostfound.load_reviewed()["731942"]["told_claims"] == [accent]   # what was told stays told


# ----------------------------------------- the independent audit, round 5 --
def two_owners(env):
    """Accent owner -> Accent list and Hilux owner -> Hilux list, both approved by a person."""
    hilux_list = list_post("حصر عربات موجودة بالحوش", model="Hilux", make="Toyota",
                           line="هايلوكس دبل 731942 ابيض")
    accent_list = found_list()
    accent, hilux = search_post(), owner_post("مفقود هايلوكس دبل رقم الشاسي 731942", "Toyota", "Hilux")
    cand, = lostfound.scan(db.connect(), watches=[])
    hand(cand, "match", [lostfound.pair_of(cand, accent, accent_list),
                         lostfound.pair_of(cand, hilux, hilux_list)])
    return cand, accent, accent_list, hilux, hilux_list


def edit(cand, post_id):
    """The post's text changed since it was approved: a rescan gives it another fingerprint."""
    for f in cand["found"]:
        if f["post_id"] == post_id:
            f["fp"] = "0" * 16
        for m in f["members"]:
            if m["post_id"] == post_id:
                m["fp"] = "0" * 16


@pytest.mark.parametrize("verdict", ["unclear", "different car", "not a found list", "not an owner post"])
def test_rereading_one_owner_keeps_the_other_owners_approval(env, verdict):
    cand, accent, accent_list, hilux, hilux_list = two_owners(env)
    edit(cand, hilux_list)                                        # only the Hilux list changed
    assert lostfound.needs_reading(cand, lostfound.load_reviewed())
    res = lostfound.judge([cand], 10, ask=answer(verdict))
    assert (res["read"], res["kept"], res["matches"]) == (1, 0, ["731942"])
    r = lostfound.load_reviewed()["731942"]
    assert r["verdict"] == "match" and r["by"] == "hand"
    assert [(p["claim"], p["found"]) for p in r["pairs"]] == [(accent, accent_list)]
    (view, _), = lostfound.matches([cand])
    assert view["claims"][0]["post_id"] == accent and view["found"][0]["post_id"] == accent_list
    # and it is settled: nothing reads it again
    assert [lostfound.judge([cand], 10, ask=answer(verdict))["read"] for _ in range(2)] == [0, 0]


def test_a_rereading_that_finds_a_new_pair_adds_it_to_the_one_that_stands(env):
    cand, accent, accent_list, hilux, hilux_list = two_owners(env)
    edit(cand, hilux_list)
    claims, found = lostfound.shown(cand, lostfound.load_reviewed()["731942"])
    a = next(i for i, c in enumerate(claims, 1) if c["post_id"] == hilux)
    b = next(i for i, f in enumerate(found, 1) if f["post_id"] == hilux_list)
    lostfound.judge([cand], 10, ask=answer("owner match", pairs=[{"owner": f"A{a}", "found": f"B{b}"}]))
    r = lostfound.load_reviewed()["731942"]
    assert sorted((p["claim"], p["found"]) for p in r["pairs"]) == sorted(
        [(accent, accent_list), (hilux, hilux_list)])
    assert {v["claims"][0]["post_id"] for v, _ in lostfound.matches([cand])} == {accent, hilux}


def test_the_record_of_a_told_owner_survives_a_rereading(env, monkeypatch):
    from carhunt import leadlog
    monkeypatch.setattr(leadlog, "LOG_JSON", env / "lead_log.json")
    cand, accent, accent_list, hilux, hilux_list = two_owners(env)
    lostfound.mark_told("731942", owner_post=accent)
    edit(cand, hilux_list)
    lostfound.judge([cand], 10, ask=answer("different car"))
    r = lostfound.load_reviewed()["731942"]
    assert r["verdict"] == "different car" and r["told_claims"] == [accent]
    assert [(p["claim"], p["found"]) for p in r["pairs"]] == [(accent, accent_list)]
    assert lostfound.mark_told("731942", owner_post=accent)["post_ids"] == [accent_list]
    assert len(leadlog.load()) == 1


@pytest.mark.parametrize("contact", [
    "تلفوني 91 2345678", "للتواصل بالرقم 91 2345678", "واتساب 91 2345678 / 92 3456789",
    "واتسابي 91 2345678", "هاتفه 091234 5678", "اتصال على الرقم 91 2345678",
    "تلفون 91 2345678 او 92 3456789", "واتساب معي 91 2345678", "جوال: 91-2345678، 92-3456789",
    "للتواصل واتساب برقم 91 2345678 و 92 3456789"])
def test_every_labelled_contact_is_hidden_from_the_reader(env, contact):
    found_list()
    post(f"مفقود اكسنت مضلع شاسي 731942 {contact} شكرا", [car("731942", "Hyundai", "Accent")])
    cand, = lostfound.scan(db.connect(), watches=[])
    text = lostfound.evidence(cand)["owner_side"][0]["text"]
    assert "731942" in text and "<phone>" in text
    assert not any(ch.isdigit() for ch in text.replace("731942", "")), text


def test_a_contact_word_cut_off_by_the_excerpt_still_hides_its_number(env):
    rows = [car(str(300001 + i)) for i in range(18)] + [car("731942", "Hyundai", "Accent")]
    post("حصر عربات موجودة\nواتساب 91 2345678\n"
         + "".join(f"توسان {300001 + i}\n" for i in range(18)) + "اكسنت 731942", rows)
    search_post()
    cand, = lostfound.scan(db.connect(), watches=[])
    side = lostfound.evidence(cand)["found_side"][0]
    for text in (side["text_around_the_number"], side["start_of_post"]):
        assert "2345678" not in text and "91 23" not in text
    assert "731942" in side["text_around_the_number"] and "300018" in side["text_around_the_number"]


def test_every_left_edge_of_an_excerpt_keeps_a_labelled_phone_hidden():
    text = "حصر عربات موجودة واتساب 91 2345678 " + "توسان 300001 " * 30 + "اكسنت 731942"
    for lo in range(0, 60):
        out = lostfound.shown_cut(text, lo, lo + 200, ["731942"])
        assert "2345678" not in out and "345678" not in out, lo


def test_a_number_under_review_right_after_a_contact_word_is_shown(env):
    assert "731942" in lostfound.shown_cut("للتواصل 731942 او 0912345678", 0, 60, ["731942"])
    assert lostfound.mask_phones("واتساب 0912345678 / 731942", ["731942"]) == "واتساب <phone> / 731942"


# ----------------------------------------- the independent audit, round 6 --
@pytest.mark.parametrize("contact", [
    "للاتصال والاستفسار 91 2345678", "رقم الواتساب الخاص بي 91 2345678",
    "للتواصل مع صاحب العربة 91 2345678", "الاتصال على اخوي محمد 091234 5678",
    "واتساب فقط بدون اتصال 91 2345678", "تلفون البيت الجديد: 91-2345678",
    "للاستفسار 91 2345678", "اتصل بي في اي وقت 91 2345678"])
def test_ordinary_words_between_a_contact_word_and_its_number_do_not_free_it(env, contact):
    found_list()
    post(f"مفقود اكسنت مضلع رقم الشاسي 731942 {contact}", [car("731942", "Hyundai", "Accent")])
    seen = []
    lostfound.judge(lostfound.scan(db.connect(), watches=[]), 10, ask=answer("unclear", seen=seen))
    text = seen[0]["owner_side"][0]["text"]
    assert "731942" in text and "<phone>" in text
    assert not any(ch.isdigit() for ch in text.replace("731942", "")), text


@pytest.mark.parametrize("text", [
    "واتساب كورولا 223456789 اكسنت 7654321", "للتواصل توسان 2012 شاسي 1234567",
    "اتصال رقم الشاسي 1234567", "واتساب بوكس 8765432", "تواصل لوحة 1234567",
    "اتصال " + "كلمة " * 5 + "1234567"])
def test_a_vehicle_word_between_a_contact_word_and_digits_keeps_them_visible(text):
    assert lostfound.mask_phones(text) == text


def test_masking_twice_changes_nothing():
    text = "موجود اكسنت 731942 واتساب 91 2345678\n5512077 660318"
    once = lostfound.mask_phones(text)
    assert once == "موجود اكسنت 731942 واتساب <phone>\n5512077 660318"
    assert lostfound.mask_phones(once) == once and lostfound.mask_phones(once, ["731942"]) == once


def test_the_fifth_number_under_one_label_is_hidden_at_any_cut():
    chain = "واتساب " + "   /   ".join(
        ["91   2345678", "92   3456789", "93   4567890", "94   5678901", "95   6789012"])
    text = chain + " " + "ب" * 250 + " اكسنت 731942"
    for lo in range(0, len(chain) + 5):
        out = lostfound.shown_cut(text, lo, lo + 200, ["731942"])
        assert not any(ch.isdigit() for ch in out), (lo, out[:40])


def test_a_number_under_review_written_in_groups_is_not_taken_for_a_phone(env):
    post("حصر عربات موجودة اكسنت شاسي 091 2345678\nتوسان 300001\nكليك 300002\nبوكس 300003\n"
         "كورولا 300004\nافانتي 300005\nسوناتا 300006\nهايس 300007\n",
         [car("091 2345678", "Hyundai", "Accent")] + [car(str(300001 + i)) for i in range(7)])
    post("اكسنت 0912345678", [car("0912345678", "Hyundai", "Accent",
                                   description="تعليق من صاحب العربة: اكسنت")])
    cand, = lostfound.scan(db.connect(), watches=[])
    side = lostfound.evidence(cand)["found_side"][0]
    assert "091 2345678" in side["text_around_the_number"] and "<phone>" not in side["text_around_the_number"]
    assert lostfound.mask_phones("واتساب 091 2345678", ["0912345678"]) == "واتساب 091 2345678"
    assert lostfound.mask_phones("واتساب 091 7654321", ["0912345678"]) == "واتساب <phone>"


def test_a_long_owner_post_shows_the_reader_its_number(env):
    found_list()
    post("مفقود " + "تفاصيل العربة " * 40 + " اكسنت شاسي 731942",
         [car("731942", "Hyundai", "Accent")])
    cand, = lostfound.scan(db.connect(), watches=[])
    text = lostfound.evidence(cand)["owner_side"][0]["text"]
    assert "731942" in text and len(text) <= 520


def test_two_numbers_typed_as_one_after_a_contact_word_are_hidden():
    assert lostfound.mask_phones("للاتصال بي الارقام التالية 0912345678091234") == "للاتصال بي الارقام التالية <phone>"


# ----------------------------------------- the independent audit, round 7 --
def test_a_longer_phone_that_contains_the_digits_under_review_is_hidden(env):
    assert lostfound.mask_phones("واتساب 091 234 5678", ["2345678"]) == "واتساب <phone>"
    assert lostfound.mask_phones("واتساب 091 2345678", ["2345678"]) == "واتساب <phone>"
    assert lostfound.mask_phones("091 2345678", ["2345678"]) == "<phone>"
    # ... while the number itself, where it stands alone, is shown
    assert (lostfound.mask_phones("شاسي 2345678 واتساب 091 234 5678", ["2345678"])
            == "شاسي 2345678 واتساب <phone>")
    assert lostfound.mask_phones("للتواصل 2345678", ["2345678"]) == "للتواصل 2345678"
    assert lostfound.mask_phones("اتصال 12 731942", ["731942"]) == "اتصال 12 731942"
    list_post("حصر عربات موجودة بالحوش", chassis="2345678")
    post("مفقود اكسنت مضلع شاسي 2345678 واتساب 091 234 5678", [car("2345678", "Hyundai", "Accent")])
    cand, = lostfound.scan(db.connect(), watches=[])
    text = lostfound.evidence(cand)["owner_side"][0]["text"]
    assert "شاسي 2345678" in text and "091" not in text and "5678" not in text.replace("2345678", "")


@pytest.mark.parametrize("contact", [
    "للإتصال 91 2345678", "للإستفسار 91 2345678", "للأتصال 91 2345678", "الإتصال على 91 2345678",
    "وآتساب 91 2345678", "إتصل 91 2345678"])
def test_every_spelling_of_the_alef_in_a_contact_word(env, contact):
    found_list()
    post(f"مفقود اكسنت مضلع شاسي 731942 {contact}", [car("731942", "Hyundai", "Accent")])
    cand, = lostfound.scan(db.connect(), watches=[])
    text = lostfound.evidence(cand)["owner_side"][0]["text"]
    assert "731942" in text and not any(ch.isdigit() for ch in text.replace("731942", "")), text


def test_a_contact_does_not_swallow_the_list_rows_under_it():
    assert (lostfound.mask_phones("للتواصل 91 2345678\n660318\n5512077", ["5512077"])
            == "للتواصل <phone>\n660318\n5512077")
    text = "اتصال -----\n5512077\n660318"
    assert lostfound.mask_phones(text, ["660318"]) == text
    assert lostfound.mask_phones(text) == text
    # a number on the line after its label is still a contact
    assert lostfound.mask_phones("واتساب:\n91 2345678") == "واتساب:\n<phone>"
    assert lostfound.mask_phones("للتواصل\n0912345678") == "للتواصل\n<phone>"


def test_a_very_wide_chain_of_contacts_is_hidden_at_any_cut():
    one = "   ".join("00447700900123")
    text = "واتساب " + "   /   ".join([one] * 5) + " نهاية"
    assert not any(ch.isdigit() for ch in lostfound.mask_phones(text))
    for lo in range(0, len(text), 3):
        for width in (20, 59, 200):
            assert not any(ch.isdigit() for ch in lostfound.shown_cut(text, lo, lo + width)), (lo, width)


def test_a_model_year_before_the_number_under_review_does_not_make_a_phone():
    for text in ("اي تن 2014\n1234567 سوزوكي", "اي تن 2014 1234567", "كورولا 2015\n9123456",
                 "واتساب كورولا 2014 1234567"):
        assert lostfound.mask_phones(text, [text.split()[-1] if "سوزوكي" not in text else "1234567"]) == text


# ----------------------------------------- the independent audit, round 8 --
@pytest.mark.parametrize("words", [
    "للمعلومات والتفاصيل والمستجدات الاضافية", "للمعلومات", "الخاص بصاحب العربة المفقودة",
    "للاستفسارات والمعلومات الاضافية والتفاصيل"])
def test_four_words_of_any_length_between_a_contact_word_and_its_number(env, words):
    found_list()
    post(f"مفقود اكسنت مضلع شاسي 731942 واتساب {words} 91 2345678", [car("731942", "Hyundai", "Accent")])
    seen = []
    lostfound.judge(lostfound.scan(db.connect(), watches=[]), 10, ask=answer("unclear", seen=seen))
    text = seen[0]["owner_side"][0]["text"]
    assert "731942" in text and not any(ch.isdigit() for ch in text.replace("731942", "")), text


def test_five_words_or_a_vehicle_word_still_leave_the_digits_visible():
    for text in ("واتساب كلمة كلمة كلمة كلمة كلمة 1234567", "واتساب للمعلومات عن الشاسي 1234567"):
        assert lostfound.mask_phones(text) == text


def test_a_country_code_before_a_tail_that_equals_the_number_under_review():
    assert lostfound.mask_phones("واتساب 249 91 2345678", ["2345678"]) == "واتساب <phone>"
    assert lostfound.mask_phones("واتساب 00249 91 2345678", ["2345678"]) == "واتساب <phone>"
    assert lostfound.mask_phones("واتساب 2014 1234567", ["1234567"]) == "واتساب 2014 1234567"


def test_digits_after_the_grouped_number_under_review_do_not_hide_it():
    assert (lostfound.mask_phones("واتساب 091 2345678 12345", ["0912345678"])
            == "واتساب 091 2345678 12345")
    assert lostfound.mask_phones("واتساب 091 2345678 / 92 3456789", ["0912345678"]).startswith("واتساب 091 2345678")
