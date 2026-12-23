"""Pre-publish mistake review (owner, Dec 23 2026): publish source deals
normally (no quality gate), but a post with an error never goes out."""
from datetime import datetime, timezone

import direct
from test_direct import SETTINGS, ctx, make_sc


def page(posts):
    now = datetime.now(timezone.utc).isoformat()
    return "\n".join(
        f'<div class="tgme_widget_message" data-post="{pid}">'
        f'<div class="tgme_widget_message_text">{text}</div>'
        f'<a class="tgme_widget_message_date"><time datetime="{now}"></time></a></div>'
        for pid, text in posts)


def run(posts, settings=None):
    sent, seen = [], {"asins": {}, "fps": {}}
    n = direct.run(make_sc(sent), settings or SETTINGS, seen, ctx(),
                   fetch=lambda ch: direct.parse_posts(page(posts)),
                   resolver=lambda u: (direct.leads.asin_from(u), None),
                   sleep=lambda x: None)
    return n, sent, seen


GOOD = ("Chan/1", "شاشة سامسونج 55 بوصة 4K سمارت<br>السعر: 1000 جنيه<br>بدلا من 2500 جنيه<br>"
        '<a href="https://www.amazon.eg/dp/B0GOOD0000">اشتري</a>')
NO_PRICE = ("Chan/2", "سماعة بلوتوث صغيرة جدا<br>عرض لفترة محدودة<br>"
            '<a href="https://www.amazon.eg/dp/B0NOPRICE0">اشتري</a>')


def test_good_deal_publishes_without_quality_gate():
    n, sent, seen = run([GOOD])
    assert n == 1 and "B0GOOD0000" in seen["asins"]


def test_single_deal_without_price_is_held():
    # owner, Dec 23 2026 (post 3535): a single product with no price is a
    # mistake, not a deal; grouped collections stay exempt (below)
    n, sent, seen = run([NO_PRICE])
    assert n == 0 and not sent


def test_grouped_collection_without_price_still_publishes():
    grouped = ("Chan/9", "تشكيلة عروض على الشباشب والشنط<br>"
               '<a href="https://www.amazon.eg/s?rh=p_89%3AOX">كل العروض</a>')
    n, sent, seen = run([grouped])
    assert n == 1


def _issues(caption, title, price, list_price=None, grouped=False):
    cleaned, _ = direct.clean_caption(caption, grouped)
    return direct.pre_publish_issues(cleaned, grouped, title, price,
                                     list_price, "https://www.amazon.eg/dp/B0X")


def test_review_holds_the_dec23_broken_posts():
    # the eight serious posts of Dec 23 2026, as published
    cases = [
        ("🛍 <b>أقراص غسالة الاطباق الكل في واحد 30 قرص من</b>\n\nباقي عروض لودفيك",
         "أقراص غسالة الاطباق الكل في واحد 30 قرص من", None, None, False, "no_price"),
        ("🛍 <b>واي بروتين تشالنجر نيوتريشن بالشوكولاتة 850 جرام</b>\n\n"
         "✅ السعر: <b>2 جنيه</b>\n\nاشتري 3 بسعر 2 من سبراي ماء الذهب",
         "واي بروتين تشالنجر نيوتريشن بالشوكولاتة 850 جرام", 2, None, False,
         "implausible_price"),
        ("🛍 <b>مربى الفراولة البوادي 680 جم</b>\n\n✅ السعر: <b>680 جنيه</b>",
         "مربى الفراولة البوادي 680 جم", 680, None, False, "implausible_price"),
        ("❌ كان: <s>47,089 جنيه</s>\n✅ بقى: <b>33,599 جنيه</b>\n📉 خصم <b>28%</b>",
         "", 33599, 47089, False, "title_line_missing"),
        ("🛍 <b>النسخة ال 5G كما موضح فى الصورة علشان في نسخة 4G من نفس الفون</b>\n\n"
         "❌ كان: <s>23,850 جنيه</s>\n✅ بقى: <b>17,799 جنيه</b>\n📉 خصم <b>25%</b>",
         "النسخة ال 5G كما موضح فى الصورة علشان في نسخة 4G من نفس الفون",
         17799, 23850, False, "fragment_title"),
        ("🛍 <b>بالكود الس8اعة</b>\n\n❌ كان: <s>78 جنيه</s>\n"
         "✅ بقى: <b>64 جنيه</b>\n📉 خصم <b>17%</b>",
         "بالكود الس8اعة", 64, 78, False, "marketing_title"),
        ("🧺 <b>تشكيلة عروض مجمعة</b>\n\n"
         "🛍 <b>موبايل Infinix SMART 20 4G نسخة 4 رام و 64 جيجا</b>",
         "موبايل Infinix SMART 20 4G نسخة 4 رام و 64 جيجا", None, None, True,
         "grouped_single_product"),
        ("🛍 <b>توفرت من جديد وبتخلص بسرعه</b>\n\n❌ كان: <s>3,750 جنيه</s>\n"
         "✅ بقى: <b>2,300 جنيه</b>\n📉 خصم <b>38%</b>\n\nو 5570ج\n\n"
         "للدعم والاستفسارات: في ال\n\n& جميع كوبونات الخصم",
         "توفرت من جديد وبتخلص بسرعه", 2300, 3750, False, "marketing_title"),
    ]
    for caption, title, price, was, grouped, want in cases:
        assert want in _issues(caption, title, price, was, grouped), (want, title)


def test_review_passes_sound_posts():
    # real sound posts of the same day, incl. 200 g coffee at 200 EGP
    cases = [
        ("🛍 <b>قهوة سادة فاتحة العبد 200 جم</b>\n\n✅ السعر: <b>200 جنيه</b>",
         "قهوة سادة فاتحة العبد 200 جم", 200, None),
        ("🛍 <b>حبوب ذرة جافة من مستر فود، 500 جرام</b>\n\n"
         "❌ كان: <s>55 جنيه</s>\n✅ بقى: <b>43 جنيه</b>\n📉 خصم <b>21%</b>",
         "حبوب ذرة جافة من مستر فود، 500 جرام", 43, 55),
        ("🛍 <b>ماكينة حلاقة فلامينجو للنساء من ايليت</b>\n\n✅ السعر: <b>19 جنيه</b>",
         "ماكينة حلاقة فلامينجو للنساء من ايليت", 19, None),
        ("🛍 <b>طقم سكاكين كامل من ترامونتينا 9 قطع</b>\n\n"
         "✅ السعر: <b>849 جنيه</b>\n\nخصم لحد 150 جنيه بالكوبون",
         "طقم سكاكين كامل من ترامونتينا 9 قطع", 849, None),
    ]
    for caption, title, price, was in cases:
        assert _issues(caption, title, price, was) == [], title


def test_weak_discount_still_publishes():
    weak = ("Chan/3", "كوباية زجاج كبيرة للعصير<br>السعر: 95 جنيه<br>بدلا من 100 جنيه<br>"
            '<a href="https://www.amazon.eg/dp/B0WEAK0000">اشتري</a>')
    n, sent, seen = run([weak])
    assert n == 1  # no quality gate: only mistakes are held


def test_review_catches_mismatched_price_and_discount():
    cap = "🛍 <b>منتج تجريبي طويل</b>\n\n✅ بقى: <b>900 جنيه</b>\n📉 خصم <b>50%</b>"
    issues = direct.pre_publish_issues(cap, False, "منتج تجريبي طويل", 1000, 2500,
                                       "https://www.amazon.eg/dp/B0X")
    assert "price_line_mismatch" in issues
    assert "discount_line_mismatch" in issues


def test_review_catches_source_leak_and_bad_title():
    cap = "🛍 <b>link</b>\n\n✅ السعر: <b>100 جنيه</b>\nتابعنا t.me/SomeChannel"
    issues = direct.pre_publish_issues(cap, False, "link", 100, None,
                                       "https://www.amazon.eg/dp/B0X",
                                       source_channels=["SomeChannel"])
    assert "bad_title" in issues
    assert "source_link_leak" in issues
    assert "source_name_leak" in issues
