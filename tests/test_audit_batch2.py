"""Audit batches 1-2: price unity, image cover, Telegram retry/caption cap,
variant-preserving links, decimal-comma prices, atomic/pruned seen memory,
and the stable fingerprint. Plain test_ functions; network and sleep mocked.
"""
import json
import time
from io import BytesIO

import requests
from PIL import Image

import scanner

S = {"affiliate_tag": "ours-21", "suspicious_discount": 90,
     "affiliate_disclosure": "", "card_style": "v2"}


# ---------- prices ----------

def test_parse_price_decimal_comma_and_thousands():
    assert scanner.parse_price("12,50") == 12.50
    assert scanner.parse_price("12,5 جنيه") == 12.5
    assert scanner.parse_price("1,234") == 1234.0          # thousands, not 1.234
    assert scanner.parse_price("12,500") == 12500.0
    assert scanner.parse_price("1,234.50") == 1234.50
    assert scanner.parse_price("1.234,50") == 1234.50
    assert scanner.parse_price("12.50") == 12.50
    assert scanner.parse_price("EGP 73.50") == 73.50
    assert scanner.parse_price("") is None
    assert scanner.parse_price("جنيه") is None


def test_discount_label_floors_and_caps_at_99():
    assert scanner.discount_label(89.9) == "89%"
    assert scanner.discount_label(50.0) == "50%"
    assert scanner.discount_label(99.6) == "99%"
    assert scanner.discount_label(100) == "99%"
    assert scanner.discount_label(0) == "0%"
    # the suspicious headline still judges the raw, uncapped discount
    assert "خصم غير طبيعي" in scanner.headline(99.6, S)


def test_caption_prices_use_exact_money_and_floored_discount():
    cap = scanner.build_caption("منتج", 73.50, 200.25, 63.9, S, [])
    assert "بقى: <b>73.5 جنيه</b>" in cap          # never rounded up to 74
    assert "كان: <s>200.25 جنيه</s>" in cap
    assert "وفّرت <b>126.75 جنيه</b>" in cap
    assert "خصم <b>63%</b>" in cap
    cheap = scanner.build_caption("منتج", 73.50, None, 0, S, [], cheap=True)
    assert "السعر: <b>73.5 جنيه</b>" in cheap
    no_discount = scanner.build_caption("منتج", 73.50, None, 0, S, [])
    assert "السعر: <b>73.5 جنيه</b>" in no_discount


def test_bundle_caption_and_buttons_use_exact_money(monkeypatch):
    bundle = {"save": 10.25, "items": [
        {"short": "أ", "price": 73.50, "list_price": 100.25, "asin": "B0AAAAAAAA"},
        {"short": "ب", "price": 20.0, "list_price": None, "asin": "B0BBBBBBBB"}]}
    cap = scanner.build_caption("باقة", 73.50, None, 0, S, [], bundle=bundle)
    assert "يبدأ من: <b>73.5 جنيه</b>" in cap
    assert "توفير الباقة: <b>10.25 جنيه</b>" in cap
    assert "<b>73.5 جنيه</b> (كان 100.25)" in cap
    monkeypatch.setitem(scanner.BUNDLES, "B0AAAAAAAA+B0BBBBBBBB", bundle)
    buttons = scanner.bundle_buttons("B0AAAAAAAA+B0BBBBBBBB", S)
    assert "73.5 جنيه" in buttons[0][0]


class _FakeDraw:
    def __init__(self):
        self.texts = []

    def textlength(self, text, font=None):
        return len(text) * 10

    def text(self, xy, text, font=None, fill=None, anchor=None):
        self.texts.append(text)


def test_draw_price_uses_exact_money():
    d = _FakeDraw()
    scanner._draw_price(d, 0, 0, 73.50, 100, "white")
    assert "73.5" in d.texts
    assert "74" not in d.texts


def test_card_was_save_and_discount_label(monkeypatch):
    drawn = []
    real_ctext = scanner._ctext

    def recording_ctext(d, xy, text, font, fill, anchor="la"):
        drawn.append(text)
        return real_ctext(d, xy, text, font, fill, anchor)

    monkeypatch.setattr(scanner, "_ctext", recording_ctext)
    img = Image.new("RGB", (400, 300), (10, 20, 30))
    card = scanner.make_card(img, 99.6, 73.50, 200.25, "chan", S)
    assert card[:2] == b"\xff\xd8"                  # a JPEG went out
    assert "خصم 99%" in drawn                       # floored + capped, not 100%
    assert "200.25 جنيه" in drawn
    assert "وفّر 126.75 جنيه" in drawn


def test_bundle_card_tile_and_save_use_exact_money(monkeypatch):
    drawn = []
    real_ctext = scanner._ctext
    monkeypatch.setattr(scanner, "_ctext",
                        lambda d, xy, text, font, fill, anchor="la":
                        (drawn.append(text), real_ctext(d, xy, text, font, fill, anchor))[1])
    monkeypatch.setattr(scanner, "download_image", lambda url: None)
    bundle = {"save": 10.25, "items": [
        {"short": "A", "price": 73.50, "image": None},
        {"short": "B", "price": 20.0, "image": None}]}
    scanner.make_bundle_card(bundle, 73.50, "chan", S)
    assert "73.5 جنيه" in drawn
    assert "وفّر 10.25 جنيه" in drawn


# ---------- image cover ----------

def test_cover_caps_upscale_at_2x_zoom110_anchored_top_right():
    # 100x50 -> crop 12% left/bottom = 88x44, fit capped 2x, +10% zoom
    # = 194x97, right/top fixed
    out = scanner._cover(Image.new("RGB", (100, 50), (0, 0, 255)), 1080, 730)
    assert out.size == (1080, 730)
    assert out.getpixel((1079, 0)) == (0, 0, 255)        # top-right corner kept
    assert out.getpixel((886, 48)) == (0, 0, 255)        # left edge of picture
    assert out.getpixel((885, 48)) == (255, 255, 255)    # white on the left
    assert out.getpixel((1079, 96)) == (0, 0, 255)
    assert out.getpixel((1079, 97)) == (255, 255, 255)   # white below


def test_cover_zoom110_crops_left_and_bottom_only():
    img = Image.new("RGB", (1080, 730), (0, 0, 255))
    img.paste(Image.new("RGB", (200, 200), (255, 0, 0)), (880, 0))      # top-right
    img.paste(Image.new("RGB", (200, 200), (0, 255, 0)), (0, 530))      # bottom-left
    out = scanner._cover(img, 1080, 730)
    assert out.getpixel((1079, 0)) == (255, 0, 0)        # right/top preserved
    assert out.getpixel((0, 729)) == (0, 0, 255)         # bottom-left cropped away
    # no green (the bottom-left "logo") anywhere in the output
    assert (0, 255, 0) not in set(out.getdata())


def test_cover_composites_transparency_onto_white():
    ghost = Image.new("RGBA", (400, 400), (255, 0, 0, 0))   # fully transparent red
    out = scanner._cover(ghost, 1080, 730)
    assert out.getpixel((540, 365)) == (255, 255, 255)      # white, not red/black
    half = Image.new("RGBA", (400, 400), (255, 0, 0, 128))
    out = scanner._cover(half, 1080, 730)
    r, g, b = out.getpixel((540, 365))
    assert r > 200 and 100 < g < 160 and 100 < b < 160      # pink on white


def test_download_image_preserves_alpha(monkeypatch):
    buf = BytesIO()
    Image.new("RGBA", (8, 8), (255, 0, 0, 0)).save(buf, "PNG")
    png = buf.getvalue()

    class Resp:
        ok, status_code, content = True, 200, png

    monkeypatch.setattr(scanner.requests, "get", lambda *a, **k: Resp())
    img = scanner.download_image("https://example.com/p.png")
    assert img.mode == "RGBA"
    assert img.getpixel((0, 0))[3] == 0


# ---------- product links ----------

def test_product_link_keeps_variant_params_and_our_tag_only():
    url = ("https://www.amazon.eg/dp/B012345678?th=1&psc=1&language=ar_EG"
           "&currency=EGP&tag=sourcechannel-21&ref=sr_1_1&linkCode=osi&smid=A1")
    link = scanner.product_link("B012345678", S, url=url)
    assert link == ("https://www.amazon.eg/dp/B012345678"
                    "?th=1&psc=1&language=ar_EG&currency=EGP&tag=ours-21")
    assert "sourcechannel" not in link and "ref=" not in link


def test_product_link_without_url_or_affiliate_is_unchanged():
    assert scanner.product_link("B012345678", S) == \
        "https://www.amazon.eg/dp/B012345678?tag=ours-21"
    growth = {**S, "growth_mode": True}
    assert scanner.product_link("B012345678", growth,
                                url="https://www.amazon.eg/dp/B012345678?th=1&tag=x-21") == \
        "https://www.amazon.eg/dp/B012345678?th=1"
    assert scanner.product_link("B0BBBBBBBB+B0AAAAAAAA", S) == \
        "https://www.amazon.eg/s?k=B0AAAAAAAA|B0BBBBBBBB&tag=ours-21"


# ---------- Telegram ----------

class _Resp:
    def __init__(self, status, body=None):
        self.status_code = status
        self.ok = 200 <= status < 300
        self._body = body if body is not None else {"ok": self.ok, "result": {"message_id": 5}}
        self.text = json.dumps(self._body)
        self.headers = {}

    def json(self):
        return self._body


def _telegram(monkeypatch, outcomes):
    """Mock requests.post/time.sleep; outcomes are _Resp or exceptions."""
    calls, sleeps = [], []

    def fake_post(url, data=None, json=None, files=None, timeout=None):
        calls.append({"url": url, "data": data, "json": json, "files": files})
        outcome = outcomes[min(len(calls) - 1, len(outcomes) - 1)]
        if isinstance(outcome, Exception):
            raise outcome
        return outcome

    monkeypatch.setattr(scanner, "DRY_RUN", False)
    monkeypatch.setattr(scanner, "TOKEN", "test-token")
    monkeypatch.setattr(scanner, "CHANNEL_ID", "@chan")
    monkeypatch.setattr(scanner, "CHAT_ID", None)
    monkeypatch.setattr(scanner.requests, "post", fake_post)
    monkeypatch.setattr(scanner.time, "sleep", sleeps.append)
    return calls, sleeps


def test_telegram_429_retries_once_after_retry_after(monkeypatch):
    limited = _Resp(429, {"ok": False, "error_code": 429,
                          "parameters": {"retry_after": 7}})
    calls, sleeps = _telegram(monkeypatch, [limited, _Resp(200)])
    mode = scanner.send_deal("caption", "https://img", b"cardbytes",
                             "https://link", "chan")
    assert mode == "card"
    assert len(calls) == 2
    assert sleeps == [7, 1.5]           # retry_after, then the rate-limit sleep


def test_telegram_5xx_retry_wait_is_capped_and_only_once(monkeypatch):
    busy = _Resp(503, {"ok": False, "error_code": 503,
                       "parameters": {"retry_after": 9999}})
    calls, sleeps = _telegram(monkeypatch, [busy, busy, _Resp(200)])
    assert scanner._post("sendMessage", {"chat_id": "@chan", "text": "x"}) is None
    assert len(calls) == 2              # one retry, never a third attempt
    assert sleeps == [30]               # retry_after capped


def test_telegram_other_4xx_is_not_retried(monkeypatch):
    calls, sleeps = _telegram(monkeypatch, [_Resp(400, {"ok": False, "error_code": 400})])
    assert scanner._post("sendMessage", {"chat_id": "@chan", "text": "x"}) is None
    assert len(calls) == 1 and sleeps == []


def test_telegram_timeout_is_never_retried_or_fallen_back(monkeypatch):
    calls, sleeps = _telegram(monkeypatch,
                              [requests.ReadTimeout("timed out"), _Resp(200)])
    mode = scanner.send_deal("caption", "https://img", b"cardbytes",
                             "https://link", "chan")
    assert mode == "failed"
    assert len(calls) == 1              # no retry, no url-photo/text duplicate
    assert sleeps == [1.5]              # rate-limit sleep preserved


def test_long_caption_is_capped_at_1024_and_keeps_the_card(monkeypatch):
    calls, _ = _telegram(monkeypatch, [_Resp(200)])
    caption = "<b>عرض</b>\n" + "تفاصيل المنتج " * 200 + "<b>73.5 جنيه</b>"
    mode = scanner.send_deal(caption, "https://img", b"cardbytes",
                             "https://link", "chan")
    assert mode == "card"
    assert len(calls) == 1
    sent = calls[0]["data"]["caption"]
    assert len(sent) <= 1024
    assert calls[0]["files"]["photo"][1] == b"cardbytes"
    # truncation never leaves a tag or entity split open
    cut = scanner._truncate_caption("<b>" + "x" * 2000 + "</b>", 1024)
    assert len(cut) == 1024 and cut.endswith("…</b>")
    assert scanner._truncate_caption("قصير", 1024) == "قصير"


# ---------- seen memory ----------

def _seen_file(monkeypatch, tmp_path):
    path = tmp_path / "seen.json"
    monkeypatch.setattr(scanner, "SEEN_FILE", path)
    monkeypatch.setattr(scanner, "SEEN_EXTRA", [])
    return path


def test_save_seen_is_atomic_and_prunes_every_section(monkeypatch, tmp_path):
    path = _seen_file(monkeypatch, tmp_path)
    now = time.time()
    day = 86400
    seen = {
        "asins": {"NEW": {"price": 1, "t": now}, "OLD": {"price": 1, "t": now - 61 * day}},
        "fps": {"new|1.00": now, "old|1.00": now - 61 * day},
        "unknown": {"NEW": {"n": 1, "t": now}, "OLD": {"n": 1, "t": now - 8 * day}},
        "leads": {
            "posts": {"Chan/2": now, "Chan/1": now - 4 * day},
            "quiet_seen": {"Chan/2": now, "Chan/1": now - 2 * day},
            "asins": {"QUEUED": {"t": now - 30 * day, "done": False}},
        },
    }
    scanner.save_seen(seen)
    saved = json.loads(path.read_text(encoding="utf-8"))
    assert list(saved["asins"]) == ["NEW"]
    assert list(saved["fps"]) == ["new|1.00"]
    assert list(saved["unknown"]) == ["NEW"]
    assert list(saved["leads"]["posts"]) == ["Chan/2"]
    assert list(saved["leads"]["quiet_seen"]) == ["Chan/2"]
    assert "QUEUED" in saved["leads"]["asins"]      # the queue is not pruned here
    assert not list(tmp_path.glob(".seen.json.tmp-*"))   # no temp left behind
    assert "OLD" in seen["asins"]                   # caller's dict not mutated
    loaded = scanner.load_seen()
    assert list(loaded["asins"]) == ["NEW"]


def test_load_seen_prunes_old_entries(monkeypatch, tmp_path):
    path = _seen_file(monkeypatch, tmp_path)
    now = time.time()
    path.write_text(json.dumps({
        "asins": {"OLD": {"price": 1, "t": now - 61 * 86400}},
        "fps": {"old|1.00": now - 61 * 86400},
        "leads": {"posts": {"Chan/1": now - 4 * 86400},
                  "quiet_seen": {"Chan/1": now - 2 * 86400}},
    }), encoding="utf-8")
    loaded = scanner.load_seen()
    assert loaded["asins"] == {} and loaded["fps"] == {}
    assert loaded["leads"]["posts"] == {} and loaded["leads"]["quiet_seen"] == {}


def test_corrupt_seen_is_backed_up_not_wiped(monkeypatch, tmp_path):
    path = _seen_file(monkeypatch, tmp_path)
    path.write_text("{broken json", encoding="utf-8")
    loaded = scanner.load_seen()
    assert loaded["asins"] == {} and loaded["fps"] == {}
    backups = list(tmp_path.glob("seen.json.corrupt-*"))
    assert len(backups) == 1
    assert backups[0].read_text(encoding="utf-8") == "{broken json"
    assert path.read_text(encoding="utf-8") == "{broken json"   # untouched by load
    scanner.save_seen({"asins": {"A": {"price": 1, "t": time.time()}}, "fps": {}})
    assert json.loads(path.read_text(encoding="utf-8"))["asins"]
    assert backups[0].read_text(encoding="utf-8") == "{broken json"  # copy survives


def test_failed_atomic_replace_keeps_the_old_seen_file(monkeypatch, tmp_path):
    path = _seen_file(monkeypatch, tmp_path)
    path.write_text('{"asins": {}, "fps": {}}', encoding="utf-8")

    def boom(src, dst):
        raise OSError("disk gone")

    monkeypatch.setattr(scanner.os, "replace", boom)
    try:
        scanner.save_seen({"asins": {"A": {"price": 1, "t": time.time()}}, "fps": {}})
        raise AssertionError("save_seen should have raised")
    except OSError:
        pass
    assert path.read_text(encoding="utf-8") == '{"asins": {}, "fps": {}}'
    assert not list(tmp_path.glob(".seen.json.tmp-*"))


# ---------- fingerprint ----------

def test_fingerprint_is_normalized_title_plus_exact_price():
    a = scanner.fingerprint("  Adidas Men's Shoes!! ", 73.50)
    b = scanner.fingerprint("adidas men s shoes", 73.5)
    assert a == b
    assert a != scanner.fingerprint("adidas men s shoes", 74)
    assert a != scanner.fingerprint("adidas men s shoes", 73.51)
    assert scanner.fingerprint("سماعة إلكترونية ٤", 100) == \
        scanner.fingerprint("سماعه الكترونيه 4", 100.0)
    assert scanner.fingerprint("Sponsored Ad - Widget", 10) == \
        scanner.fingerprint("widget", 10)
