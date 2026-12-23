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


def test_deal_without_price_publishes_without_invented_price():
    n, sent, seen = run([NO_PRICE])
    assert n == 1
    assert "✅" not in sent[0]["caption"] and "📉" not in sent[0]["caption"]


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
