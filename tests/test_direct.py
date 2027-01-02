import time
from datetime import datetime, timezone
from types import SimpleNamespace

from PIL import Image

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
 <div class="tgme_widget_message_text">سماعة بلوتوث لاسلكية بعزل ضوضاء<br>السعر: 500 جنيه<br>
   <a href="https://www.amazon.eg/dp/B0AAAAAAAA">اول</a><br>كيبورد ميكانيكي مضيء للالعاب<br>السعر: 700 جنيه<br>
   <a href="https://www.amazon.eg/dp/B0BBBBBBBB">تاني</a></div>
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


def test_source_picture_goes_into_our_own_card():
    from PIL import Image
    sent, c, seen = [], ctx(), {"asins": {}, "fps": {}}
    urls, cards = [], []
    sc = make_sc(sent,
                 download_image=lambda url: (urls.append(url), Image.new("RGB", (600, 600), "red"))[1],
                 make_card=lambda img, *a, **k: (cards.append(img), b"card")[1])
    n = direct.run(sc, SETTINGS, seen, c, fetch=lambda ch: direct.parse_posts(page()),
                   resolver=lambda u: (direct.leads.asin_from(u), None), sleep=lambda x: None)
    assert n == 3                                    # post 11 splits into two single posts
    # the post's own picture feeds our card; its URL is never sent to Telegram as-is
    assert urls[0] == "https://cdn.example/p10.jpg"
    assert all("amazon-adsystem" in u for u in urls[1:])  # split: own picture each
    assert cards[0] is not None and cards[0].size == (600, 600)   # full picture, no crop (Dec 22)
    assert sent[0]["card"] == b"card"
    assert sent[0]["image"] is None


def test_no_product_picture_means_held_not_a_logo_card():
    from PIL import Image
    sent, c, seen = [], ctx(), {"asins": {}, "fps": {}}
    cards = []
    sc = make_sc(sent, download_image=lambda url: Image.new("RGB", (1, 1)),     # placeholder
                 make_card=lambda img, *a, **k: (cards.append(img), b"card")[1])
    n = direct.run(sc, SETTINGS, seen, c, fetch=lambda ch: direct.parse_posts(page()),
                   resolver=lambda u: (direct.leads.asin_from(u), None), sleep=lambda x: None)
    # owner, Jan 2 2027: no product picture -> held for retry, no logo card
    assert n == 0 and cards == [] and not sent
    assert c["stats"]["direct_hold_no_image"] == 3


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
        make_card=lambda *a, **k: b"card",
        # a real product picture by default: since Jan 2 2027 a post with
        # no product image is held instead of going out with the logo card
        download_image=lambda url: Image.new("RGB", (600, 600), "red"),
        save_seen=lambda seen: None,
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
    assert n == 3                                    # 10 single, 11 splits in two, 12 is too old
    post = sent[0]
    assert post["link"] == "https://www.amazon.eg/dp/B012345678?tag=mytag-21"
    assert "otherchannel" not in post["caption"] + post["link"]
    assert "1,250" in post["caption"] and "2,000" in post["caption"] and "37%" in post["caption"]  # 37.5 floored, never rounded up
    assert "البائع" not in post["caption"] and "الشحن" not in post["caption"]   # nothing claimed unchecked
    assert post["image"] is None and post["card"] == b"card"
    assert seen["asins"]["B012345678"]["price"] == 1250.0
    assert c["tg_added"] == 3 and c["stats"]["direct_single"] == 3 and c["stats"]["direct_split"] == 2
    assert c["stats"]["direct_skip_old"] == 1
    # owner, Dec 21 2026: several product links split, each with its own link
    assert sent[1]["link"] == "https://www.amazon.eg/dp/B0AAAAAAAA?tag=mytag-21"
    assert sent[2]["link"] == "https://www.amazon.eg/dp/B0BBBBBBBB?tag=mytag-21"
    assert all("تشكيلة عروض مجمعة" not in x["caption"] for x in sent[1:])
    # the same page read again posts nothing: every post id is remembered
    n2 = direct.run(sc, SETTINGS, seen, c, fetch=lambda ch: direct.parse_posts(page()),
                    resolver=lambda u: (direct.leads.asin_from(u), None), sleep=lambda x: None)
    assert n2 == 0 and len(sent) == 3


def test_same_product_inside_window_is_not_posted_again():
    sent, c = [], ctx()
    seen = {"asins": {"B012345678": {"price": 1250.0, "t": time.time() - 3600}}, "fps": {}}
    n = direct.run(make_sc(sent), SETTINGS, seen, c, fetch=lambda ch: direct.parse_posts(page()),
                   resolver=lambda u: (direct.leads.asin_from(u), None), sleep=lambda x: None)
    assert n == 2 and c["stats"]["skip_on_channel"] == 1   # the split products still go out


def test_failed_send_is_retried_next_run_and_not_remembered():
    sent, c = [], ctx()
    seen = {"asins": {}, "fps": {}}
    sc = make_sc(sent, send_deal=lambda *a, **k: "failed")
    n = direct.run(sc, SETTINGS, seen, c, fetch=lambda ch: direct.parse_posts(page()),
                   resolver=lambda u: (direct.leads.asin_from(u), None), sleep=lambda x: None)
    assert n == 0 and "B012345678" not in seen["asins"]
    assert "Chan/10" not in seen["leads"]["posts"]


def _run_at(hour, minute, seen=None, sent=None):
    from zoneinfo import ZoneInfo
    tz = ZoneInfo("Africa/Cairo")
    moment = datetime(2026, 12, 23, hour, minute, tzinfo=tz)
    epoch = moment.timestamp()
    sent = [] if sent is None else sent
    seen = {"asins": {}, "fps": {}} if seen is None else seen
    c = ctx()
    s = {**SETTINGS, "quiet_hours": {"start": "02:00", "end": "07:00"}}
    def fetch(ch):
        posts = direct.parse_posts(page())
        for p in posts:
            if p["pid"] != "Chan/12":
                p["time"] = epoch - 60
        return posts
    n = direct.run(make_sc(sent), s, seen, c, fetch=fetch,
                   resolver=lambda u: (direct.leads.asin_from(u), None),
                   sleep=lambda x: None, now=epoch)
    return n, sent, seen, c


def test_quiet_hours_discard_deals_permanently_no_morning_burst():
    # Owner, Dec 22 2026: quiet 02:00-07:00 Cairo, nothing posts then and
    # quiet-hour deals are discarded — not queued for the morning.
    for hour, minute in ((2, 0), (4, 30), (6, 59)):
        n, sent, seen, c = _run_at(hour, minute)
        assert n == 0 and sent == []
        assert "Chan/10" in seen["leads"]["posts"]      # marked read = discarded
        # 07:00 same morning: the discarded deals do not come back
        n2, sent2, _, _ = _run_at(7, 0, seen=seen, sent=sent)
        assert n2 == 0 and sent2 == []


def test_quiet_hours_boundaries_publish_outside():
    for hour, minute in ((1, 59), (7, 0), (23, 30)):
        n, sent, seen, c = _run_at(hour, minute)
        assert n == 3 and len(sent) == 3


def test_legacy_quiet_held_post_is_discarded_not_burst():
    seen = {"asins": {}, "fps": {},
            "leads": {"posts": {}, "quiet_seen": {"Chan/10": time.time()}}}
    n, sent, seen, c = _run_at(8, 0, seen=seen)
    assert all("B012345678" not in x["link"] for x in sent)
    assert "Chan/10" in seen["leads"]["posts"]


def test_text_only_channel_posts_without_any_picture():
    sent, c, seen = [], ctx(), {"asins": {}, "fps": {}}
    sc = make_sc(sent)
    st = dict(SETTINGS, direct_text_only_channels=["chan"])
    n = direct.run(sc, st, seen, c, fetch=lambda ch: direct.parse_posts(page()),
                   resolver=lambda u: (direct.leads.asin_from(u), None), sleep=lambda x: None)
    assert n == 3 and sent[0]["card"] is None and sent[0]["image"] is None
    assert "mytag-21" in sent[0]["link"]


def test_source_post_picture_is_the_first_choice_and_amazon_is_not_asked():
    from PIL import Image
    sent, c, seen = [], ctx(), {"asins": {}, "fps": {}}
    urls, cards = [], []
    sc = make_sc(sent,
                 download_image=lambda url: (urls.append(url),
                                             Image.new("RGB", (800, 452), "green"))[1],
                 make_card=lambda img, *a, **k: (cards.append(img), b"card")[1])
    n = direct.run(sc, SETTINGS, seen, c, fetch=lambda ch: direct.parse_posts(page()),
                   resolver=lambda u: (direct.leads.asin_from(u), None), sleep=lambda x: None)
    assert n == 3
    assert urls[0] == "https://cdn.example/p10.jpg"     # single post: its own picture first
    assert all("amazon-adsystem" in u for u in urls[1:])  # split products: their own picture
    assert cards[0] is not None and cards[0].size == (800, 452)   # full picture, no crop (Dec 22)
    assert c["stats"]["direct_image_source"] == 1


def test_a_post_without_a_picture_falls_back_to_amazon_then_the_logo():
    from PIL import Image
    sent, c, seen = [], ctx(), {"asins": {}, "fps": {}}
    cards = []
    sc = make_sc(sent,
                 download_image=lambda url: (None if "cdn.example" in url
                                             else Image.new("RGB", (600, 600), "red")),
                 make_card=lambda img, *a, **k: (cards.append(img), b"card")[1])
    n = direct.run(sc, SETTINGS, seen, c, fetch=lambda ch: direct.parse_posts(page()),
                   resolver=lambda u: (direct.leads.asin_from(u), None), sleep=lambda x: None)
    assert n == 3 and cards[0] is not None and cards[0].size == (600, 600)
    assert c["stats"]["direct_image_ok"] == 3


def test_source_picture_too_small_counts_as_no_picture():
    from PIL import Image
    sent, c, seen = [], ctx(), {"asins": {}, "fps": {}}
    cards = []
    sc = make_sc(sent,
                 download_image=lambda url: (Image.new("RGB", (120, 120))
                                             if "cdn.example" in url else None),
                 make_card=lambda img, *a, **k: (cards.append(img), b"card")[1])
    n = direct.run(sc, SETTINGS, seen, c, fetch=lambda ch: direct.parse_posts(page()),
                   resolver=lambda u: (direct.leads.asin_from(u), None), sleep=lambda x: None)
    assert n == 0 and cards == [] and not sent
    assert c["stats"]["direct_image_none"] == 3
    assert c["stats"]["direct_hold_no_image"] == 3


def test_screenshot_sources_are_trimmed_and_collage_sources_get_the_edge_zoom():
    from PIL import Image
    direct_crop = {"direct_crop_channels": ["Deals3alMashy", "Mego_Reviews", "AmazonEgyptOffers"],
                   "direct_crop_left": 0.25, "direct_crop_bottom": 0.12, "direct_crop_top": 0.04}
    img = Image.new("RGB", (800, 400), "white")
    out = direct.crop_for_channel(None, img, "Deals3alMashy", direct_crop)
    assert out.size == (600, 336)                     # 25% left, 4% top, 12% bottom
    assert direct.crop_for_channel(None, img, "EgyDiscounts", direct_crop).size == (688, 344)
    assert direct.crop_for_channel(None, img, "deals3almashy", direct_crop).size == (600, 336)


def test_crop_defaults_apply_when_the_config_does_not_name_them():
    from PIL import Image
    img = Image.new("RGB", (800, 400), "white")
    assert direct.crop_for_channel(None, img, "Mego_Reviews", {}).size == (600, 336)
    assert direct.crop_for_channel(None, img, "EgyDiscounts", {}).size == (688, 344)


def test_a_tiny_picture_is_not_cropped():
    from PIL import Image
    img = Image.new("RGB", (200, 120), "white")
    assert direct.crop_for_channel(None, img, "Mego_Reviews", {}) is img


def test_run_keeps_full_source_picture_no_crop():
    from PIL import Image
    sent, c, seen = [], ctx(), {"asins": {}, "fps": {}}
    cards = []
    sc = make_sc(sent, download_image=lambda url: Image.new("RGB", (800, 400), "white"),
                 make_card=lambda img, *a, **k: (cards.append(img), b"card")[1])
    n = direct.run(sc, {**SETTINGS, "direct_crop_channels": ["Chan"]}, seen, c,
                   fetch=lambda ch: direct.parse_posts(page()),
                   resolver=lambda u: (direct.leads.asin_from(u), None), sleep=lambda x: None)
    assert n == 3 and cards[0].size == (800, 400)  # full picture reaches card

def _screenshot(w=800, h=533):
    """A stand-in for an Amazon page screenshot: white page, left text column, product."""
    from PIL import Image, ImageDraw
    im = Image.new("RGB", (w, h), "white")
    d = ImageDraw.Draw(im)
    for y in range(16, h - 16, 11):
        d.line((8, y, int(w * 0.20), y), fill=(70, 70, 70))
    d.rectangle((int(w * 0.32), 40, int(w * 0.82), h - 60), fill=(40, 60, 120))
    return im


def test_a_page_screenshot_is_still_trimmed():
    out = direct.crop_for_channel(None, _screenshot(), "Mego_Reviews", {})
    assert out.size == (600, 448)                     # 800x533 minus 25% left, 4% top, 12% bottom


def test_a_real_photo_gets_only_the_edge_zoom_not_the_screenshot_trim():
    from PIL import Image
    portrait = Image.new("RGB", (600, 800), (40, 40, 40))      # card 2750, Camellion pack
    assert direct.crop_for_channel(None, portrait, "Mego_Reviews", {}).size == (516, 688)
    wide = Image.new("RGB", (800, 533), (35, 45, 35))           # wide but still a photo
    assert direct.crop_for_channel(None, wide, "Mego_Reviews", {}).size == (688, 459)


def test_a_photo_on_a_light_background_gets_only_the_edge_zoom():
    from PIL import Image
    img = Image.new("RGB", (800, 533), (246, 246, 246))         # light, but no flat white
    assert direct.crop_for_channel(None, img, "Mego_Reviews", {}).size == (688, 459)


def test_clean_title_drops_channel_branding_but_keeps_the_product():
    assert direct.clean_title("شاشة سامسونج 55 بوصة @SomeChannel اشترك في القناة") == "شاشة سامسونج 55 بوصة"
    assert direct.clean_title("عرض النهاردة ماكينة قهوة 15 بار الحق") == "ماكينة قهوة 15 بار"
    assert direct.clean_title("سماعة JBL") == "سماعة JBL"          # nothing to drop
    assert direct.clean_title("@x") == "@x"                          # nothing left: keep the original


def test_caption_wording_is_stable_per_product_and_claims_nothing_unchecked():
    sc = make_sc([])
    a = direct.caption_for(sc, SETTINGS, "غسالة فريش 7 كيلو", 5000.0, 6000.0)
    assert a == direct.caption_for(sc, SETTINGS, "غسالة فريش 7 كيلو", 5000.0, 6000.0)
    for ttl in ("a" * 6, "b" * 7, "c" * 8):
        c = direct.caption_for(sc, SETTINGS, ttl, 100.0, None)
        assert "البائع" not in c and "الشحن" not in c and "يتغير" in c


def test_facebook_mirror_hands_the_telegram_post_to_the_page_rules():
    sent, seen, c = [], {"asins": {}, "fps": {}}, ctx()
    c["fb_creds"] = {}
    got = []
    sc = make_sc(sent, publish_facebook=lambda deals, cx: got.extend(deals),
                 fbf=scanner.fbf, affiliate_on=lambda s: True, disclosure_text=lambda s: "")
    st = dict(SETTINGS, direct_facebook=True)
    direct.run(sc, st, seen, c, fetch=lambda ch: direct.parse_posts(page()),
               resolver=lambda u: (direct.leads.asin_from(u), None), sleep=lambda x: None)
    assert len(got) == 3 and got[0]["fb_text"] and "mytag-21" in got[0]["fb_text"]
    assert "B012345678" in got[0]["asin"]
    # off by default: nothing reaches the page
    got.clear(); c2 = ctx(); c2["fb_creds"] = {}
    direct.run(sc, SETTINGS, {"asins": {}, "fps": {}}, c2, fetch=lambda ch: direct.parse_posts(page()),
               resolver=lambda u: (direct.leads.asin_from(u), None), sleep=lambda x: None)
    assert got == []


def test_facebook_mirror_ignores_the_old_amazon_block_list():
    c = ctx(); c.update({"blocked_products": {"B012345678": {"at": "x", "reason": "robot"}}})
    s = dict(SETTINGS, fb_max_per_day=20, fb_delay_between_posts=[0, 0], quiet_hours=None)
    c.update({"s": s, "fb_creds": {}, "fb_dry": True, "today": "2026-12-17", "st0": {"posted": {}},
              "fb_meta": {}, "base_fb": 0, "fb_added": 0, "record_sim": True, "seen": {"asins": {}}})
    deal = {"asin": "B012345678", "title": "t", "price": 10.0, "list_price": None, "link": "l",
            "image": None, "fb_text": "hello", "fb_card": None, "cand": {}}
    import unittest.mock as m
    with m.patch.object(scanner, "fb_page_slot_open", return_value=True), \
            m.patch.object(scanner.weekly, "in_quiet_hours", return_value=False):
        scanner.publish_facebook([deal], c)
    assert "B012345678" in c["posted_new"]["facebook"]


def test_facebook_gap_is_random_but_the_same_for_every_run():
    from datetime import datetime, timedelta, timezone
    tz = scanner.weekly.tz_of("Africa/Cairo")
    gaps = set()
    for i in range(30):
        last = datetime(2026, 12, 17, 9, 0, tzinfo=timezone.utc) + timedelta(minutes=7 * i)
        g = scanner.fb_gap_minutes(last, [70, 160])
        assert 70 <= g <= 160 and g == scanner.fb_gap_minutes(last, [70, 160])
        gaps.add(round(g))
    assert len(gaps) > 15                               # not a fixed rhythm
    now = datetime(2026, 12, 17, 12, 0, tzinfo=tz)
    last = now - timedelta(minutes=60)
    assert scanner.fb_page_slot_open({"a": last.isoformat()}, now, [70, 160]) is False
    assert scanner.fb_page_slot_open({"a": (now - timedelta(minutes=161)).isoformat()}, now, [70, 160]) is True
    # without a range the old fixed 110 minutes still applies
    assert scanner.fb_page_slot_open({"a": (now - timedelta(minutes=109)).isoformat()}, now) is False
    assert scanner.fb_page_slot_open({"a": (now - timedelta(minutes=111)).isoformat()}, now) is True


def test_description_is_the_source_text_minus_links_branding_and_repeated_prices():
    title = "عطور ارماف كلوب دي نوي 10 عطور 5 مل"
    lines = ["💎 " + title, "السعر الرسمي 75 دولار على موقع الماركة",
             "🔹 Club De Nuit Intense Man: عطر شرقي خشبي حار", "🔹 Club De Nuit Woman: ازهار وفاكهة",
             "بسعر 2,494 جنيه بدلا من 3,100 جنيه", "رابط العرض Amazon offer link",
             "https://amzn.to/x", "اشترك في @EgyDiscounts", "شحن مجاني من البائع"]
    got = direct.read_specs(lines, title, 2494.0, 3100.0)
    assert got == ["السعر الرسمي 75 دولار على موقع الماركة",
                   "🔹 Club De Nuit Intense Man: عطر شرقي خشبي حار", "🔹 Club De Nuit Woman: ازهار وفاكهة"]
    sc = make_sc([])
    cap = direct.caption_for(sc, SETTINGS, title, 2494.0, 3100.0, got)
    assert "الوصف" not in cap and "Club De Nuit Woman" in cap and len(cap) < 1000
    assert "Club De Nuit Woman" not in direct.caption_for(sc, SETTINGS, title, 2494.0, 3100.0)
    long = direct.read_specs(["وصف طويل رقم %d للمنتج هنا" % i for i in range(60)], "x")
    assert 0 < len(long) < 60 and sum(len(x) for x in long) <= direct.SPEC_MAX_CHARS


def test_english_link_labels_never_reach_the_post():
    assert direct.read_specs(["Offer link", "🔗 Offer Link 👇", "Buy now", "قدرة 1450 وات"], "x") == ["قدرة 1450 وات"]
    assert "offer" not in direct.clean_title("شاشة سامسونج 55 بوصة offer link").lower()


def test_headline_is_not_taken_as_the_product_name():
    lines = ["بــســعــر مــمــتــاز بـ نـصـف الـسـعـر", "🎧 سماعة بلوتوث سوني WH-CH520", "السعة 50 ساعة تشغيل",
             "السعر 1,299 جنيه بدلا من 2,598 جنيه"]
    title = direct.read_title(lines)
    assert title == "سماعة بلوتوث سوني WH-CH520"
    specs = direct.read_specs(lines, title, 1299.0, 2598.0)
    assert specs == ["بسعر ممتاز ب نصف السعر", "السعة 50 ساعة تشغيل"]   # the headline stays in the description
    assert direct.read_title(["عرض اليوم"]) == ""                           # only a headline: no product, no post


def test_button_labels_and_slogans_are_not_product_names():
    assert direct.read_title(["اطلب من هنا", "🧴 جل استحمام ديفا سعة 4 لتر", "بسعر 200 جنيه"]) == "جل استحمام ديفا سعة 4 لتر"
    assert direct.read_title(["وللرجاله علشان متزعلش", "ساعة كاسيو MTP-1374 للرجال", "250 جنيه"]) == "ساعة كاسيو MTP-1374 للرجال"
    assert direct.read_title(["عرض على مكواة بخار من بلاك اند ديكر"]) == "مكواة بخار من بلاك اند ديكر"
    assert direct.read_title(["مناديل مبللة منعشة 7 علب"]) == "مناديل مبللة منعشة 7 علب"


def test_conditional_price_is_read_with_its_condition():
    assert direct.read_price("ساعة كاسيو\nبسعر 250 جنيه بدلا من 400 جنيه") == (250.0, 400.0, None)
    price, _, cond = direct.read_price("شاحن انكر\nالسعر 120 جنيه بعد خصم الكوبون")
    assert price == 120.0 and cond
    assert direct.read_price("وفر 100 جنيه عند الشراء ب 500 جنيه")[0] != 100.0
    assert direct.read_reference("سعرها الرسمي 75 دولار على الموقع") == "75 دولار"


def test_a_price_phrase_alone_is_not_a_product_name():
    assert direct.read_title(["ب 1554.44 جنيه فقط", "🍳 طقم أواني نيوفلام 11 قطعة"]) == "طقم أواني نيوفلام 11 قطعة"
    assert direct.read_title(["ب 1554.44 جنيه فقط"]) == ""


def test_grouped_collection_link_keeps_destination_and_swaps_the_tag():
    src = ("https://www.amazon.eg/s?k=Mego_Reviews&rh=p_6%3AA1ZVRGNO5AYLOV&s=price-asc-rank"
           "&hidden-keywords=Mego_offers_on_telegram%7C%D8%B3%D9%83%D9%85%D9%8A"
           "&linkCode=sl2&tag=hot_offer-21&linkId=abc&ref_=as_li_ss_tl&ascsubtag=srctok-1")
    deal, _ = direct.classify_post([src], SETTINGS)
    assert deal["kind"] == "grouped"
    assert "tag=mytag-21" in deal["link"] and "hot_offer" not in deal["link"]
    assert "Mego" not in deal["link"] and "linkCode" not in deal["link"]
    assert "rh=p_6%3AA1ZVRGNO5AYLOV" in deal["link"]          # destination preserved
    assert "%D8%B3%D9%83%D9%85%D9%8A" in deal["link"]          # the search word survives


def test_grouped_link_with_asin_list_in_hidden_keywords():
    src = ("https://www.amazon.eg/s?k=Mego_offers_on_telegram"
           "&hidden-keywords=Mego_offers_on_telegram%7CB0GX74746N%7CB0HQ1MSXJ5&tag=hot_offer-21")
    deal, _ = direct.classify_post([src], SETTINGS)
    assert deal["kind"] == "grouped" and "k=B0GX74746N%7CB0HQ1MSXJ5" in deal["link"]
    assert "Mego" not in deal["link"]


def test_coupon_and_condition_reach_the_caption_and_title_is_not_repeated():
    title = "شاحن انكر سريع 20 وات"
    lines = ["عرض على " + title, "منفذ USB-C وشحن سريع", "السعر 120 جنيه بعد خصم الكوبون",
             "استخدم كود خصم SAVE10 عند الشراء"]
    specs = direct.read_specs(lines, title, 120.0, None)
    assert not any(title in x for x in specs)
    assert any("SAVE10" in x for x in specs)
    price, _, cond = direct.read_price("\n".join(lines))
    cap = direct.caption_for(make_sc([]), SETTINGS, title, price, None, specs, None, cond)
    assert "120" in cap and "الكوبون" in cap and "تسويق بالعمولة" not in cap


def test_grouped_caption_and_card_have_no_invented_price():
    cap = direct.caption_for(make_sc([]), SETTINGS, "خصومات على ساعات سكمي", None, None,
                             ["موديلات رياضية ورقمية"], grouped=True)
    assert "تشكيلة عروض مجمعة" in cap and "جنيه" not in cap
    card = scanner.make_card(None, 0, None, None, "@Offerhunter2026", SETTINGS)
    assert card[:2] == b"\xff\xd8"                            # a real JPEG, no crash on None


def test_title_cut_does_not_match_inside_a_word():
    assert direct.read_title(["شاشة شارب 65 بوصة سمارت 4K بدون فريم موديل"]) == \
        "شاشة شارب 65 بوصة سمارت 4K بدون فريم موديل"


def test_price_line_is_not_paired_with_the_next_product():
    lines = ["مزيل عرق دراكون 50 مل", "السعر 199ج بدلا من 340ج",
             "ديرماكتف أكتي وايت رول أون مضاد للتعرق 60 مل", "السعر 119ج بدلا من 179ج"]
    specs = direct.read_specs(lines, "مزيل عرق دراكون 50 مل", None, None)
    assert specs == ["السعر 199ج بدلا من 340ج",
                     "ديرماكتف أكتي وايت رول أون مضاد للتعرق 60 مل",
                     "السعر 119ج بدلا من 179ج"]


def test_no_affiliate_disclosure_anywhere():
    import json as _json
    cfg = _json.load(open("scanner_config.json", encoding="utf-8"))
    assert cfg["settings"].get("affiliate_disclosure") == ""
    assert cfg["settings"]["channel_handle"] == "@Offerhunter2026"  # no extra s
    assert cfg["settings"]["channel_preview"] == "Offerhunter2026"
    assert scanner.DEFAULT_DISCLOSURE == ""
    assert scanner.disclosure_text({}) == ""
    assert not hasattr(direct, "DISCLOSURE_FALLBACK")
    cap = direct.caption_for(make_sc([]), SETTINGS, "منتج تجريبي للاختبار", 100.0, 200.0, [])
    assert "تسويق بالعمولة" not in cap


def test_card_v2_full_bleed_and_v1_still_available():
    from PIL import Image
    img = Image.new("RGB", (800, 600), (200, 30, 30))
    v2 = scanner.make_card(img, 20, 25999, 32349, "@Offerhunter2026",
                           {**SETTINGS, "card_style": "v2"})
    v1 = scanner.make_card(img, 20, 25999, 32349, "@Offerhunter2026",
                           {**SETTINGS, "card_style": "v1"})
    grouped = scanner.make_card(img, 0, None, None, "@Offerhunter2026",
                                {**SETTINGS, "card_style": "v2"})
    for card in (v1, v2, grouped):
        assert card[:2] == b"\xff\xd8"
    assert v1 != v2


def test_multi_product_post_splits_each_with_its_own_price_and_link():
    html = """<div class="tgme_widget_message" data-post="Chan/20">
     <div class="tgme_widget_message_text">مزيل عرق دراكون 50 مل<br>السعر 199ج بدلا من 340ج<br>
       <a href="https://www.amazon.eg/dp/B0AAAAAAAA">لينك</a><br>
       ديرماكتف أكتي وايت رول أون 60 مل<br>السعر 119ج بدلا من 179ج<br>
       <a href="https://www.amazon.eg/dp/B0BBBBBBBB">لينك</a><br>
       ستيك دوف للرجال 40 مل<br>السعر 270ج بدلا من 618ج<br>
       <a href="https://www.amazon.eg/dp/B0CCCCCCCC">لينك</a></div>
     <a class="tgme_widget_message_date"><time datetime="{now}"></time></a></div>"""
    html = html.format(now=datetime.now(timezone.utc).isoformat())
    sent, c, seen = [], ctx(), {"asins": {}, "fps": {}}
    n = direct.run(make_sc(sent), SETTINGS, seen, c,
                   fetch=lambda ch: direct.parse_posts(html),
                   resolver=lambda u: (direct.leads.asin_from(u), None), sleep=lambda x: None)
    assert n == 3
    assert [x["link"] for x in sent] == [
        f"https://www.amazon.eg/dp/{a}?tag=mytag-21"
        for a in ("B0AAAAAAAA", "B0BBBBBBBB", "B0CCCCCCCC")]
    assert "دراكون" in sent[0]["caption"] and "199" in sent[0]["caption"]
    assert "ديرماكتف" in sent[1]["caption"] and "119" in sent[1]["caption"]
    assert "دوف" in sent[2]["caption"] and "270" in sent[2]["caption"]
    assert all("تشكيلة عروض مجمعة" not in x["caption"] for x in sent)
    assert set(seen["asins"]) == {"B0AAAAAAAA", "B0BBBBBBBB", "B0CCCCCCCC"}


def test_card_text_is_arabic_and_shaped_for_any_runner():
    # bundled font ships with the repo; shaping needs no libraqm
    assert (scanner.BASE / "fonts" / "NotoSansArabic.ttf").exists()
    assert (scanner.BASE / "fonts" / "OFL.txt").exists()
    for logical in ("تشكيلة عروض", "لينك واحد.. عروض كتير", "دلوقتي", "عرض"):
        visual = scanner._ar_visual(logical)
        assert visual != logical                     # presentation forms, visual order
        assert not any("\u0600" <= ch <= "\u06FF" for ch in visual)
    assert scanner._ar_visual("25,999 جنيه").endswith("25,999")
    assert scanner._ar_visual("خصم 20%").startswith("20%")
    src = open("scanner.py", encoding="utf-8").read()
    for english in ('"NOW"', '"DEAL"', '"GROUPED OFFERS"', '"ONE LINK', 'EGP"', '"SAVE '):
        assert english not in src


def test_broken_posts_dec22_no_duplicate_discount_or_price_specs():
    lines = ["ولاعة قوس كهربائية قابلة للشحن", "كان 209 جنيه", "بقى 73 جنيه", "خصم 65%"]
    specs = direct.read_specs(lines, lines[0], 73.0, 209.0)
    assert not any("خصم" in x for x in specs), specs
    assert direct.read_specs(["بوله طعام بلاستيك 600 مل", "بسعر 9"], "بوله طعام بلاستيك 600 مل", 9.0) == []
    cond = "لما تشتري 3 باكيت بالخصم"
    specs = direct.read_specs(["مناديل زينا تريو", f"بسعر 141: {cond}"], "مناديل زينا تريو", 141.0, None, cond)
    assert specs == [], specs
    # other products' price lines must not leak into this product's specs
    lines = ["بسكويت سادة لوكس 12 قطعة", "قهوة نسكافيه ميكس 24 كيس ب119",
             "مكرونة بالبيستو 158 جرام ب 19"]
    assert direct.read_specs(lines, lines[0], 47.0) == []
    lines = ["جل أكسجين باور 3 لتر", "مسحوق غسيل 1.5 لتر ب 76 بدلا من 186.5 في كارفور"]
    assert direct.read_specs(lines, lines[0], 135.0, 186.5) == []


def test_grouped_caption_title_not_duplicated():
    import scanner as sc
    cap = direct.caption_for(sc, {}, "تشكيلة عروض مجمعة", None, None,
                             ["خصم 100ج لما تشتري ب 500ج"], grouped=True)
    assert cap.count("تشكيلة عروض مجمعة") == 1, cap


def test_split_segments_price_lines_without_currency():
    lines = ["بسكويت لوكس ب47", "قهوة نسكافيه ب119", "مكرونة الضحى ب19"]
    deals = [{"url": ""}, {"url": ""}, {"url": ""}]
    segs = direct.split_segments(lines, deals)
    assert segs == [[lines[0]], [lines[1]], [lines[2]]], segs


# ---- audit batches 1-2 (Dec 22 2026) ----

def _post_html(pid, body, photo=None, when=None):
    when = when or datetime.now(timezone.utc).isoformat()
    img = (f'<a class="tgme_widget_message_photo_wrap" '
           f'style="background-image:url(\'{photo}\')"></a>') if photo else ""
    return (f'<div class="tgme_widget_message" data-post="{pid}">{img}'
            f'<div class="tgme_widget_message_text">{body}</div>'
            f'<a class="tgme_widget_message_date"><time datetime="{when}"></time></a></div>')


def test_was_price_is_never_the_current_price():
    assert direct.read_price("كان بـ1000 وبقى بـ700") == (700.0, 1000.0, None)
    assert direct.read_price("كان 1000 جنيه، بقى 700 جنيه") == (700.0, 1000.0, None)
    assert direct.read_price("السعر قبل الخصم 1000 وبعد الخصم 700") == (700.0, 1000.0, None)
    assert direct.read_price("قبل الخصم: 1000 جنيه، دلوقتي 700 جنيه") == (700.0, 1000.0, None)
    assert direct.read_price("بدلاً من 2000 بسعر 1250") == (1250.0, 2000.0, None)
    assert direct.read_price("كان 209 جنيه") == (None, 209.0, None)   # was-only line
    assert direct.read_price("بقى 73 جنيه") == (73.0, None, None)


def test_installment_and_starting_from_are_conditions():
    price, _, cond = direct.read_price("منتج بـ500 جنيه شهرياً")
    assert price == 500.0 and cond and "شهري" in cond
    price, _, cond = direct.read_price("تقسيط بـ500 جنيه")
    assert price == 500.0 and cond and "تقسيط" in cond
    price, _, cond = direct.read_price("القسط الشهري 500 جنيه")
    assert price == 500.0 and cond and "شهري" in cond
    price, _, cond = direct.read_price("بـ500 على 12 شهر")
    assert price == 500.0 and cond and "12" in cond
    price, _, cond = direct.read_price("يبدأ من 500 جنيه")
    assert price == 500.0 and cond == "يبدأ من"
    price, _, cond = direct.read_price("السعر يبدأ من 500 جنيه")
    assert price == 500.0 and cond == "يبدأ من"
    cap = direct.caption_for(make_sc([]), SETTINGS, "منتج تجريبي للتقسيط", 500.0, None,
                             None, None, "تقسيط شهري")
    assert "تقسيط شهري" in cap


def test_decimal_comma_is_not_thousands():
    assert direct.read_prices("منتج 12,50 جنيه") == (12.5, None)
    assert direct.read_prices("بسعر 12,5 جنيه") == (12.5, None)
    assert direct.read_prices("جهاز 1,250ج") == (1250.0, None)
    assert direct.read_prices("بسعر 1,250,000 جنيه") == (1250000.0, None)
    assert direct._num("1,250.50") == 1250.5
    assert direct._num("1.250,50") == 1250.5


def test_specs_drop_discount_and_saving_lines_but_keep_coupon_codes():
    title = "ولاعة قوس كهربائية قابلة للشحن"
    lines = [title, "خصم 65% لفترة محدودة", "وفّرت 136 جنيه", "وفر 50 جنيه",
             "تخفيض 20% النهاردة", "استخدم كود خصم SAVE10 عند الشراء",
             "خصم إضافي 10% بكود SAVE10", "تعمل بمنفذ USB-C سريع"]
    specs = direct.read_specs(lines, title, 73.0, 209.0)
    assert not any("65%" in x or "136" in x or "وفر 50" in x or "تخفيض 20" in x
                   for x in specs), specs
    assert any("SAVE10" in x for x in specs), specs
    assert any("USB" in x for x in specs), specs
    # a spend-threshold promo on a grouped post (no single price) is information
    assert direct.read_specs(["خصم 100ج لما تشتري ب 500ج"], "تشكيلة", None) == \
        ["خصم 100ج لما تشتري ب 500ج"]


def test_caption_discount_is_floored_and_capped_at_99():
    sc = make_sc([])
    assert "خصم <b>66%</b>" in direct.caption_for(sc, SETTINGS, "منتج أ", 100.0, 300.0)
    assert "خصم <b>37%</b>" in direct.caption_for(sc, SETTINGS, "منتج ب", 1250.0, 2000.0)
    cap = direct.caption_for(sc, SETTINGS, "منتج ج", 1.0, 10000.0)
    assert "خصم <b>99%</b>" in cap and "100%" not in cap


def test_grouped_link_allowlist_and_generic_search_rejected():
    src = ("https://www.amazon.eg/s?k=سكمي&rh=p_6%3AA1ZVRGNO5AYLOV&i=electronics"
           "&s=price-asc-rank&unknown=tracking&pf_rd_r=abc&dib=xyz&th=1&psc=1"
           "&tag=hot_offer-21&ascsubtag=srctok&social_share=1&qid=123&crid=zz")
    deal, _ = direct.classify_post([src], SETTINGS)
    assert deal["kind"] == "grouped"
    for kept in ("k=", "rh=p_6", "i=electronics", "s=price-asc-rank", "tag=mytag-21"):
        assert kept in deal["link"], deal["link"]
    for dropped in ("unknown", "pf_rd_r", "dib", "th=", "psc=", "hot_offer",
                    "ascsubtag", "social_share", "qid", "crid"):
        assert dropped not in deal["link"], deal["link"]
    # a plain keyword search is not a collection
    for generic in ("https://www.amazon.eg/s?k=شاشة+سامسونج",
                    "https://www.amazon.eg/s?k=شاشة&s=price-asc-rank",
                    "https://www.amazon.eg/s?k=Mego_Reviews"):
        deals, reasons = direct.classify_posts([generic], SETTINGS)
        assert deals == [] and "generic_search" in reasons, generic
        assert not direct.is_grouped_url(generic)
    # filtered / ASIN-list searches are collections
    assert direct.is_grouped_url("https://www.amazon.eg/s?k=B0AAAAAAAA%7CB0BBBBBBBB")
    assert direct.is_grouped_url("https://www.amazon.eg/s?rh=p_89%3ABrand")
    assert direct.is_grouped_url("https://www.amazon.eg/stores/page/ABC")


def test_product_link_variant_params_pass_through_with_fallback():
    src = "https://www.amazon.eg/dp/B012345678?th=1&psc=1&tag=otherchannel-21"
    deal, _ = direct.classify_post([src], SETTINGS,
                                  resolver=lambda u: (direct.leads.asin_from(u), None))
    assert deal["url"] == src                       # final URL kept for th/psc
    seen_url = {}

    def new_link(asin, s, url=None):
        seen_url["url"] = url
        return f"https://www.amazon.eg/dp/{asin}?th=1&psc=1&tag=mytag-21"
    sc = SimpleNamespace(product_link=new_link)
    assert "th=1" in direct._product_link(sc, "B012345678", SETTINGS, deal["url"])
    assert seen_url["url"] == src
    old = SimpleNamespace(product_link=lambda asin, s: f"https://www.amazon.eg/dp/{asin}")
    assert direct._product_link(old, "B012345678", SETTINGS, src) == \
        "https://www.amazon.eg/dp/B012345678"       # TypeError fallback, no crash


def test_scheme_less_and_extra_amazon_short_hosts():
    leads = direct.leads
    assert leads.url_kind("www.amazon.eg/dp/B012345678") == "amazon"
    assert leads.url_kind("amzn.to/abc") == "short"
    assert leads.url_kind("www.amzn.to/abc") == "short"
    assert leads.url_kind("amzn.asia/abc") == "short"
    assert leads.url_kind("www.amzn.asia/abc") == "short"
    assert leads.url_kind("link.amazon/abc") == "short"
    assert leads.normalize_url("www.amazon.eg/dp/B012345678") == \
        "https://www.amazon.eg/dp/B012345678"
    assert leads.asin_from("www.amazon.eg/dp/B012345678?th=1") == "B012345678"
    html = _post_html("Chan/40", "شاشة سامسونج 55 بوصة بسعر 1250 جنيه "
                                 "www.amazon.eg/dp/B012345678 و amzn.asia/xyz")
    posts = direct.parse_posts(html)
    assert "https://www.amazon.eg/dp/B012345678" in posts[0]["urls"]
    assert "https://amzn.asia/xyz" in posts[0]["urls"]
    deal, _ = direct.classify_post(["www.amazon.eg/dp/B012345678?th=1"], SETTINGS,
                                   resolver=lambda u: (leads.asin_from(u), None))
    assert deal["kind"] == "single" and deal["url"].startswith("https://www.amazon.eg/")
    def redirect(url):
        return SimpleNamespace(status_code=302,
                               headers={"Location": "https://www.amazon.eg/dp/B012345678"})
    assert leads.resolve_product("www.amzn.to/abc", get=redirect) == ("B012345678", None)


def test_split_biscuit_post_exact_no_leak_no_repeat():
    lines = ["بسكويت سادة لوكس 12 قطعة ب47", "قهوة نسكافيه ميكس 24 كيس ب119",
             "مكرونة بصوص المشروم 158"]          # 158 is grams, not a price
    segs = direct.split_segments(lines + ["لينك", "لينك", "لينك"], [{}] * 3)
    assert segs == [[lines[0]], [lines[1]], [lines[2]]], segs
    body = ("<br>".join(lines) + "<br>"
            '<a href="https://www.amazon.eg/dp/B0AAAAAAAA">لينك</a><br>'
            '<a href="https://www.amazon.eg/dp/B0BBBBBBBB">لينك</a><br>'
            '<a href="https://www.amazon.eg/dp/B0CCCCCCCC">لينك</a><br>'
            '<a href="https://www.amazon.eg/s?k=B0AAAAAAAA%7CB0BBBBBBBB">تشكيلة عروض</a>')
    sent, c, seen = [], ctx(), {"asins": {}, "fps": {}}
    n = direct.run(make_sc(sent), SETTINGS, seen, c,
                   fetch=lambda ch: direct.parse_posts(_post_html("Chan/50", body)),
                   resolver=lambda u: (direct.leads.asin_from(u), None),
                   sleep=lambda x: None)
    # grouped link at the end is dropped; the pasta carries no price (158 is
    # grams), so the tightened review holds it (owner, Dec 23 2026)
    assert n == 2
    assert "بسكويت" in sent[0]["caption"] and "47" in sent[0]["caption"]
    assert "قهوة" not in sent[0]["caption"] and "مكرونة" not in sent[0]["caption"]
    assert "قهوة" in sent[1]["caption"] and "119" in sent[1]["caption"]
    assert "بسكويت" not in sent[1]["caption"] and "مكرونة" not in sent[1]["caption"]
    assert all("تشكيلة عروض مجمعة" not in x["caption"] for x in sent)


def test_split_was_lines_and_name_spec_price_blocks():
    lines = ["مزيل عرق دراكون 50 مل", "كان 340ج", "بقى 199ج",
             "ديرماكتف أكتي وايت 60 مل", "كان 179ج", "السعر 119ج",
             "ستيك دوف للرجال 40 مل", "السعر 270ج بدلا من 618ج"]
    segs = direct.split_segments(lines, [{}] * 3)
    assert segs == [lines[0:3], lines[3:6], lines[6:8]], segs
    assert [direct.read_price("\n".join(s))[:2] for s in segs] == \
        [(199.0, 340.0), (119.0, 179.0), (270.0, 618.0)]
    lines = ["بسكويت لوكس 12 قطعة", "طعم الشوكولاتة الغني", "ب47 جنيه",
             "مكرونة بصوص المشروم 158", "صوص كريمي جاهز للتقديم",
             "قهوة نسكافيه ميكس", "ب119 جنيه"]
    segs = direct.split_segments(lines, [{}] * 3)
    assert segs == [lines[0:3], lines[3:5], lines[5:7]], segs


def test_fetch_paginates_until_age_limit_and_is_bounded():
    now = time.time()
    def page_html(*specs):
        return "".join(_post_html(
            f"Chan/{pid}", f'منتج رقم {pid} بسعر 100 جنيه '
                           f'<a href="https://www.amazon.eg/dp/B0{pid:08d}">لينك</a>',
            when=datetime.fromtimestamp(now - age * 60, timezone.utc).isoformat())
            for pid, age in specs)
    pages = {"https://t.me/s/Chan": page_html((30, 5), (29, 20)),
             "https://t.me/s/Chan?before=29": page_html((28, 80), (27, 120))}
    asked = []
    def get(url):
        asked.append(url)
        return SimpleNamespace(status_code=200, text=pages[url])
    posts = direct._fetch("Chan", max_age_minutes=90, max_pages=5, get=get, now=now)
    assert asked == ["https://t.me/s/Chan", "https://t.me/s/Chan?before=29"]
    assert [p["pid"] for p in posts] == ["Chan/27", "Chan/28", "Chan/29", "Chan/30"]
    # bounded: every page still fresh, but max_pages stops it
    asked.clear()
    fresh = {u: page_html((30, 1), (29, 2)) for u in pages}
    fresh["https://t.me/s/Chan?before=29"] = page_html((28, 3), (27, 4))
    posts = direct._fetch("Chan", max_age_minutes=90, max_pages=2,
                          get=lambda u: (asked.append(u),
                                         SimpleNamespace(status_code=200, text=fresh[u]))[1],
                          now=now)
    assert len(asked) == 2 and len(posts) == 4
    # oldest already past the age limit: one page only
    asked.clear()
    old = {"https://t.me/s/Chan": page_html((30, 5), (29, 200))}
    direct._fetch("Chan", max_age_minutes=90, max_pages=5,
                  get=lambda u: (asked.append(u),
                                 SimpleNamespace(status_code=200, text=old[u]))[1],
                  now=now)
    assert asked == ["https://t.me/s/Chan"]


def test_edited_post_is_reprocessed_within_age_and_dedup_guards():
    holder = {"html": _post_html(
        "Chan/60", '<a href="https://www.amazon.eg/dp/B0EDITED01">لينك</a>')}
    sent, c, seen = [], ctx(), {"asins": {}, "fps": {}}
    sc = make_sc(sent)
    fetch = lambda ch: direct.parse_posts(holder["html"])
    resolver = lambda u: (direct.leads.asin_from(u), None)
    assert direct.run(sc, SETTINGS, seen, c, fetch=fetch, resolver=resolver,
                      sleep=lambda x: None) == 0    # no readable name yet
    assert "Chan/60" in seen["leads"]["posts"] and seen["leads"]["hashes"]["Chan/60"]
    holder["html"] = _post_html(
        "Chan/60", 'شاشة سامسونج 55 بوصة<br>السعر 1250 جنيه بدلا من 2000 جنيه<br>'
                   '<a href="https://www.amazon.eg/dp/B0EDITED01">لينك</a>')
    assert direct.run(sc, SETTINGS, seen, c, fetch=fetch, resolver=resolver,
                      sleep=lambda x: None) == 1    # the edit is picked up
    assert "1,250" in sent[0]["caption"]
    holder["html"] = _post_html(
        "Chan/60", 'شاشة سامسونج 55 بوصة<br>السعر 1000 جنيه بدلا من 2000 جنيه<br>'
                   '<a href="https://www.amazon.eg/dp/B0EDITED01">لينك</a>')
    assert direct.run(sc, SETTINGS, seen, c, fetch=fetch, resolver=resolver,
                      sleep=lambda x: None) == 0    # dedup: already posted, held
    assert len(sent) == 1
    assert direct.run(sc, SETTINGS, seen, c, fetch=fetch, resolver=resolver,
                      sleep=lambda x: None) == 0    # unchanged: not reprocessed again
    assert c["stats"]["direct_edited_reprocess"] == 2


def test_split_product_falls_back_to_source_picture_not_logo():
    from PIL import Image
    body = ('بسكويت لوكس 12 قطعة ب47<br>قهوة نسكافيه 24 كيس ب119<br>'
            '<a href="https://www.amazon.eg/dp/B0AAAAAAAA">لينك</a><br>'
            '<a href="https://www.amazon.eg/dp/B0BBBBBBBB">لينك</a>')
    sent, c, seen, urls, cards = [], ctx(), {"asins": {}, "fps": {}}, [], []
    def download(url):
        urls.append(url)
        return Image.new("RGB", (600, 600), "red") if "cdn.example" in url else None
    sc = make_sc(sent, download_image=download,
                 make_card=lambda img, *a, **k: (cards.append(img), b"card")[1])
    n = direct.run(sc, SETTINGS, seen, c,
                   fetch=lambda ch: direct.parse_posts(
                       _post_html("Chan/70", body, photo="https://cdn.example/collage.jpg")),
                   resolver=lambda u: (direct.leads.asin_from(u), None),
                   sleep=lambda x: None)
    # owner, Dec 23 2026: no logo placeholder posts — when Amazon serves no
    # picture, the source post's picture goes on the card instead
    assert n == 2 and all(card is not None for card in cards)
    assert any("cdn.example" in u for u in urls)
    assert c["stats"]["direct_image_source_split"] == 2


def test_fingerprint_dedup_across_runs_and_old_book_cleanup():
    assert direct._fingerprint(SimpleNamespace(), "شاشة سامسونج 55 بوصة", 1250.0) == \
        scanner.fingerprint("شاشة سامسونج 55 بوصة", 1250.0)
    body = ('شاشة سامسونج 55 بوصة<br>السعر 1250 جنيه<br>'
            '<a href="https://www.amazon.eg/dp/{asin}">لينك</a>')
    sent, c, seen = [], ctx(), {"asins": {}, "fps": {}}
    sc = make_sc(sent, fingerprint=scanner.fingerprint)
    resolver = lambda u: (direct.leads.asin_from(u), None)
    n = direct.run(sc, SETTINGS, seen, c,
                   fetch=lambda ch: direct.parse_posts(
                       _post_html("Chan/80", body.format(asin="B0AAAAAAAA"))),
                   resolver=resolver, sleep=lambda x: None)
    assert n == 1 and len(seen["fps"]) == 1          # persisted on publish
    n = direct.run(sc, SETTINGS, seen, c,
                   fetch=lambda ch: direct.parse_posts(
                       _post_html("Chan/81", body.format(asin="B0BBBBBBBB"))),
                   resolver=resolver, sleep=lambda x: None)
    assert n == 0 and len(sent) == 1                 # same title+price, other ASIN
    assert c["stats"]["direct_skip_fingerprint"] == 1
    # old leads-book entries are cleaned, recent ones kept
    now = time.time()
    seen["leads"]["posts"]["Old/1"] = now - 30 * 86400
    seen["leads"]["hashes"]["Old/1"] = {"h": "x", "t": now - 30 * 86400}
    seen["leads"]["done"]["Old/1"] = {"t": now - 30 * 86400, "deals": {}}
    seen["leads"]["quiet_seen"] = {"Old/2": now - 2 * 86400}
    seen["fps"]["stale|100"] = now - 90 * 86400
    direct.run(sc, SETTINGS, seen, c, fetch=lambda ch: [], resolver=resolver,
               sleep=lambda x: None)
    assert "Old/1" not in seen["leads"]["posts"]
    assert "Old/1" not in seen["leads"]["hashes"]
    assert "Old/1" not in seen["leads"]["done"]
    assert "Old/2" not in seen["leads"]["quiet_seen"]
    assert "stale|100" not in seen["fps"] and len(seen["fps"]) == 1
    assert "Chan/80" in seen["leads"]["posts"]


def test_partial_failure_retries_only_the_remaining_deal():
    body = ('بسكويت لوكس 12 قطعة ب47<br>قهوة نسكافيه 24 كيس ب119<br>'
            'مكرونة الضحى 400 جرام ب19<br>'
            '<a href="https://www.amazon.eg/dp/B0AAAAAAAA">لينك</a><br>'
            '<a href="https://www.amazon.eg/dp/B0BBBBBBBB">لينك</a><br>'
            '<a href="https://www.amazon.eg/dp/B0CCCCCCCC">لينك</a>')
    sent, c, seen = [], ctx(), {"asins": {}, "fps": {}}
    state = {"fail_middle": True}
    def send(caption, image, card, link, handle, buttons=None):
        if state["fail_middle"] and "B0BBBBBBBB" in link:
            return "failed"
        sent.append({"caption": caption, "link": link})
        return "card"
    sc = make_sc(sent, send_deal=send)
    fetch = lambda ch: direct.parse_posts(_post_html("Chan/90", body))
    resolver = lambda u: (direct.leads.asin_from(u), None)
    n = direct.run(sc, SETTINGS, seen, c, fetch=fetch, resolver=resolver,
                   sleep=lambda x: None)
    assert n == 2 and len(sent) == 2
    assert "Chan/90" not in seen["leads"]["posts"]   # not read: outcome incomplete
    assert set(seen["leads"]["done"]["Chan/90"]["deals"]) == {"B0AAAAAAAA", "B0CCCCCCCC"}
    state["fail_middle"] = False
    n = direct.run(sc, SETTINGS, seen, c, fetch=fetch, resolver=resolver,
                   sleep=lambda x: None)
    assert n == 1 and len(sent) == 3                 # only the middle deal retried
    assert "B0BBBBBBBB" in sent[-1]["link"] and "قهوة" in sent[-1]["caption"]
    assert "Chan/90" in seen["leads"]["posts"]
    assert direct.run(sc, SETTINGS, seen, c, fetch=fetch, resolver=resolver,
                      sleep=lambda x: None) == 0
