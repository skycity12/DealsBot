import time
from datetime import datetime, timezone
from types import SimpleNamespace

import direct
import scanner

HTML = """
<div class="tgme_widget_message" data-post="Chan/10">
 <a class="tgme_widget_message_photo_wrap" style="width:100px;background-image:url('https://cdn.example/p10.jpg')"></a>
 <div class="tgme_widget_message_text">🔥 شاشة سامسونج 55 بوصة 4K<br>السعر: ١٬٢٥٠ جنيه<br>بدلا من 2000 جنيه<br>
   <a href="https://www.amazon.eg/dp/B012345678?tag=otherchannel-21">اشتري</a></div>
 <a class="tgme_widget_message_date"><time datetime="{now}"></time></a>
</div>
<div class="tgme_widget_message" data-post="Chan/11">
 <div class="tgme_widget_message_text">عرضين حلوين<br>
   <a href="https://www.amazon.eg/dp/B0AAAAAAAA">اول</a> <a href="https://www.amazon.eg/dp/B0BBBBBBBB">تاني</a></div>
 <a class="tgme_widget_message_date"><time datetime="{now}"></time></a>
</div>
<div class="tgme_widget_message" data-post="Chan/12">
 <div class="tgme_widget_message_text">سماعة قديمة بسعر 100 جنيه
   <a href="https://www.amazon.eg/dp/B0OLDOLD00">اشتري</a></div>
 <a class="tgme_widget_message_date"><time datetime="2020-01-01T00:00:00+00:00"></time></a>
</div>
"""


def page():
    return HTML.format(now=datetime.now(timezone.utc).isoformat())


def test_read_prices_and_title():
    assert direct.read_prices("السعر: ١٬٢٥٠ جنيه بدلا من 2000 جنيه") == (1250.0, 2000.0)
    assert direct.read_prices("بسعر 499 جنيه") == (499.0, None)
    assert direct.read_prices("خصم 50% على الشاشة") == (None, None)
    assert direct.read_prices("كان 100 السعر: 150") == (150.0, None)      # "was" below price: dropped
    lines = ["🔥🔥", "السعر: 1250 جنيه", "شاشة سامسونج 55 بوصة 4K", "https://amzn.to/x"]
    assert direct.read_title(lines) == "شاشة سامسونج 55 بوصة 4K"
    assert direct.read_title(["السعر: 100", "https://t.me/x"]) == ""


def test_post_2563_price_without_the_word_gneh_and_title_cut_at_the_price():
    text = "🔥 عجان Hosaki Flower Plus ستانلس ستيل 1300 واط 5 لتر موديل 2498 بـ 3,653ج (بدلا من 5/6 الالف"
    assert direct.read_prices(text) == (3653.0, None)
    assert direct.read_title([text]) == "عجان Hosaki Flower Plus ستانلس ستيل 1300 واط 5 لتر موديل 2498"
    assert direct.read_title(["ماكينة (جديدة) 5 لتر سعر 100"]) == "ماكينة (جديدة) 5 لتر"
    assert direct.read_prices("جهاز 1,250ج") == (1250.0, None)
    assert direct.read_prices("جهاز جديد جدا") == (None, None)


def _run(sc):
    sent, c, seen = [], ctx(), {"asins": {}, "fps": {}}
    return sent, c, seen


def test_picture_comes_from_amazon_by_asin_never_from_the_source():
    from PIL import Image
    sent, c, seen = [], ctx(), {"asins": {}, "fps": {}}
    urls, cards = [], []
    sc = make_sc(sent,
                 download_image=lambda url: (urls.append(url), Image.new("RGB", (600, 600), "red"))[1],
                 make_card=lambda img, *a, **k: (cards.append(img), b"card")[1])
    n = direct.run(sc, SETTINGS, seen, c, fetch=lambda ch: direct.parse_posts(page()),
                   resolver=lambda u: (direct.leads.asin_from(u), None), sleep=lambda x: None)
    assert n == 1
    assert urls[0] == ("https://images-eu.ssl-images-amazon.com/images/P/"
                       "B012345678.01.LZZZZZZZ.jpg")
    assert cards[0] is not None and sent[0]["card"] == b"card"
    assert sent[0]["image"] is None                      # the source's photo is never passed on
    assert not any("cdn.example" in u for u in urls)


def test_no_amazon_picture_means_a_card_with_our_logo_not_the_source_photo():
    from PIL import Image
    sent, c, seen = [], ctx(), {"asins": {}, "fps": {}}
    cards = []
    sc = make_sc(sent, download_image=lambda url: Image.new("RGB", (1, 1)),     # placeholder
                 make_card=lambda img, *a, **k: (cards.append(img), b"card")[1])
    n = direct.run(sc, SETTINGS, seen, c, fetch=lambda ch: direct.parse_posts(page()),
                   resolver=lambda u: (direct.leads.asin_from(u), None), sleep=lambda x: None)
    assert n == 1 and cards == [None] and sent[0]["image"] is None


def test_parse_posts_reads_photo_time_and_links():
    posts = {p["pid"]: p for p in direct.parse_posts(page())}
    assert posts["Chan/10"]["photo"] == "https://cdn.example/p10.jpg"
    assert posts["Chan/10"]["urls"] == ["https://www.amazon.eg/dp/B012345678?tag=otherchannel-21"]
    assert posts["Chan/10"]["time"] > time.time() - 60
    assert posts["Chan/12"]["time"] < time.time() - 86400


def make_sc(sent, **over):
    sc = SimpleNamespace(
        DRY_RUN=False, LAST_SENT={"message_id": 7},
        _norm_chan=scanner._norm_chan, bump=scanner.bump, fit_title=scanner.fit_title,
        headline=scanner.headline, _money=scanner._money, disclosure_text=scanner.disclosure_text,
        affiliate_on=scanner.affiliate_on, product_link=scanner.product_link,
        repost_blocked=scanner.repost_blocked, channel_recent_asins=lambda *a, **k: {},
        make_card=lambda *a, **k: b"card", download_image=lambda url: None, save_seen=lambda seen: None,
        DOMAIN="https://www.amazon.eg", page_pace=lambda *a, **k: None,
        fetch_page=lambda url, retries=1: "", page_image=lambda html: "",
        send_deal=lambda caption, image, card, link, handle, buttons=None:
            (sent.append({"caption": caption, "image": image, "card": card, "link": link}) or "card"),
    )
    for k, v in over.items():
        setattr(sc, k, v)
    return sc


SETTINGS = {"affiliate_tag": "mytag-21", "growth_mode": False, "quiet_hours": None,
            "max_alerts_per_day": 400, "telegram_per_run": 10, "repost_after_days": 1,
            "repost_hard_days": 2, "repost_min_drop": 0.10, "suspicious_discount": 70, "delay_between_posts": [0, 0],
            "lead_channels": ["Chan"], "channel_footer": "FOOT", "direct_max_age_minutes": 90}


def ctx():
    return {"tz": scanner.weekly.tz_of("Africa/Cairo"), "base_tg": 0, "tg_added": 0,
            "tg_published": [], "posted_new": {"telegram": {}, "facebook": {}}}


def test_run_posts_one_product_with_our_tag_and_never_opens_amazon():
    sent, seen, c = [], {"asins": {}, "fps": {}}, ctx()
    sc = make_sc(sent)

    def forbid(url):
        raise AssertionError("an Amazon page was requested")
    n = direct.run(sc, SETTINGS, seen, c, fetch=lambda ch: direct.parse_posts(page()),
                   resolver=lambda u: (direct.leads.asin_from(u), None), sleep=lambda x: None)
    assert n == 1                                    # 11 has two products, 12 is too old
    post = sent[0]
    assert post["link"] == "https://www.amazon.eg/dp/B012345678?tag=mytag-21"
    assert "otherchannel" not in post["caption"] + post["link"]
    assert "1,250" in post["caption"] and "2,000" in post["caption"] and "38%" in post["caption"]
    assert "البائع" not in post["caption"] and "الشحن" not in post["caption"]   # nothing claimed unchecked
    assert post["image"] is None and post["card"] == b"card"
    assert seen["asins"]["B012345678"]["price"] == 1250.0
    assert c["tg_added"] == 1 and c["stats"]["skip_multi"] == 1 and c["stats"]["direct_skip_old"] == 1
    # the same page read again posts nothing: every post id is remembered
    n2 = direct.run(sc, SETTINGS, seen, c, fetch=lambda ch: direct.parse_posts(page()),
                    resolver=lambda u: (direct.leads.asin_from(u), None), sleep=lambda x: None)
    assert n2 == 0 and len(sent) == 1


def test_same_product_inside_window_is_not_posted_again():
    sent, c = [], ctx()
    seen = {"asins": {"B012345678": {"price": 1250.0, "t": time.time() - 3600}}, "fps": {}}
    n = direct.run(make_sc(sent), SETTINGS, seen, c, fetch=lambda ch: direct.parse_posts(page()),
                   resolver=lambda u: (direct.leads.asin_from(u), None), sleep=lambda x: None)
    assert n == 0 and c["stats"]["skip_on_channel"] == 1


def test_failed_send_is_retried_next_run_and_not_remembered():
    sent, c = [], ctx()
    seen = {"asins": {}, "fps": {}}
    sc = make_sc(sent, send_deal=lambda *a, **k: "failed")
    n = direct.run(sc, SETTINGS, seen, c, fetch=lambda ch: direct.parse_posts(page()),
                   resolver=lambda u: (direct.leads.asin_from(u), None), sleep=lambda x: None)
    assert n == 0 and "B012345678" not in seen["asins"]
    assert "Chan/10" not in seen["leads"]["posts"]


def test_quiet_hours_post_nothing_and_keep_posts_unread():
    sent, c = [], ctx()
    seen = {"asins": {}, "fps": {}}
    s = {**SETTINGS, "quiet_hours": {"start": "00:00", "end": "23:59"}}
    n = direct.run(make_sc(sent), s, seen, c, fetch=lambda ch: direct.parse_posts(page()),
                   resolver=lambda u: (direct.leads.asin_from(u), None), sleep=lambda x: None)
    assert n == 0 and not sent and "Chan/10" not in seen["leads"]["posts"]


def test_text_only_channel_posts_without_any_picture():
    sent, c, seen = [], ctx(), {"asins": {}, "fps": {}}
    sc = make_sc(sent)
    st = dict(SETTINGS, direct_text_only_channels=["chan"])
    n = direct.run(sc, st, seen, c, fetch=lambda ch: direct.parse_posts(page()),
                   resolver=lambda u: (direct.leads.asin_from(u), None), sleep=lambda x: None)
    assert n == 1 and sent[0]["card"] is None and sent[0]["image"] is None
    assert "mytag-21" in sent[0]["link"]


def _img(size=600, color="red"):
    from PIL import Image
    return Image.new("RGB", (size, size), color)


def test_free_image_url_is_used_and_the_product_page_is_never_read():
    direct.PAGE_IMAGE_CACHE.clear()
    reads = []
    sc = make_sc([], download_image=lambda url: _img(),
                 fetch_page=lambda url, retries=1: reads.append(url) or "")
    img = direct.amazon_image(sc, "B012345678", SETTINGS, ctx())
    assert img is not None and img.size == (600, 600)
    assert reads == []                                   # no page request at all


def test_placeholder_from_the_free_urls_reads_the_page_once_and_uses_og_image():
    direct.PAGE_IMAGE_CACHE.clear()
    reads = []
    seen_urls = []

    def download(url):
        seen_urls.append(url)
        if "/images/P/" in url:
            return _img(1)                               # 1x1 placeholder
        return _img(800, "blue")                         # the og:image itself

    sc = make_sc([], download_image=download,
                 fetch_page=lambda url, retries=1: reads.append(url) or "<html></html>",
                 page_image=lambda html: "https://m.media-amazon.com/images/I/x.jpg")
    img = direct.amazon_image(sc, "B012345678", SETTINGS, ctx())
    assert img is not None and img.size == (800, 800)
    assert reads == ["https://www.amazon.eg/dp/B012345678"]
    # the same ASIN is never read twice: the answer is cached for the run
    direct.amazon_image(sc, "B012345678", SETTINGS, ctx())
    assert len(reads) == 1        # one page read for the ASIN, never a second


def test_blocked_product_page_falls_back_to_the_logo_without_stopping_the_post():
    direct.PAGE_IMAGE_CACHE.clear()
    sent, c, seen = [], ctx(), {"asins": {}, "fps": {}}
    cards = []

    def blocked(url, retries=1):
        raise scanner.PageBlocked("CAPTCHA (blocked)")

    sc = make_sc(sent, download_image=lambda url: _img(1), fetch_page=blocked,
                 make_card=lambda img, *a, **k: (cards.append(img), b"card")[1])
    n = direct.run(sc, SETTINGS, seen, c, fetch=lambda ch: direct.parse_posts(page()),
                   resolver=lambda u: (direct.leads.asin_from(u), None), sleep=lambda x: None)
    assert n == 1 and cards == [None] and sent[0]["card"] == b"card"


def test_free_url_picture_means_no_page_read_during_a_run():
    direct.PAGE_IMAGE_CACHE.clear()
    sent, c, seen = [], ctx(), {"asins": {}, "fps": {}}
    reads = []
    sc = make_sc(sent, download_image=lambda url: _img(500),
                 fetch_page=lambda url, retries=1: reads.append(url) or "")
    n = direct.run(sc, SETTINGS, seen, c, fetch=lambda ch: direct.parse_posts(page()),
                   resolver=lambda u: (direct.leads.asin_from(u), None), sleep=lambda x: None)
    assert n == 1 and reads == [] and sent[0]["card"] == b"card"
