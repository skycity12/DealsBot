"""Post-publish self-review (owner, Dec 22 2026): broken posts 3506/3507."""
from types import SimpleNamespace

import direct

CAP_3506 = """🧺 <b>تشكيلة عروض مجمعة</b>

🛍 <b>زجاجة مياة ترايتن من تانك 800 مل</b>

خالية من مادة BPA وآمنة للمياة والعصائر - مانعة التسريب ومقاومة للبقع والرائحة
خلاط شخصي سمارت من تانك 800 وات موديل
OK-1078
ب 2,499ج

⏱️ الأسعار والعروض داخل اللينك ممكن تتغير في أي لحظة

📢 اشترك في «صيّاد العروض» عشان توصلك أقوى العروض أول بأول"""

CAP_3507 = """💰 <b>عرض حلو</b>

🛍 <b>تكييف تورنيدو اسبليت موديل TY-X30CEE</b>

❌ كان: <s>79,310 جنيه</s>
✅ بقى: <b>53,240 جنيه</b>
📉 خصم <b>32%</b>
ب 53,240: بالنسبة لمنتجات العربي, بعد الشراء من امازون تواصل مع خدمة عملاء العربي

⏱️ السعر ممكن يتغير في أي لحظة"""


def test_clean_caption_3506_grouped_leak_removed():
    cleaned, issues = direct.clean_caption(CAP_3506, grouped=True)
    assert "خلاط" not in cleaned and "OK-1078" not in cleaned and "2,499" not in cleaned
    assert "زجاجة مياة" in cleaned and "grouped_price_leak" in issues
    assert direct.clean_caption(cleaned, grouped=True)[0] == cleaned   # idempotent


def test_clean_caption_3507_condition_price_repeat_stripped():
    cleaned, issues = direct.clean_caption(CAP_3507)
    assert "ب 53,240:" not in cleaned
    assert "بالنسبة لمنتجات العربي" in cleaned
    assert "condition_price_repeat" in issues
    assert direct.clean_caption(cleaned)[0] == cleaned


def test_clean_caption_offer_link_and_dup_discount():
    cap = "🛒 <b>عرض جديد</b>\n\n🛍 <b>Offer Link</b>\nلون اسود\n📉 خصم <b>30%</b>\nخصم 28%\n✅ السعر: <b>99 جنيه</b>"
    cleaned, issues = direct.clean_caption(cap)
    assert "Offer Link" not in cleaned and "خصم 28%" not in cleaned
    assert "offer_link_title" in issues


def test_read_specs_grouped_second_product_does_not_leak():
    specs = direct.read_specs(
        ["زجاجة مياة ترايتن من تانك 800 مل", "خالية من مادة BPA وآمنة للمياة والعصائر",
         "خلاط شخصي سمارت من تانك 800 وات موديل", "OK-1078", "ب 2,499ج"],
        "زجاجة مياة ترايتن من تانك 800 مل", None, None, None)
    assert specs == ["خالية من مادة BPA وآمنة للمياة والعصائر"]


def test_read_specs_condition_line_price_prefix_stripped():
    specs = direct.read_specs(
        ["ب 53,240: بالنسبة لمنتجات العربي, بعد الشراء من امازون تواصل مع خدمة عملاء العربي"],
        "تكييف تورنيدو", 53240, 79310, None)
    assert specs and specs[0].startswith("بالنسبة لمنتجات العربي")


def test_read_title_joins_model_code_line():
    title = direct.read_title(["خلاط شخصي سمارت من تانك 800 وات موديل", "OK-1078", "ب 2,499ج"])
    assert title.endswith("موديل OK-1078")


def _sc(edits, deletes, ok=True):
    return SimpleNamespace(
        DRY_RUN=False,
        edit_caption=lambda mid, cap, link, handle: (edits.append((mid, cap, link)) or ok),
        delete_message=lambda mid: (deletes.append(mid) or ok))


def test_self_review_edits_fixable_and_registers():
    edits, deletes, book = [], [], {}
    direct._register_published(book, 3507, "fp1", CAP_3507, 1000.0)
    action = direct.self_review(_sc(edits, deletes), {}, book, 3507, CAP_3507,
                                "https://x", False, "fp1", 1000.0)
    assert action == "edited" and edits[0][0] == 3507
    assert "ب 53,240:" not in edits[0][1]
    assert book["published"]["3507"]["fp"] == "fp1"


def test_self_review_deletes_duplicate_fingerprint():
    edits, deletes, book = [], [], {}
    direct._register_published(book, 3400, "fp1", "cap", 1000.0)
    direct._register_published(book, 3500, "fp1", "cap", 1100.0)
    action = direct.self_review(_sc(edits, deletes), {}, book, 3500, "cap",
                                "https://x", False, "fp1", 1100.0)
    assert action == "deleted_duplicate" and deletes == [3500]
    assert "3500" not in book["published"]


def test_repair_known_posts_once_with_guard():
    edits, deletes, book = [], [], {}
    sc = _sc(edits, deletes)
    direct.repair_known_posts(sc, {"channel_handle": "@Offerhunter2026"}, book, 1000.0,
                              get=lambda url: SimpleNamespace(status_code=404, text=""))
    assert [e[0] for e in edits] == [3506, 3507]
    assert "خلاط" not in edits[0][1] and "ب 53,240:" not in edits[1][1]
    direct.repair_known_posts(sc, {"channel_handle": "@Offerhunter2026"}, book, 2000.0,
                              get=lambda url: SimpleNamespace(status_code=404, text=""))
    assert len(edits) == 2                       # done: never edited again


def test_repair_known_posts_stops_after_three_failures():
    edits, book = [], {}
    sc = _sc(edits, [], ok=False)
    for i in range(5):
        direct.repair_known_posts(sc, {}, book, 1000.0 + i,
                                  get=lambda url: SimpleNamespace(status_code=404, text=""))
    assert len(edits) == 6                       # 2 posts x 3 attempts, then stop
