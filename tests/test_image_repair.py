"""Logo-card posts (owner, Dec 23 2026): product picture must be fetched,
and posts that went out with the logo get their picture replaced."""
import time
from types import SimpleNamespace

from PIL import Image

import direct
from test_direct import SETTINGS, ctx, make_sc
from test_reprocess_today import page


def test_amazon_image_tries_static_pattern_after_widget_placeholder():
    tried = []

    def download(url):
        tried.append(url)
        if "ssl-images-amazon" in url:
            return Image.new("RGB", (600, 600), "red")
        return Image.new("RGB", (1, 1))          # widget placeholder

    sc = SimpleNamespace(download_image=download)
    img = direct.amazon_image(sc, "B0GY97MPT2", {"affiliate_tag": "t-21"})
    assert img is not None and img.size == (600, 600)
    assert any("ssl-images-amazon" in u for u in tried)


def test_split_product_falls_back_to_source_picture_not_logo():
    sent, cards = [], []
    sc = make_sc(sent,
                 download_image=lambda url: (Image.new("RGB", (600, 600), "red")
                                             if "cdn.example" in url
                                             else Image.new("RGB", (1, 1))),
                 make_card=lambda img, *a, **k: (cards.append(img), b"card")[1])
    html = ('<div class="tgme_widget_message" data-post="Chan/1">'
            '<a class="tgme_widget_message_photo_wrap" '
            'style="width:100px;background-image:url(\'https://cdn.example/collage.jpg\')"></a>'
            '<div class="tgme_widget_message_text">عرضين<br>منتج اول 100 جنيه<br>'
            '<a href="https://www.amazon.eg/dp/B0AAAAAAAA">اول</a><br>'
            'منتج تاني 200 جنيه<br>'
            '<a href="https://www.amazon.eg/dp/B0BBBBBBBB">تاني</a></div>'
            f'<a class="tgme_widget_message_date"><time datetime="{__import__("datetime").datetime.now(__import__("datetime").timezone.utc).isoformat()}"></time></a></div>')
    seen = {"asins": {}, "fps": {}}
    n = direct.run(sc, SETTINGS, seen, ctx(),
                   fetch=lambda ch: direct.parse_posts(html),
                   resolver=lambda u: (direct.leads.asin_from(u), None),
                   sleep=lambda x: None)
    assert n == 2
    assert all(c is not None for c in cards)     # no logo placeholder card


def test_repair_image_posts_replaces_logo_card():
    edited = []
    sc = make_sc([], download_image=lambda url: Image.new("RGB", (600, 600), "red"),
                 make_card=lambda img, *a, **k: b"card",
                 edit_media=lambda mid, card, caption, link, handle:
                     edited.append((mid, caption, link)) or True)
    book = {"published": {}, "repairs": {}}
    preview = ('<div class="tgme_widget_message" data-post="Offerhunter2026/3520">'
               '<div class="tgme_widget_message_text">💰 <b>عرض</b><br><br>'
               '🛍 <b>قهوة العبد</b><br>✅ بقى: <b>200 جنيه</b></div>'
               '<a class="tgme_widget_message_inline_button" '
               'href="https://www.amazon.eg/dp/B0GY97MPT2?tag=t-21">اشتري</a></div>')

    class R:
        status_code = 200
        text = preview

    direct.repair_image_posts(sc, SETTINGS, book, time.time(), get=lambda url: R())
    assert edited and edited[0][0] == 3520
    assert "قهوة العبد" in edited[0][1] and "<br>" not in edited[0][1]
    assert "B0GY97MPT2" in edited[0][2]
    assert book["repairs"]["img:3520"]["done"] is True
