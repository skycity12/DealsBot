"""Cross-channel dedup (owner, Dec 22 2026): if the four source channels
post the same product, only one goes out — same ASIN, or same product under
another ASIN/variant with a reworded title and a slightly different price.
Different products with similar titles (size/model/quantity differs) both
publish. The repost policy is unchanged: 24 h floor, 24-48 h only a >=10%
drop, after 48 h any price."""
import time
from datetime import datetime, timezone

import direct
import leads
from test_direct import SETTINGS, ctx, make_sc, _post_html

RESOLVER = lambda u: (leads.asin_from(u), None)  # noqa: E731


def _body(title, price, asin):
    return (f'{title}<br>السعر {price} جنيه<br>'
            f'<a href="https://www.amazon.eg/dp/{asin}">لينك</a>')


def _run_channels(posts_by_channel, seen=None, sent=None, settings=None, now=None):
    sent = [] if sent is None else sent
    seen = {"asins": {}, "fps": {}} if seen is None else seen
    c = ctx()
    s = dict(SETTINGS, lead_channels=list(posts_by_channel))
    if settings:
        s.update(settings)
    sc = make_sc(sent)
    n = direct.run(
        sc, s, seen, c,
        fetch=lambda ch: direct.parse_posts("".join(posts_by_channel[ch])),
        resolver=RESOLVER, sleep=lambda x: None, now=now)
    return n, sent, seen, c


def test_same_product_four_channels_different_titles_prices_publishes_once():
    posts = {
        "Mego_Reviews": [_post_html("Mego_Reviews/1", _body(
            "شاشة سامسونج 55 بوصة 4K سمارت", 1250, "B0AAAAAAAA"))],
        "Deals3alMashy": [_post_html("Deals3alMashy/2", _body(
            "سامسونج شاشة سمارت 55 بوصة 4K عرض جديد", 1249, "B0BBBBBBBB"))],
        "EgyDiscounts": [_post_html("EgyDiscounts/3", _body(
            "شاشة سامسونج سمارت 4K مقاس 55 بوصة", 1299, "B0CCCCCCCC"))],
        "AmazonEgyptOffers": [_post_html("AmazonEgyptOffers/4", _body(
            "شاشة سامسونج 55 بوصة سمارت 4K", 1250, "B0AAAAAAAA"))],
    }
    n, sent, seen, c = _run_channels(posts)
    assert n == 1 and len(sent) == 1
    assert c["stats"].get("direct_skip_duplicate_product", 0) >= 2


def test_same_product_across_runs_other_asin_slight_price_blocked():
    sent, seen = [], {"asins": {}, "fps": {}}
    n, sent, seen, _ = _run_channels(
        {"ChanA": [_post_html("ChanA/1", _body(
            "سماعة سلكية Oraimo Conch 2 Neo بطول 1.2 متر", 99, "B0AAAAAAAA"))]},
        seen=seen, sent=sent)
    assert n == 1 and "B0AAAAAAAA" in seen["products"]
    n, sent, seen, c = _run_channels(
        {"ChanB": [_post_html("ChanB/2", _body(
            "Oraimo Conch 2 Neo سماعة سلكية 1.2 متر", 95, "B0BBBBBBBB"))]},
        seen=seen, sent=sent)
    assert n == 0 and len(sent) == 1
    assert c["stats"]["direct_skip_duplicate_product"] == 1


def test_different_products_similar_titles_both_publish():
    posts = {"ChanA": [
        _post_html("ChanA/1", _body("شاشة سامسونج 55 بوصة 4K سمارت", 1250, "B0AAAAAAAA")),
        _post_html("ChanA/2", _body("شاشة سامسونج 65 بوصة 4K سمارت", 1850, "B0BBBBBBBB")),
        _post_html("ChanA/3", _body("هاتف ايفون 15 برو ماكس 256 جيجا", 50000, "B0CCCCCCCC")),
        _post_html("ChanA/4", _body("هاتف ايفون 16 برو ماكس 256 جيجا", 58000, "B0DDDDDDDD")),
    ]}
    n, sent, _seen, _c = _run_channels(posts)
    assert n == 4 and len(sent) == 4


def test_repost_policy_drop_after_24h_and_any_price_after_48h():
    now = time.time()
    seen = {"asins": {}, "fps": {}, "products": {
        "B0AAAAAAAA": {"tokens": direct._title_tokens("شاشة سامسونج 55 بوصة 4K سمارت"),
                       "price": 1250.0, "t": now - 30 * 3600, "asin": "B0AAAAAAAA"}}}
    # 30 h later, price only 4% lower: still a duplicate
    n, sent, seen, _ = _run_channels(
        {"ChanB": [_post_html("ChanB/2", _body(
            "سامسونج شاشة سمارت 55 بوصة 4K", 1200, "B0BBBBBBBB"))]},
        seen=seen, now=now)
    assert n == 0 and len(sent) == 0
    # 30 h later, price 20% lower: a real drop earns the repost
    n, sent, seen, _ = _run_channels(
        {"ChanC": [_post_html("ChanC/3", _body(
            "سامسونج شاشة سمارت 55 بوصة 4K", 1000, "B0CCCCCCCC"))]},
        seen=seen, now=now)
    assert n == 1 and len(sent) == 1
    # after 48 h any price may come back
    seen["products"]["B0CCCCCCCC"]["t"] = now - 49 * 3600
    seen["products"]["B0AAAAAAAA"]["t"] = now - 49 * 3600
    n, sent, seen, _ = _run_channels(
        {"ChanD": [_post_html("ChanD/4", _body(
            "شاشة سامسونج 55 بوصة 4K سمارت", 1250, "B0DDDDDDDD"))]},
        seen=seen, sent=sent, now=now)
    assert n == 1 and len(sent) == 2


def test_legacy_fingerprint_state_still_guards():
    now = time.time()
    seen = {"asins": {}, "fps": {
        "شاشه سامسونج 55 بوصه 4k سمارت|1250.00": now - 3600}}
    n, sent, _seen, _c = _run_channels(
        {"ChanB": [_post_html("ChanB/2", _body(
            "سامسونج شاشة سمارت 55 بوصة 4K", 1240, "B0BBBBBBBB"))]},
        seen=seen, now=now)
    assert n == 0 and len(sent) == 0


def test_asin_extraction_link_forms():
    assert leads.asin_from("https://www.amazon.eg/dp/B0AAAAAAAA?tag=x-21") == "B0AAAAAAAA"
    assert leads.asin_from("https://www.amazon.eg/Samsung-TV/dp/b0aaaaaaaa") == "B0AAAAAAAA"
    assert leads.asin_from("https://www.amazon.eg/gp/product/B0BBBBBBBB") == "B0BBBBBBBB"
    assert leads.asin_from("https://www.amazon.eg/gp/aw/d/B0CCCCCCCC") == "B0CCCCCCCC"
    assert leads.asin_from("https://www.amazon.eg/gp/offer-listing/B0DDDDDDDD") == "B0DDDDDDDD"
    assert leads.asin_from("https://www.amazon.eg/exec/obidos/ASIN/B0EEEEEEEE") == "B0EEEEEEEE"
    assert leads.asin_from("https://www.amazon.eg/gp/product?asin=B0FFFFFFFF") == "B0FFFFFFFF"
    assert leads.asin_from("https://www.amazon.eg/s?k=شاشة") is None
    # resolve_product accepts the extra product routes without opening Amazon
    asin, reason = leads.resolve_product(
        "https://www.amazon.eg/gp/offer-listing/B0DDDDDDDD?tag=other-21")
    assert asin == "B0DDDDDDDD" and reason is None
    # a search page is still not a product
    asin, _reason = leads.resolve_product("https://www.amazon.eg/s?k=B0AAAAAAAA")
    assert asin is None
