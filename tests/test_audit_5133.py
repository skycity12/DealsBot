"""Jan 2 2027 audit around post 5133 (posts 5070-5134): logo-card picture,
marketing/fragment titles, leaked spec lines, untitled/marketing collections
and a duplicated collection caption. Mistake review only — no quality gate."""
from types import SimpleNamespace

import direct
from test_direct import SETTINGS, ctx, make_sc
from test_pre_publish_review import page, run

LINK = "https://www.amazon.eg/dp/B0X?tag=offershunte0f-21"


def _issues(caption, title, price=None, was=None, grouped=False):
    cleaned, _ = direct.clean_caption(caption, grouped)
    return cleaned, direct.pre_publish_issues(
        cleaned, grouped, title, price, was, LINK)


def test_post_5133_caption_itself_is_sound():
    # the fault was the picture (img=none -> logo card), not text/link/price
    _, issues = _issues(
        "🛍 <b>ماكينة صنع الزبادي من سيتي موديل HMA-1003</b>\n\n"
        "✅ السعر: <b>399 جنيه</b>",
        "ماكينة صنع الزبادي من سيتي موديل HMA-1003", 399)
    assert issues == []


def test_marketing_and_fragment_titles_held():
    cases = [
        ("فيبا نزلت", 67, "marketing_title"),                    # 5103
        ("توت ب 187ج", 187, "fragment_title"),                   # 5108
        ("ضمان سنتين - الشاشة 4K UHD بمعدل تحديث 50Hz ب", 39999,
         "fragment_title"),                                      # 5093
        ("صنع فى البرازيل - محتويات العبوة: 1 × سكين خضروات 8 سم", 999,
         "fragment_title"),                                      # 5113
    ]
    for title, price, want in cases:
        cap = f"🛍 <b>{title}</b>\n\n✅ السعر: <b>{price} جنيه</b>"
        assert want in _issues(cap, title, price)[1], title


def test_sound_short_titles_still_publish():
    for title, price in [("تايد 8 كيلو", 400), ("أحمر شفاه من افون", 156),
                         ("جراب سيليكون", 249)]:
        cap = f"🛍 <b>{title}</b>\n\n✅ السعر: <b>{price} جنيه</b>"
        assert _issues(cap, title, price)[1] == [], title


def test_leaked_spec_lines_cleaned():
    specs = direct.read_specs(
        ["خصومات الجمعة البيضاء علي الالبان ومشتاقتها", "لبن بيتي 0.9 لتر"],
        "لبن بيتي 0.9 لتر", 37.5)
    assert specs == []                                           # 5074
    specs = direct.read_specs(
        ["فوط يومية معطرة عادية من سانيتا، 72 قطعة قياس واحد"],
        "فوط صحية طويلة فريش دايز - 48 قطعة قياس واحد", 106)
    assert specs == []                                           # 5112
    specs = direct.read_specs(
        ["فيبا نزلت سعر ال2 كيلو بسعر 67"], "مسحوق فيبا 2 كيلو", 67)
    assert specs == []                                           # 5103 shape
    for line in ["خصومات الغسيل والتنظيف", "اتوفر كمية", "بسعر ممتاز",
                 "نفس الأوفر متوفر على شرف دي جي",
                 "لو موصلش الأصلي كلم خدمة العملاء وهترجعلك فلوسك",
                 "مقاس 40: كوتشيات اديداس بخصومات ممتازة بمختلف انواعها"]:
        assert direct.read_specs([line], "منتج تجريبي طويل", 100) == [], line


def test_grouped_no_title_and_marketing_title_held():
    _, issues = _issues("🧺 <b>تشكيلة عروض مجمعة</b>",
                        "تشكيلة عروض مجمعة", grouped=True)
    assert "grouped_no_title" in issues                          # 5081
    cleaned, issues = _issues(
        "🧺 <b>تشكيلة عروض مجمعة</b>\n\n🛍 <b>فرق سعر واضح عن الصيدلية</b>\n\n"
        "فوط اولويز بروتكت ماكسي 40 قطعة +6 قطع بسعر 99\n\n"
        "ال26 قطعة ب91 في الصيدليات",
        "فرق سعر واضح عن الصيدلية", grouped=True)
    assert "grouped_marketing_title" in issues                   # 5111
    assert "بسعر 99" not in cleaned and "ب91" not in cleaned


def test_grouped_category_titles_still_publish():
    for title in ["خصومات كويسة جدا علي شوكلاتة مارفيل",        # 5089
                  "خصومات ممتازة على ملابس رافين",               # 5092
                  "عروض وخصومات على منتجات 5 مينتس"]:           # 5121
        cap = f"🧺 <b>تشكيلة عروض مجمعة</b>\n\n🛍 <b>{title}</b>"
        assert _issues(cap, title, grouped=True)[1] == [], title


def test_duplicate_grouped_caption_held():
    # 5084/5085: same collection caption, grouped key differed by one ASIN
    post = ("Chan/1", "مربي فيتراك تين/فراولة 850جم<br>"
            '<a href="https://www.amazon.eg/s?k=B09KC5H164%7CB0B5VDBVDC">كل</a>')
    post2 = ("Chan/2", "مربي فيتراك تين/فراولة 850جم<br>"
             '<a href="https://www.amazon.eg/s?k=B08WJNCJ9V%7CB09KC5H164%7CB0B5VDBVDC">كل</a>')
    # with a source picture on both (a grouped post without one is now
    # held for no product image, which is a different rule)
    from datetime import datetime, timezone
    now = datetime.now(timezone.utc).isoformat()
    html = "".join(
        f'<div class="tgme_widget_message" data-post="{pid}">'
        '<a class="tgme_widget_message_photo_wrap" '
        'style="width:100px;background-image:url(\'https://cdn.example/p.jpg\')"></a>'
        f'<div class="tgme_widget_message_text">{text}</div>'
        f'<a class="tgme_widget_message_date"><time datetime="{now}"></time></a></div>'
        for pid, text in (post, post2))
    sent, seen = [], {"asins": {}, "fps": {}}
    from test_direct import ctx as make_ctx
    n = direct.run(make_sc(sent), SETTINGS, seen, make_ctx(),
                   fetch=lambda ch: direct.parse_posts(html),
                   resolver=lambda u: (direct.leads.asin_from(u), None),
                   sleep=lambda x: None)
    assert n == 1 and len(sent) == 1


def test_source_image_fetch_retried_once():
    from PIL import Image
    calls = []

    def flaky(url):
        calls.append(url)
        return None if len(calls) == 1 else Image.new("RGB", (200, 200), "red")

    sc = SimpleNamespace(download_image=flaky)
    img = direct.source_image(sc, "https://cdn.example/p.jpg", SETTINGS)
    assert img is not None and len(calls) == 2        # transient failure retried


def test_amazon_image_more_url_variants():
    from PIL import Image
    urls = []

    def grab(url):
        urls.append(url)
        return Image.new("RGB", (600, 600), "red") \
            if "LZZZZZZZ" in url else Image.new("RGB", (1, 1))

    sc = SimpleNamespace(download_image=grab)
    img = direct.amazon_image(sc, "B0CXQ37R7D", SETTINGS)
    assert img is not None and any("LZZZZZZZ" in u for u in urls)


def test_post_5133_shape_no_image_held_then_retried():
    # owner, Jan 2 2027: a post with no real product picture after every
    # fetch attempt is held, never published with the logo card; it stays
    # unread so a later run retries the picture
    from PIL import Image

    from test_direct import ctx as make_ctx

    post = ("Chan/5133", "ماكينة صنع الزبادي من سيتي موديل HMA-1003<br>"
            "السعر: 399 جنيه<br>"
            '<a href="https://www.amazon.eg/dp/B0CXQ37R7D">اشتري</a>')
    sent, seen, c = [], {"asins": {}, "fps": {}}, make_ctx()
    sc = make_sc(sent, download_image=lambda url: None)
    n = direct.run(sc, SETTINGS, seen, c,
                   fetch=lambda ch: direct.parse_posts(page([post])),
                   resolver=lambda u: (direct.leads.asin_from(u), None),
                   sleep=lambda x: None)
    assert n == 0 and not sent                       # nothing went out
    book = seen["leads"]
    assert "Chan/5133" not in book["posts"]          # unread: retry next run
    assert "B0CXQ37R7D" not in seen["asins"]         # not recorded as posted
    hold = book["image_holds"]["Chan/5133|B0CXQ37R7D"]
    assert hold["reason"] == "no_product_image" and hold["tries"] == 1
    assert c["stats"]["direct_hold_no_image"] == 1
    # the picture turns up on a later run: the same post now publishes
    sc2 = make_sc(sent, download_image=lambda url: Image.new("RGB", (600, 600)))
    n2 = direct.run(sc2, SETTINGS, seen, c,
                    fetch=lambda ch: direct.parse_posts(page([post])),
                    resolver=lambda u: (direct.leads.asin_from(u), None),
                    sleep=lambda x: None)
    assert n2 == 1 and len(sent) == 1
    assert "Chan/5133|B0CXQ37R7D" not in book["image_holds"]


def test_sound_post_with_product_image_still_publishes():
    from PIL import Image

    from test_direct import ctx as make_ctx

    post = ("Chan/7", "ماكينة صنع الزبادي من سيتي موديل HMA-1003<br>"
            "السعر: 399 جنيه<br>"
            '<a href="https://www.amazon.eg/dp/B0CXQ37R7D">اشتري</a>')
    sent, seen, c = [], {"asins": {}, "fps": {}}, make_ctx()
    sc = make_sc(sent, download_image=lambda url: Image.new("RGB", (600, 600)))
    n = direct.run(sc, SETTINGS, seen, c,
                   fetch=lambda ch: direct.parse_posts(page([post])),
                   resolver=lambda u: (direct.leads.asin_from(u), None),
                   sleep=lambda x: None)
    assert n == 1 and len(sent) == 1
    assert sent[0]["link"].endswith("tag=mytag-21")
