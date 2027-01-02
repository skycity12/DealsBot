import time
from datetime import datetime, timezone

import direct
from test_direct import SETTINGS, ctx, make_sc

QUALITY = {"enabled": True, "daily_cap": 30, "hourly_cap": 2,
           "min_discount": 40, "big_saving_egp": 1000,
           "unproven_min_discount": 50, "unproven_min_saving": 300,
           "history_min_drop_vs_median": 10, "history_max_above_lowest": 5,
           "history_min_saving": 200, "grouped_min_discount": 25}
S = {**SETTINGS, "quality": QUALITY, "max_alerts_per_day": 30,
     "direct_max_per_run": 10}


def page(posts):
    now = datetime.now(timezone.utc).isoformat()
    out = []
    for post in posts:
        pid, text = post[0], post[1]
        photo = post[2] if len(post) > 2 else None
        wrap = (f'<a class="tgme_widget_message_photo_wrap" '
                f'style="width:100px;background-image:url(\'{photo}\')"></a>'
                if photo else "")
        out.append(
            f'<div class="tgme_widget_message" data-post="{pid}">{wrap}'
            f'<div class="tgme_widget_message_text">{text}</div>'
            f'<a class="tgme_widget_message_date"><time datetime="{now}"></time></a></div>')
    return "\n".join(out)


def run(posts, seen=None, settings=None, c=None, now=None):
    sent = []
    seen = {"asins": {}, "fps": {}} if seen is None else seen
    n = direct.run(make_sc(sent), settings or S, seen, c or ctx(),
                   fetch=lambda ch: direct.parse_posts(page(posts)),
                   resolver=lambda u: (direct.leads.asin_from(u), None),
                   sleep=lambda x: None, now=now)
    return n, sent, seen


STRONG = ("Chan/1", "شاشة سامسونج 55 بوصة 4K<br>السعر: 1000 جنيه<br>بدلا من 2500 جنيه<br>"
          '<a href="https://www.amazon.eg/dp/B0STRONG00">اشتري</a>')
WEAK = ("Chan/2", "سماعة بلوتوث صغيرة<br>السعر: 900 جنيه<br>بدلا من 1000 جنيه<br>"
        '<a href="https://www.amazon.eg/dp/B0WEAK0000">اشتري</a>')


def test_weak_deal_discarded_strong_unproven_passes():
    n, sent, seen = run([WEAK, STRONG])
    assert n == 1 and "B0STRONG00" in seen["asins"]
    assert "B0WEAK0000" not in seen["asins"]
    # both prices recorded as history for next time, weak one included
    assert seen["price_history"]["B0WEAK0000"]["obs"][0][1] == 900.0
    assert "Chan/2" in seen["leads"]["posts"]      # discarded, not queued


def test_fake_list_discount_rejected_by_history():
    # seen at 1000/1050 before; now "50% off" list 2000 but price is 1000:
    # list discount is theatre, history says this is the normal price
    now = time.time()
    seen = {"asins": {}, "fps": {}, "price_history": {
        "B0FAKE0000": {"tokens": direct._title_tokens("خلاط مولينكس 800 واط"),
                       "obs": [[now - 86400 * 3, 1000.0], [now - 86400, 1050.0]]}}}
    post = ("Chan/3", "خلاط مولينكس 800 واط<br>السعر: 1000 جنيه<br>بدلا من 2000 جنيه<br>"
            '<a href="https://www.amazon.eg/dp/B0FAKE0000">اشتري</a>')
    n, sent, seen = run([post], seen=seen)
    assert n == 0 and sent == []


def test_real_drop_vs_history_passes_even_with_small_list_discount():
    now = time.time()
    seen = {"asins": {}, "fps": {}, "price_history": {
        "B0REAL0000": {"tokens": direct._title_tokens("تكييف تورنيدو 4 حصان انفرتر"),
                       "obs": [[now - 86400 * 5, 60000.0], [now - 86400 * 2, 58000.0]]}}}
    post = ("Chan/4", "تكييف تورنيدو 4 حصان انفرتر<br>السعر: 50000 جنيه<br>بدلا من 55000 جنيه<br>"
            '<a href="https://www.amazon.eg/dp/B0REAL0000">اشتري</a>')
    n, sent, seen = run([post], seen=seen)
    assert n == 1


def test_hourly_cap_discards_not_queues():
    posts = [(f"Chan/{i}", f"منتج قوي موديل X{i}00 مميز جدا<br>السعر: 1000 جنيه<br>بدلا من 2500 جنيه<br>"
              f'<a href="https://www.amazon.eg/dp/B0STRONG{i:02d}">اشتري</a>')
             for i in range(1, 5)]
    n, sent, seen = run(posts)
    assert n == 2                                   # hourly budget
    assert len(seen["leads"]["posts"]) == 4         # rest discarded, no backlog


def test_daily_cap_unified_30():
    c = ctx()
    c["base_tg"] = 30
    n, sent, seen = run([STRONG], c=c)
    assert n == 0 and sent == []


def test_no_morning_burst_after_quiet():
    # 07:00 sharp, many strong deals waiting: hourly cap still applies,
    # so the morning opens with at most 2, not a burst
    tz = ctx()["tz"]
    now = datetime(2026, 12, 23, 7, 0, tzinfo=tz).timestamp()
    posts = [(f"Chan/{i}", f"منتج قوي موديل X{i}00 مميز جدا<br>السعر: 1000 جنيه<br>بدلا من 2500 جنيه<br>"
              f'<a href="https://www.amazon.eg/dp/B0STRONG{i:02d}">اشتري</a>')
             for i in range(1, 6)]
    # source posts stamped "now" by page(); run clock is 07:00 Cairo
    n, sent, seen = run(posts, now=now)
    assert n <= 2


def test_grouped_needs_real_discount_or_coupon():
    weak = ("Chan/5", "تشكيلة عروض خصم 10% على البرفيوم<br>"
            '<a href="https://www.amazon.eg/s?k=perfume&rh=p_36%3A1000">العروض</a>',
            "https://cdn.example/perfume.jpg")
    strong = ("Chan/6", "تشكيلة عروض خصم 40% على البرفيوم<br>"
              '<a href="https://www.amazon.eg/s?k=perfume&rh=p_36%3A2000">العروض</a>',
              "https://cdn.example/perfume.jpg")
    n, sent, seen = run([weak, strong])
    assert n == 1


def test_history_seeded_from_existing_seen():
    now = time.time()
    seen = {"asins": {"B0SEED0000": {"price": 1200.0, "t": now - 86400 * 4}},
            "fps": {}}
    direct._seed_price_history(seen)
    assert seen["price_history"]["B0SEED0000"]["obs"] == [[now - 86400 * 4, 1200.0]]
