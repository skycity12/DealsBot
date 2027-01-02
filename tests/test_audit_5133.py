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
    n, sent, seen = run([post, post2])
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
