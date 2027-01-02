import time
from datetime import datetime, timezone

import direct
from test_direct import SETTINGS, ctx, make_sc
from test_quality_gate import page

S = {**SETTINGS, "quiet_hours": {"start": "02:00", "end": "07:00"}, "max_alerts_per_day": 10000, "direct_max_per_run": 10,
     "direct_ranking": {"enabled": True, "daily_cap": 30}}


def run(posts, seen=None, settings=None, c=None, now=None):
    sent = []
    seen = {"asins": {}, "fps": {}} if seen is None else seen
    n = direct.run(make_sc(sent), settings or S, seen, c or ctx(),
                   fetch=lambda ch: direct.parse_posts(page(posts)),
                   resolver=lambda u: (direct.leads.asin_from(u), None),
                   sleep=lambda x: None, now=now)
    return n, sent, seen


def at(hour):
    tz = ctx()["tz"]
    return datetime(2027, 1, 2, hour, 5, tzinfo=tz).timestamp()


def deal(i, price, was, title=None):
    title = title or f"منتج مميز موديل X{i}00 جدا"
    return (f"Chan/{i}", f"{title}<br>السعر: {price} جنيه<br>بدلا من {was} جنيه<br>"
            f'<a href="https://www.amazon.eg/dp/B0RK{i:06d}">اشتري</a>')


def test_hour_quotas_sum_to_30():
    r = {"enabled": True}
    assert sum(direct._hour_quota(r, h) for h in range(24)) == 30
    assert direct._hour_quota(r, 8) == 1
    assert direct._hour_quota(r, 20) == 2
    assert direct._hour_quota(r, 3) == 0


def test_most_important_first_and_quota_defers_rest():
    # 20:00 peak hour quota = 2; weak first in source, strong later
    posts = [deal(1, 900, 1000), deal(2, 1000, 2500), deal(3, 500, 2000)]
    n, sent, seen = run(posts, now=at(20))
    assert n == 2
    assert "B0RK000003" in seen["asins"] and "B0RK000002" in seen["asins"]
    assert "B0RK000001" not in seen["asins"]
    assert "Chan/1" not in seen["leads"]["posts"]   # deferred, not discarded


def test_quiet_hour_quota_one_morning():
    posts = [deal(1, 1000, 2500), deal(2, 500, 2000)]
    n, sent, seen = run(posts, now=at(8))
    assert n == 1 and "B0RK000002" in seen["asins"]


def test_daily_cap_30_not_exceeded_on_rerun():
    c = ctx()
    c["base_tg"] = 30
    n, sent, seen = run([deal(1, 1000, 2500)], c=c, now=at(20))
    assert n == 0 and sent == []
    assert "Chan/1" not in seen["leads"]["posts"]


def test_quiet_hours_still_discard():
    n, sent, seen = run([deal(1, 1000, 2500)], now=at(3))
    assert n == 0 and sent == []
    assert "Chan/1" in seen["leads"]["posts"]       # discarded permanently


def test_importance_points_history_and_category():
    now = time.time()
    seen = {"asins": {}, "fps": {}, "price_history": {
        "B0HIST0000": {"tokens": direct._title_tokens("شاشة سامسونج"),
                       "obs": [[now - 86400, 2000.0]]}}}
    hist = direct.importance_score(S, seen, "B0HIST0000", "شاشة سامسونج",
                                   1000, 1500, None, "", False)
    plain = direct.importance_score(S, seen, "B0OTHER000", "منتج عادي",
                                    1000, 1500, None, "", False)
    assert hist > plain + 30
