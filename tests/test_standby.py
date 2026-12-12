"""Standby lead channels: an active channel that goes quiet is stood in for
(owner, Dec 12 2026)."""

import time

import scanner


def _seen():
    return {"leads": {"posts": {}, "asins": {}}}


def _settings(**kw):
    s = {"lead_channels": ["Mego_Reviews", "Deals3alMashy", "EgyDiscounts", "AmazonEgyptOffers"],
         "standby_channels": ["Discontly"],
         "standby_enabled": True,
         "standby_max": 2,
         "standby_stall_hours": 24}
    s.update(kw)
    return s


def test_nothing_stalled_means_active_only():
    seen = _seen()
    now = time.time()
    chans, swaps = scanner.pick_lead_channels(_settings(), seen, now)
    assert chans == ["Mego_Reviews", "Deals3alMashy", "EgyDiscounts", "AmazonEgyptOffers"]
    assert swaps == []
    assert set(seen["leads"]["channels"]) == set(chans)


def test_flag_off_keeps_standby_out():
    seen = _seen()
    now = time.time()
    seen["leads"]["channels"] = {}
    for ch in _settings()["lead_channels"]:
        seen["leads"]["channels"][ch] = {"last_new": now - 30 * 3600}
    chans, swaps = scanner.pick_lead_channels(_settings(standby_enabled=False), seen, now)
    assert "Discontly" not in chans
    assert swaps == []


def test_stalled_channel_is_replaced_by_standby():
    seen = _seen()
    now = time.time()
    seen["leads"]["channels"] = {
        "Mego_Reviews": {"last_new": now - 30 * 3600},
        "Deals3alMashy": {"last_new": now - 60},
        "EgyDiscounts": {"last_new": now - 60},
        "AmazonEgyptOffers": {"last_new": now - 60},
    }
    chans, swaps = scanner.pick_lead_channels(_settings(), seen, now)
    assert chans[-1] == "Discontly"
    assert len(chans) == 5
    assert swaps == [{"out": "Mego_Reviews", "in": "Discontly", "stalled_hours": 30.0}]


def test_at_most_two_standbys_enter_and_the_rest_stay_out():
    seen = _seen()
    now = time.time()
    seen["leads"]["channels"] = {ch: {"last_new": now - 30 * 3600} for ch in _settings()["lead_channels"]}
    s = _settings(standby_channels=["Discontly", "Other1", "Other2"])
    chans, swaps = scanner.pick_lead_channels(s, seen, now)
    assert [c for c in chans if c in ("Discontly", "Other1", "Other2")] == ["Discontly", "Other1"]
    assert len(swaps) == 2
    assert {sw["out"] for sw in swaps} == {"Mego_Reviews", "Deals3alMashy"}


def test_standbys_are_ordered_by_last_activity():
    seen = _seen()
    now = time.time()
    seen["leads"]["channels"] = {ch: {"last_new": now - 30 * 3600} for ch in _settings()["lead_channels"]}
    seen["leads"]["channels"]["Discontly"] = {"last_new": now - 10 * 3600}
    seen["leads"]["channels"]["Other1"] = {"last_new": now - 2 * 3600}
    s = _settings(standby_channels=["Discontly", "Other1"])
    chans, swaps = scanner.pick_lead_channels(s, seen, now)
    assert chans[-2:] == ["Other1", "Discontly"]
    assert [sw["in"] for sw in swaps] == ["Other1", "Discontly"]


def test_standby_drops_out_once_the_channel_produces_again():
    seen = _seen()
    now = time.time()
    seen["leads"]["channels"] = {ch: {"last_new": now - 30 * 3600} for ch in _settings()["lead_channels"]}
    chans, swaps = scanner.pick_lead_channels(_settings(), seen, now)
    assert "Discontly" in chans
    # the stalled channels posted something: their clocks move to now
    for ch in _settings()["lead_channels"]:
        seen["leads"]["channels"][ch]["last_new"] = now
    chans2, swaps2 = scanner.pick_lead_channels(_settings(), seen, now + 60)
    assert "Discontly" not in chans2
    assert swaps2 == []


def test_a_channel_never_seen_is_not_stalled():
    seen = _seen()
    now = time.time()
    seen["leads"]["channels"] = {"Mego_Reviews": {"last_new": now - 30 * 3600}}
    chans, swaps = scanner.pick_lead_channels(_settings(), seen, now)
    # only Mego is stalled; the three fresh ones are recorded, not stalled
    assert swaps == [{"out": "Mego_Reviews", "in": "Discontly", "stalled_hours": 30.0}]
    assert "Deals3alMashy" in seen["leads"]["channels"]


def test_handles_are_normalised():
    seen = _seen()
    now = time.time()
    s = _settings(lead_channels=["@Mego_Reviews", "https://t.me/Deals3alMashy"],
                  standby_channels=["t.me/Discontly"])
    seen["leads"]["channels"] = {"Mego_Reviews": {"last_new": now - 30 * 3600}}
    chans, swaps = scanner.pick_lead_channels(s, seen, now)
    assert chans == ["Mego_Reviews", "Deals3alMashy", "Discontly"]
    assert swaps[0]["in"] == "Discontly"


# --- run counters kept in the state (owner, Dec 12 2026) ---

def test_run_stats_are_added_to_the_day():
    seen = {}
    scanner.record_run_stats(seen, {"blocked_pages": 1, "skip_not_sold_by_amazon": 2}, "2026-12-12")
    per = scanner.record_run_stats(seen, {"blocked_pages": 2}, "2026-12-12")
    assert per["blocked_pages"] == 3
    assert per["skip_not_sold_by_amazon"] == 2
    assert seen["leads"]["stats"]["2026-12-12"]["blocked_pages"] == 3


def test_run_stats_keep_the_last_run_and_seven_days():
    seen = {}
    for day in range(1, 12):
        scanner.record_run_stats(seen, {"deferred": 1}, f"2026-12-{day:02d}")
    days = sorted(seen["leads"]["stats"])
    assert len(days) == 7
    assert days[-1] == "2026-12-11"
    assert seen["leads"]["last_run"]["stats"] == {"deferred": 1}


def test_run_stats_accept_a_date_object():
    import datetime as dt
    seen = {}
    per = scanner.record_run_stats(seen, {"blocked_pages": 1}, dt.date(2026, 12, 12))
    assert per == {"blocked_pages": 1}
    assert "2026-12-12" in seen["leads"]["stats"]


# --- page pacing (owner, Dec 12 2026) ---

def test_page_pace_first_page_between_pages_and_a_long_pause():
    import random as _r
    real_sleep = scanner.time.sleep
    waits = []
    scanner.time.sleep = lambda s: waits.append(s)
    try:
        _r.seed(7)
        ctx = {}
        for _ in range(8):
            scanner.page_pace(ctx, {})
    finally:
        scanner.time.sleep = real_sleep
    assert 3 <= waits[0] <= 8
    assert any(w >= 20 for w in waits[1:])
    for w in waits[1:]:
        assert 6 <= w <= 12 or 20 <= w <= 35
    assert ctx["lead_pages"] == 8


# --- which links of a post are products (owner, Dec 12 2026) ---

def test_product_link_is_the_one_with_a_price_before_it():
    import leads
    lines = ["زيت عباد الشمس 1.5 لتر من هلا بـ146",
             "https://link.amazon/B02tV6NuA",
             "المنتجات الاكثر مبيعا",
             "https://amzn.to/4kZLgz9"]
    picked, cat, amb = leads.pick_product_links(lines, ["https://link.amazon/B02tV6NuA",
                                                        "https://amzn.to/4kZLgz9"])
    assert picked == ["https://link.amazon/B02tV6NuA"]
    assert cat == 1 and amb == 0


def test_category_words_skip_the_link_without_opening_it():
    import leads
    lines = ["عروض قوية النهاردة https://link.amazon/B0CATE0001",
             "خصومات على الحفاضات https://link.amazon/B0CATE0002"]
    picked, cat, amb = leads.pick_product_links(lines, ["https://link.amazon/B0CATE0001",
                                                        "https://link.amazon/B0CATE0002"])
    assert picked == []
    assert cat == 2


def test_at_most_two_product_links_per_post():
    import leads
    lines = ["منتج بسعر 100 https://link.amazon/B0AAAA0001",
             "منتج بسعر 200 https://link.amazon/B0AAAA0002",
             "منتج بسعر 300 https://link.amazon/B0AAAA0003"]
    picked, cat, amb = leads.pick_product_links(lines, ["https://link.amazon/B0AAAA0001",
                                                        "https://link.amazon/B0AAAA0002",
                                                        "https://link.amazon/B0AAAA0003"])
    assert len(picked) == 2
    assert cat == 1


def test_a_non_amazon_link_is_never_opened():
    import leads
    lines = ["منتج بسعر 100 https://noon.com/x", "منتج بسعر 100 https://link.amazon/B0AAAA0009"]
    picked, cat, amb = leads.pick_product_links(lines, ["https://noon.com/x",
                                                        "https://link.amazon/B0AAAA0009"])
    assert "https://noon.com/x" not in picked
    assert picked == ["https://link.amazon/B0AAAA0009"]
    assert cat == 1


def test_a_link_with_no_clear_words_is_ambiguous():
    import leads
    lines = ["منتج بسعر 100 https://link.amazon/B0AAAA0001",
             "https://link.amazon/B0AAAA0002"]
    picked, cat, amb = leads.pick_product_links(lines, ["https://link.amazon/B0AAAA0001",
                                                        "https://link.amazon/B0AAAA0002"])
    assert picked == ["https://link.amazon/B0AAAA0001"]
    assert amb == 1


# --- gaps double after a block (owner, Dec 12 2026) ---

def test_gaps_double_after_a_block_in_the_same_run():
    import random as _r
    real_sleep = scanner.time.sleep
    waits = []
    scanner.time.sleep = lambda s: waits.append(s)
    try:
        _r.seed(3)
        ctx = {"lead_blocks_run": 1, "lead_pace_every": 99}   # no burst pause in this window
        for _ in range(4):
            scanner.page_pace(ctx, {})
    finally:
        scanner.time.sleep = real_sleep
    for w in waits[1:]:
        assert 12 <= w <= 20


def test_single_only_drops_a_post_with_more_than_one_product():
    assert scanner.shape_action("single_only", 3) == "skip_multi"
    assert scanner.shape_action("single_only", 1) == "queue"


def test_the_other_shapes_keep_their_meaning():
    assert scanner.shape_action("separate", 3) == "each"
    assert scanner.shape_action("bundle", 3) == "bundle"
    assert scanner.shape_action("hold", 3) == "hold"
