"""One-time reprocess of today's gate-rejected deals (owner, Dec 23 2026)."""
from datetime import datetime, timezone

import direct
from test_direct import SETTINGS, ctx, make_sc

NOW = 1798012800          # 2026-12-23 10:00 Africa/Cairo
READ = 1797978600         # 2026-12-23 00:30 Africa/Cairo (gate was on)
QUIET_READ = READ + 3 * 3600   # 03:30 Cairo, inside quiet hours


def page(pid, text, when):
    return (f'<div class="tgme_widget_message" data-post="{pid}">'
            f'<div class="tgme_widget_message_text">{text}</div>'
            f'<a class="tgme_widget_message_date"><time datetime="{when}"></time></a></div>')


DEAL = ("شاشة سامسونج 55 بوصة 4K سمارت<br>السعر: 1000 جنيه<br>بدلا من 2500 جنيه<br>"
        '<a href="https://www.amazon.eg/dp/B0REPRO000">اشتري</a>')


def settings(until=NOW + 3600):
    return {**SETTINGS, "quiet_hours": {"start": "02:00", "end": "07:00"},
            "direct_reprocess_since": NOW - 10 * 3600,
            "direct_reprocess_until": until,
            "direct_reprocess_max_age_minutes": 780,
            "direct_reprocess_per_run": 8}


def seen_with(pid, read_t):
    old = datetime.fromtimestamp(READ, timezone.utc).isoformat()
    phash = direct._post_hash(direct.parse_posts(page(pid, DEAL, old))[0])
    return {"asins": {}, "fps": {}, "leads": {
        "posts": {pid: read_t},
        "hashes": {pid: {"h": phash, "t": read_t}},
        "done": {pid: {"t": read_t, "deals": {}}}}}


def run(seen, s):
    sent = []
    old = datetime.fromtimestamp(READ, timezone.utc).isoformat()
    n = direct.run(make_sc(sent), s, seen, ctx(),
                   fetch=lambda ch: direct.parse_posts(page("Chan/1", DEAL, old)),
                   resolver=lambda u: (direct.leads.asin_from(u), None),
                   sleep=lambda x: None, now=NOW)
    return n, sent


def test_gate_rejected_deal_from_today_publishes():
    seen = seen_with("Chan/1", READ)
    n, sent = run(seen, settings())
    assert n == 1 and "B0REPRO000" in seen["asins"]


def test_quiet_hours_discard_stays_discarded():
    seen = seen_with("Chan/1", QUIET_READ)
    n, sent = run(seen, settings())
    assert n == 0 and sent == []
    assert "Chan/1" in seen["leads"]["posts"]


def test_reprocess_window_expired_changes_nothing():
    seen = seen_with("Chan/1", READ)
    n, sent = run(seen, settings(until=NOW - 60))
    assert n == 0 and sent == []
    assert "Chan/1" in seen["leads"]["posts"]
