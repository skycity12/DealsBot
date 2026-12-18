"""Direct mode for the lead channels (owner, Dec 14 2026).

Every new post of the lead channels that names ONE amazon.eg product goes out on our
channel, without opening a single Amazon page:

  * the ASIN comes from the post's own link (short links are followed only across the
    approved redirect hosts, see leads.resolve_product);
  * the link on our post is built from that ASIN with our own affiliate tag, so the
    source channel's tag never reaches our readers;
  * title, price and "was" price are read from the post's text, the picture is
    Amazon's own image by ASIN (our logo if there is none; never the source's photo), and the post is laid out with our template;
  * nothing about the seller or the shipping is claimed, because nothing was checked.

No Amazon request means no robot-check page. The cost is that the price is the source
channel's word, not the page's: the caption says so ("السعر زي ما نزل في القناة").

`run(sc, s, seen, ctx)` is called from scanner.main with the scanner module as `sc`,
so this file needs no import of scanner (which would load it a second time).
"""
import random
import re
import time
from datetime import datetime, timezone
from html import escape as html_escape

import requests
from bs4 import BeautifulSoup

import leads
import weekly

_AR_DIGITS = str.maketrans("٠١٢٣٤٥٦٧٨٩٫٬،", "0123456789.,,")
NUM = r"([0-9][0-9,]*(?:\.[0-9]+)?)"
CUR = r"(?:جنيه|جنية|ج\.م|ج\.?\s*م|EGP|LE|L\.E|ج(?![\u0600-\u06FF]))"
PRICE_RES = (
    re.compile(r"(?:السعر|سعره|بسعر|سعر)\s*(?:الحالي|الان|الآن|اليوم)?\s*[:：]?\s*" + NUM, re.I),
    re.compile(r"(?:بقى|بقي|بقا|الآن|دلوقتي|دلوقت)\s*[:：]?\s*" + NUM + r"\s*" + CUR, re.I),
    re.compile(r"(?:بـ|ب)\s*" + NUM + r"\s*" + CUR, re.I),      # "بـ 3,653ج"
    re.compile(NUM + r"\s*" + CUR, re.I),
    re.compile(r"(?:بـ|ب)\s*" + NUM + r"\s*(?:بس|فقط)(?![\u0600-\u06FF])", re.I),   # "ب 240 بس"
    re.compile(r"(?:بـ|ب)\s*" + NUM + r"[ \t]*$", re.I | re.M),                       # "بـ119" alone on a line
    # last resort: "ب119" with no currency at all, unless the number counts something
    re.compile(r"(?:بـ|ب)\s*" + NUM +
               r"(?!\s*(?:لتر|كجم|كيلو|جم|جرام|قطعة|قطع|سم|ملم|مل|بوصة|شهر|سنة|سنه|رام|جيجا|واط|وات))",
               re.I),
)
LIST_RES = (
    re.compile(r"(?:بدلا من|بدلاً من|بدلا|بدلاً|بدل|كان|السعر قبل|السعر الاصلي|السعر الأصلي)\s*[:：]?\s*" + NUM, re.I),
)
# a reference price the source states in another currency ("سعرها الرسمي 75 دولار"): printed
# as the source's own words, never converted and never used to compute a discount
REF_RES = (
    re.compile(r"(?:السعر|سعرها|سعره|سعر)\s*(?:الرسمي|الأصلي|الاصلي)\s*[:：]?\s*" + NUM + r"\s*(?:دولار|USD)", re.I),
    re.compile(NUM + r"\s*(?:دولار|USD|\$)", re.I),
)
_CUR_RE = re.compile(r"^\s*" + CUR)

# A number in the post that is not what the buyer pays: a discount, a saving or a
# spend threshold ("خصم 100ج عند الشراء بـ 500ج", "وفر 600 جنيه"). It is never the price.
_NOT_A_PRICE_BEFORE = re.compile(
    r"(?:و\s*)?(?:خصم|وفر|وفّر|وفرت|وفّرت|توفير|بحد[\sـ]*أقصى|بحد[\sـ]*اقصى|"
    r"أقل[\sـ]*قيمة|اقل[\sـ]*قيمه|الشراء[\sـ]*ب|شراء[\sـ]*ب)[\sـ]*$")
_NOT_A_PRICE_AFTER = re.compile(r"^\s*(?:و\s*)?(?:خصم|وفر|وفّر|توفير|بحد[\sـ]*أقصى)")

# The source's own condition on the price: it is only what the buyer pays with a coupon,
# a card or a quantity. Printed as the plain price it is a price nobody can get (owner,
# Dec 17 2026: posts 2915 and 2916 went out at 22.7 and 2,320 that way).
_CONDITION_AFTER = re.compile(
    r"^\s*[-–—:،,|]?\s*(?:(?:فقط|بس|!|\.)\s*)*(?P<cond>"
    r"(?:بعد|مع)\s+(?:خصم|تطبيق)\s+(?:الكوبون|كوبون|الكود|كود|الخصم|كوبونات)[^✅\n🔗]{0,20}"
    r"|(?:عند\s*شراء|لما\s*تشتري|لما\s*تشترى|لو\s*اشتريت|ضيف|أضف|اضف)\s+[^✅\n🔗]{1,26}"
    r"|بكوبون[^✅\n🔗]{0,16}|بكارت[^✅\n🔗]{0,20}|ببطاق\w*[^✅\n🔗]{0,20}|بخصم\s*\d+)")
_CONDITION_BEFORE = re.compile(
    r"(?:(?:بعد|مع)\s+(?:خصم|تطبيق)\s+(?:الكوبون|كوبون|الكود|كود)"
    r"|(?:عند\s*شراء|لما\s*تشتري|لما\s*تشترى)\s*[^✅\n🔗]{0,14})\s*$")
EMOJI_RE = re.compile(
    "[\U0001F000-\U0001FAFF☀-➿⬀-⯿️‍‎‏←-⇿"
    "■-◿•✅❌]+")
URL_RE = re.compile(r"https?://\S+|t\.me/\S+|@\w+", re.I)
SKIP_LINE_RE = re.compile(
    r"^(?:السعر|بسعر|سعر|بدلا|بدلاً|كان|خصم|وفر|وفّر|اشتري|اشترى|لينك|رابط|للشراء|الرابط|"
    r"شحن|البائع|الكود|كوبون|اشترك|تابع|انضم|قناة|اطلب|اطلبوا|احجز|اشتر|من هنا)", re.I)
BAD_TITLE_RE = re.compile(r"^[\d\s.,%:\-–|/+]+$")
# where a name stops and the price phrase starts: "... موديل 2498 بـ 3,653ج (بدلا من ..."
TITLE_CUT_RE = re.compile(
    r"\s*(?:[\(\[]\s*(?:بدلا|بدلاً|بدل|كان|السعر|سعر|بسعر)|"
    r"(?:بسعر|السعر|سعره|سعر|بدلا من|بدلاً من|بدل|كان|الآن|دلوقتي)\b|(?:بـ|ب)\s*[0-9])")


def _norm(text):
    return (text or "").translate(_AR_DIGITS)


def _num(raw):
    try:
        return float(raw.replace(",", ""))
    except (ValueError, AttributeError):
        return None


def _clean_condition(text):
    """The condition as the post words it, cut at the link and the emoji that follow."""
    c = re.sub(r"\s+", " ", (text or "").strip(" -–—:،,|·•"))
    c = re.split(r"\s+(?:هنا|http|www|اقل سعر|أقل سعر|اقل من|أقل من)", c)[0]
    c = re.sub(r"\s+[A-Za-z]$", "", c)          # a letter left over from the link
    return c.strip(" -–—:،,|·•")


def read_price(text):
    """(price, list_price, condition) from the post's own words.

    The price is the first number the post states as what the buyer pays: a number that
    is a discount, a saving or a spend threshold is skipped, never printed as the price.
    A condition the post attaches to the price (a coupon, a card, a quantity) comes back
    with it in the post's own words, so the caller can print it or leave the post alone.
    A price the text does not state is None, never a guess; a "was" price below the
    price is dropped."""
    # the channels stretch words ("بــــ 240"); the marks are dropped but the line breaks stay
    t = re.sub("[" + _STRETCH + "]", "", _norm(text))
    price = condition = None
    for rx in PRICE_RES:
        for m in rx.finditer(t):
            value = _num(m.group(1))
            if not value or value <= 0:
                continue
            before = t[max(0, m.start(1) - 24):m.start(1)]
            tail = _CUR_RE.sub("", t[m.end():m.end() + 64], count=1)
            if _NOT_A_PRICE_BEFORE.search(before) or _NOT_A_PRICE_AFTER.search(tail):
                continue
            price = value
            hit = _CONDITION_AFTER.match(EMOJI_RE.sub(" ", tail))
            if hit:
                condition = _clean_condition(hit.group("cond")) or None
            else:
                hit = _CONDITION_BEFORE.search(before)
                condition = (_clean_condition(hit.group(0)) or None) if hit else None
            break
        if price is not None:
            break
    if price is None:
        return None, None, None
    list_price = None
    for rx in LIST_RES:
        m = rx.search(t)
        if m:
            list_price = _num(m.group(1))
            break
    if list_price is not None and list_price <= price:
        list_price = None
    return price, list_price, condition


def read_prices(text):
    """(price, list_price): the two-value form of read_price."""
    price, list_price, _ = read_price(text)
    return price, list_price


def read_reference(text):
    """A reference price the source gives in dollars ("سعرها الرسمي 75 دولار"), kept as the
    source's own words. Never converted to pounds and never used for a discount, so the post
    cannot invent a saving that was not checked."""
    t = _norm(text)
    for rx in REF_RES:
        m = rx.search(t)
        if m:
            return f"{m.group(1)} دولار"
    return None


BRAND_RE = re.compile(
    r"\b(?:offers?|deals?|buy|shop)\s*(?:now\s*)?links?\b|\blinks?\s*(?:here|below)\b|رابط العرض|لينك العرض|"
    r"@\w+|t\.me/\S+|(?:اشترك|اشتركوا|تابعنا|تابعونا|انضم|انضموا|شارك|شاركوا)\b[^|\n]*|"
    r"(?:قناة|قناه|جروب|جروبنا|قناتنا)\s+\S+(?:\s+\S+)?\s*(?:للعروض|للخصومات)?|"
    r"(?:عرض|عروض|تخفيض|خصم|كوبون)\s+(?:اليوم|النهاردة|حصري|حصرى|خرافي|مجنون)\b|"
    r"(?:لفترة محدودة|لفترة محدوده|الحق(?:وا)?|سارع(?:وا)?|كمية محدودة|كميه محدوده)",
    re.I)


_STRETCH = "\u0640\u200b\u200c\u200d\u200e\u200f\u2060\ufeff"


def _unstyle(text):
    """The channels stretch their headlines ("بــســعــر مــمــتــاز"): the stretching marks
    are removed so a marketing line is recognised for what it says instead of being read as
    a product name (owner, Dec 17 2026: post 2919 went out with no product in it)."""
    out = (text or "").translate({ord(c): None for c in _STRETCH})
    return re.sub(r"\s+", " ", out).strip()


# "عرض على <product>", "تخفيض حقيقي على سعر <product>": the marketing lead-in is dropped and
# the product behind it kept, instead of losing the whole line (yestahil/3141, Dec 17 2026).
TITLE_PREFIX_RE = re.compile(
    r"^(?:تخفيض|خصم|عرض|عروض|توفير|وفر|لقطة|لقطه|فرصة)\s+"
    r"(?:حقيقي|حصري|حصرى|رائع|ممتاز|كبير|جديد|خرافي|مميز|قوي)?\s*"
    r"(?:على|علي)\s*(?:سعر|أسعار|اسعار)?\s*", re.I)

TITLE_JUNK_RE = re.compile(
    r"^(?:عرض|عروض|لقطة|لقطه|توفير|تخفيض|خصم|فرصة|فرصه|جديد|جديده|جديدة|حصري|حصرى|"
    r"النهاردة|النهارده|أرخص|ارخص|بالصور|بسعر|بسعرها|بسعره|بأقل|باقل|بنصف|بسعر ممتاز|"
    r"بيخلص|ينفد|كمية محدودة|لفترة محدودة|الحق|سارع|توفير من جديد|توفر|"
    r"العرض ده خلص|ببلاش|ببلااش|خلص|نزلت|نزل له|اتووفر|اتوفر|رجع تاني|وصل تاني)\b", re.I)


def clean_title(t):
    """Drop the source channel's own branding and calls to action from a product name, so
    the post reads in our voice. Falls back to the original when nothing is left."""
    c = BRAND_RE.sub(" ", t or "")
    c = re.sub(r"[!!؟?]{2,}", "", c)
    c = re.sub(r"\s+", " ", c).strip(" -–|:*•·‏‎,،.")
    return c if len(c) >= 6 else (t or "")


def _title_lines(lines):
    """Every line of the post, stripped of the emoji, links and stretching the channels add."""
    out = []
    for raw in lines or []:
        line = URL_RE.sub(" ", raw or "")
        line = EMOJI_RE.sub(" ", line)
        line = re.sub(r"#\S+", " ", line)
        line = _unstyle(re.sub(r"\s+", " ", line).strip(" -\u2013|:*\u2022\u00b7\u200f\u200e"))
        if line:
            out.append(line)
    return out


def read_title(lines):
    """The first line of the post that reads like a product name."""
    clean = _title_lines(lines)
    for i, line in enumerate(clean):
        lead = TITLE_PREFIX_RE.sub("", line).strip(" -–|:*•·")
        if lead and lead != line and len(lead) >= 6:
            line = lead
        if TITLE_JUNK_RE.match(line) or SKIP_LINE_RE.match(line):
            continue                                     # "بسعر ممتاز", "لقطة النهاردة", "اطلب من هنا"
        if len(line.split()) <= 4 and not re.search(r"[0-9A-Za-z]", _norm(line)) and any(
                re.search(r"[0-9A-Za-z]", _norm(o)) and not re.search(CUR, _norm(o))
                and not SKIP_LINE_RE.match(o) for o in clean[i + 1:i + 5]):
            continue      # a short slogan with a better-looking name right below it
        if re.search(r"(.)\1\1", line):
            continue      # "امازون نااااو": a stretched word is a shout, not a product name
        nxt = clean[i + 1] if i + 1 < len(clean) else ""
        if nxt and TITLE_JUNK_RE.match(nxt) and not re.search(r"\d", nxt):
            # a line that leads straight into a marketing headline (no number in it) is a
            # preamble, not the product. A line followed by a plain price line is the product.
            continue
        cut = TITLE_CUT_RE.search(_norm(line))     # the name stops where the price phrase starts
        if cut and cut.start() >= 6:
            line = line[:cut.start()].strip(" -\u2013|:*\u2022\u00b7\u200f\u200e")
        if len(line) < 6 or BAD_TITLE_RE.match(line) or SKIP_LINE_RE.match(line):
            continue
        # a line made only of a price phrase ("ب 1554.44 جنيه فقط") is not a name
        if len(re.sub(r"[\d\s.,]+|\b(?:ب|بـ|بس|فقط|جنيه|جنية|ج|ج\.م|EGP|LE)\b", "", _norm(line))) < 3:
            continue
        if re.fullmatch(r"[\d\s.,]*(?:جنيه|ج\.م|EGP)?", _norm(line)):
            continue
        return clean_title(line)[:200]
    return ""


SPEC_DROP_RE = re.compile(
    r"اشترك|اشتركوا|تابع|انضم|شارك(?:وا)?\s+القناة|قناتنا|جروب|"
    r"لينك|رابط|للشراء|اطلب|احجز|الحق|سارع|"
    r"شحن|توصيل|بائع|البائع|يباع|مبيعات|مخزون|كوبون|كود\s*خصم|تقييم|مراجعة|ريفيو|"
    r"\b(?:offers?\s*link|links?|buy|shop|order|click|telegram|channel|join|subscribe|follow|"
    r"amzn|coupon|promo\s*code)\b", re.I)
SPEC_HEADER_RE = re.compile(
    r"^(?:محتويات|مكونات|المحتويات|المكونات|المواصفات|مواصفات|المميزات|مميزات|التفاصيل|تفاصيل|"
    r"الوصف|وصف)(?:\s+(?:المجموعة|المنتج|الكاملة|الكامل|العلبة))?\s*[:：]?$", re.I)
SPEC_MAX_LINES, SPEC_MAX_CHARS = 12, 900


def _fit_specs(items, budget=SPEC_MAX_CHARS, max_items=SPEC_MAX_LINES):
    """Make a spec list fit without ever cutting an item in half. Shorten the descriptions
    first so every item still appears, then keep the names only, and only then drop items and
    say how many are left."""
    items = [x for x in items or [] if x]
    if not items:
        return []
    if sum(len(x) for x in items) <= budget and len(items) <= max_items:
        return items
    trimmed = []
    for x in items:
        parts = re.split(r"\s*[:：]\s*", x, 1)
        if len(parts) == 2 and 3 <= len(parts[0]) <= 60:
            room = budget // max(1, min(len(items), max_items)) - len(parts[0]) - 2
            if room >= 15:
                trimmed.append(f"{parts[0]}: {parts[1][:room].rstrip(' ،.')}…")
            else:
                trimmed.append(parts[0])
            continue
        trimmed.append(x)
    if sum(len(x) for x in trimmed) <= budget and len(trimmed) <= max_items:
        return trimmed
    short = []
    for x in items:
        head = re.split(r"\s*[:：]\s*", x, 1)[0].strip()
        short.append(head if 3 <= len(head) <= 60 else x)
    if sum(len(x) for x in short) <= budget and len(short) <= max_items:
        return short
    keep, total = [], 0
    limit = max(1, max_items - 1)          # one line is kept for the "how many are left" note
    for x in short:
        if len(keep) >= limit or total + len(x) > budget - 40:
            break
        keep.append(x)
        total += len(x)
    left = len(short) - len(keep)
    if left > 0:
        keep.append(f"و{left} عناصر تانية في المجموعة")
    return keep


def _pair_specs(items):
    """A product name alone on one line followed by its description on the next is one spec,
    not two: the pair is joined so the list never separates a name from what it describes."""
    out, i = [], 0
    while i < len(items):
        cur = items[i]
        nxt = items[i + 1] if i + 1 < len(items) else ""
        if nxt and len(cur) <= 45 and len(nxt) > len(cur) + 15 and not cur.endswith((".", "،")):
            out.append(f"{cur}: {nxt}")
            i += 2
        else:
            out.append(cur)
            i += 1
    return out


def read_specs(lines, title, price=None, list_price=None):
    """The description of the source post, in its own order and wording. Links, @channels,
    calls to follow the source channel and claims about seller, shipping or coupons are left
    out, and so are lines that only repeat the price we already show."""
    shown = {x for x in (price, list_price) if x}
    out, name = [], _norm(title or "")
    for raw in lines or []:
        line = URL_RE.sub(" ", raw or "")
        line = re.sub(r"#\S+", " ", line)
        line = _unstyle(re.sub(r"\s+", " ", line).strip(" -–|:*·\u200f\u200e"))
        if len(line) < 3 or BAD_TITLE_RE.match(EMOJI_RE.sub("", line)):
            continue
        n = _norm(line)
        if name and (n == name or EMOJI_RE.sub("", n).strip() == name):
            continue                                     # the product name itself
        if SPEC_DROP_RE.search(line) or SPEC_HEADER_RE.match(EMOJI_RE.sub("", line).strip()):
            continue
        if shown and re.search(CUR, n) and any(
                v in {_num(m) for m in re.findall(NUM, n)} for v in shown):
            continue                                     # a price we print ourselves
        if len(line) > 170:
            line = line[:170].rsplit(" ", 1)[0] + "…"
        # a word left over from a link's own text ("موجودة", "موقعها") is not a spec
        if len(line.split()) < 2 and not re.search(r"\d", line):
            continue
        if len(line) < 45 and re.search(r"\s(?:على|علي|في|من|إلى|الى|عن|مع)$", line):
            continue                                     # "مواصفات الموبايل بالكامل على"
        if line in out:
            continue
        out.append(line)
    return _fit_specs(_pair_specs(out))


def parse_posts(html):
    """[{pid, time, text, lines, urls, photo}] for every post on a t.me/s/<channel> page."""
    by_pid = {pid: (urls, text, lines) for pid, urls, text, lines in
              [(i[0], i[1], i[2], i[3] if len(i) > 3 else i[2]) for i in leads.parse_channel(html, 100)]}
    out = []
    soup = BeautifulSoup(html or "", "html.parser")
    for msg in soup.select(".tgme_widget_message"):
        pid = msg.get("data-post")
        if not pid or pid not in by_pid:
            continue
        urls, text, lines = by_pid[pid]
        if isinstance(lines, str):
            lines = [x for x in lines.split("\n") if x.strip()]
        photo = ""
        wrap = msg.select_one(".tgme_widget_message_photo_wrap")
        if wrap:
            m = re.search(r"url\(['\"]?([^'\")]+)", wrap.get("style") or "")
            photo = m.group(1) if m else ""
        t = 0.0
        tag = msg.select_one(".tgme_widget_message_date time")
        if tag is not None and tag.get("datetime"):
            try:
                t = datetime.fromisoformat(tag["datetime"].replace("Z", "+00:00")).timestamp()
            except ValueError:
                t = 0.0
        out.append({"pid": pid, "time": t, "text": text, "lines": lines, "urls": urls,
                    "photo": photo})
    return out


def post_asins(urls, resolver=None):
    """-> (asins, reasons). Only Amazon and approved short links are looked at."""
    resolver = resolver or leads.resolve_product
    asins, reasons = [], set()
    for u in urls:
        if leads.url_kind(u) is None:
            reasons.add("not_amazon")
            continue
        asin, reason = resolver(u)
        if asin:
            if asin not in asins:
                asins.append(asin)
        else:
            reasons.add(reason or "skip_category")
    return asins, reasons


# Owner-approved crop (Dec 15 2026) for the screenshot-style sources: their corner
# badge sits inside the left 20% and the bottom 15%, and the product is centre/right.
DIRECT_CROP_DEFAULTS = {"direct_crop_channels": ["Deals3alMashy", "Mego_Reviews", "AmazonEgyptOffers"],
                        "direct_crop_left": 0.25, "direct_crop_bottom": 0.12, "direct_crop_top": 0.04}
IMAGE_HOSTS = ("ws-eu.amazon-adsystem.com", "ws-na.amazon-adsystem.com")


def amazon_image(sc, asin, s):
    """The product picture from Amazon's affiliate image service, by ASIN. It is not the
    product page, so it has no robot check. Another channel's picture (with its own logo
    on it) is never used. A placeholder (smaller than 150 px) counts as no picture."""
    tag = s.get("affiliate_tag") or ""
    for host in IMAGE_HOSTS:
        url = (f"https://{host}/widgets/q?_encoding=UTF8&ASIN={asin}&Format=_SL600_"
               f"&ID=AsinImage&MarketPlace=EG&ServiceVersion=20070822&WS=1&tag={tag}")
        try:
            img = sc.download_image(url)
        except Exception as e:                      # a failing image must never stop a post
            print(f"[direct] image {host}: {e}")
            img = None
        if img is not None and min(img.size) >= 150:
            return img
    return None


def _card(sc, img, disc, price, list_price, s):
    """Card with Amazon's picture, or with our logo when there is none."""
    try:
        return sc.make_card(img, disc, price, list_price, s.get("channel_handle", ""), s)
    except Exception as e:
        print(f"[direct] card failed: {e}")
        return None


def source_image(sc, url, s):
    """The picture the source post itself carries (owner, Dec 15 2026: it is the first
    choice for the card; our logo stays the last resort). Downloaded once from the
    public preview URL, so it costs one request to Telegram and nothing to Amazon.
    Returns None when the post has no picture or it cannot be fetched."""
    if not url:
        return None
    try:
        img = sc.download_image(url)
    except Exception as e:                      # a failing image must never stop a post
        print(f"[direct] source image failed: {str(e)[:90]}")
        img = None
    if img is not None and min(img.size) >= 150:
        return img
    return None


def looks_like_page_screenshot(img):
    """True only for a wide, mostly-white Amazon page screenshot (owner, Dec 15 2026).

    The crop is safe only on the screenshot-style sources. A real photo of a
    product (card 2750, Dec 15 2026: the Camellion pack on Mego_Reviews) is square
    or portrait, fills the frame, and has no flat white in it; trimming it cut the
    brand off. So a picture is treated as a page screenshot only when it is wider
    than it is tall, at least 45% of it is near-white, and at least 15% is flat
    pure white (a photo, even on a light background, has almost none)."""
    w, h = img.size
    if w <= h:
        return False
    small = img.convert("RGB").resize((200, max(1, int(200 * h / w))))
    data = small.tobytes()
    n = len(data) // 3
    white = sum(1 for i in range(0, len(data), 3) if min(data[i], data[i + 1], data[i + 2]) >= 235) / n
    flat = sum(1 for i in range(0, len(data), 3) if data[i] == 255 and data[i + 1] == 255 and data[i + 2] == 255) / n
    return white >= 0.45 and flat >= 0.15


def crop_for_channel(sc, img, channel, s):
    """Trim the source channel's corner badge (owner, Dec 15 2026).

    The screenshot-style sources put their logo in the bottom-left corner of an
    Amazon page screenshot, and the product sits centre/right. Cutting 25% off the
    left, 12% off the bottom and 4% off the top removes the badge and keeps the
    whole product. Only the channels named in direct_crop_channels are trimmed:
    a collage source (EgyDiscounts) would lose its first product instead."""
    raw = (s["direct_crop_channels"] if "direct_crop_channels" in s
           else DIRECT_CROP_DEFAULTS["direct_crop_channels"])
    chans = {str(c).lstrip("@").lower() for c in (raw or [])}
    if not chans or str(channel or "").lower() not in chans:
        return img
    if not looks_like_page_screenshot(img):
        print(f"[direct] crop skipped for {channel}: picture is not a page screenshot")
        return img
    left = float(s.get("direct_crop_left", DIRECT_CROP_DEFAULTS["direct_crop_left"]))
    bottom = float(s.get("direct_crop_bottom", DIRECT_CROP_DEFAULTS["direct_crop_bottom"]))
    top = float(s.get("direct_crop_top", DIRECT_CROP_DEFAULTS["direct_crop_top"]))
    w, h = img.size
    box = (int(w * left), int(h * top), w, int(h * (1 - bottom)))
    if box[2] - box[0] < 200 or box[3] - box[1] < 120:
        print(f"[direct] crop skipped for {channel}: {w}x{h} is too small")
        return img
    return img.crop(box)


HEADS_PLAIN = ["💰 <b>عرض النهاردة</b>", "🛒 <b>عرض جديد</b>", "👀 <b>لقطة النهاردة</b>"]
HEADS_SMALL = ["💰 <b>عرض حلو</b>", "🛒 <b>سعر كويس</b>", "👌 <b>عرض يستاهل نظرة</b>"]
NOTES = ["⏱️ السعر زي ما نزل في القناة وممكن يتغير في أي لحظة",
         "⏱️ السعر ممكن يتغير في أي لحظة، اتأكد منه عند الشراء",
         "⏱️ السعر زي ما اتنشر، وممكن يتغير قبل ما تطلب"]


def _pick(options, key):
    """Stable choice per product, so a repost of the same product reads the same."""
    n = sum(ord(ch) for ch in str(key)) if key else 0
    return options[n % len(options)]


def caption_for(sc, s, title, price, list_price, specs=None, ref_text=None, condition=None):
    t = html_escape(sc.fit_title(clean_title(title)), quote=False)
    if price is None:
        head, price_lines = _pick(HEADS_PLAIN, title), []
    elif list_price:
        discount = (1 - price / list_price) * 100
        head = sc.headline(discount, s) if discount >= 10 else _pick(HEADS_SMALL, title)
        price_lines = [
            f"❌ كان: <s>{sc._money(list_price)} جنيه</s>",
            f"✅ بقى: <b>{sc._money(price)} جنيه</b>",
            f"📉 خصم <b>{discount:.0f}%</b>",
        ]
    else:
        line = f"✅ السعر: <b>{sc._money(price)} جنيه</b>"
        if condition:
            line += f" ({html_escape(condition, quote=False)})"
        head, price_lines = _pick(HEADS_PLAIN, title), [line]
    if ref_text and price is not None:
        price_lines = [*price_lines,
                       f"💵 السعر الرسمي على الموقع: <b>{html_escape(ref_text, quote=False)}</b>"]
    lines = [head, "", f"🛍 <b>{t}</b>", "", *price_lines]
    if specs:
        lines += [""] + [html_escape(x, quote=False) for x in specs]
    lines += ["", _pick(NOTES, title)]
    disc = sc.disclosure_text(s)
    if sc.affiliate_on(s) and disc:
        lines += ["", html_escape(disc, quote=False)]
    if s.get("channel_footer"):
        lines += ["", html_escape(s["channel_footer"], quote=False)]
    text = "\n".join(lines)
    if specs and len(text) > 980:                     # Telegram caps a photo caption at 1024
        used = sum(len(x) + 2 for x in specs)
        room = max(120, 980 - (len(text) - used))     # what is left for the list itself
        best = text
        for cand in (_fit_specs(specs, budget=room, max_items=12),
                     _fit_specs(specs, budget=max(120, room // 2), max_items=12),
                     _fit_specs(specs, budget=120, max_items=12),
                     specs[:-1] if len(specs) > 1 else None):
            if cand == specs:
                continue
            best = caption_for(sc, s, title, price, list_price, cand, ref_text, condition)
            if len(best) <= 980 or not cand:
                return best
        return best
    return text


def facebook_mirror(sc, s, ctx, asin, title, price, list_price, link, caption, card):
    """Offer the post just published on Telegram to the Facebook page. The page's own rules
    (one post per 110 minutes, 09:00-21:00 Cairo, daily cap, token check, dry-run flag) are
    applied by scanner.publish_facebook, so most posts are simply not mirrored."""
    if not s.get("direct_facebook") or "fb_creds" not in ctx:
        return
    try:
        handle = (s.get("channel_handle") or "").lstrip("@")
        text = sc.fbf.mirror_telegram_post(caption, sc.affiliate_on(s), sc.disclosure_text(s))
        text += f"\n\n🔗 رابط الشراء: {link}"
        if handle and s.get("facebook_promote_channel", True):
            text += f"\n📢 عروض أكتر على التليجرام: https://t.me/{handle}"
        deal = {"asin": asin, "title": title, "price": price or 0.0, "list_price": list_price,
                "link": link, "image": None, "fb_text": text, "fb_card": card, "cand": {}}
        sc.publish_facebook([deal], ctx)
    except Exception as e:                    # the page must never stop Telegram posting
        print(f"[direct] facebook mirror failed (Telegram unaffected): {str(e)[:120]}")


def _fetch(ch):
    r = requests.get(f"https://t.me/s/{ch}", headers=leads.UA, timeout=20)
    if r.status_code != 200:
        print(f"[direct] {ch}: HTTP {r.status_code}")
        return []
    return parse_posts(r.text)


def run(sc, s, seen, ctx, fetch=None, resolver=None, sleep=time.sleep):
    """Read the lead channels once and publish what is new. Never raises a post's
    failure into the run: one bad post is logged and skipped."""
    fetch = fetch or _fetch
    tz = ctx["tz"]
    book = seen.setdefault("leads", {"posts": {}, "asins": {}})
    book.setdefault("posts", {})
    quiet_held = book.setdefault("quiet_seen", {})    # posts first seen during quiet hours
    for stale in [k for k, t in quiet_held.items() if time.time() - t > 24 * 3600]:
        quiet_held.pop(stale, None)                   # a day is long enough to wait
    chans = list(dict.fromkeys(c for c in map(sc._norm_chan, s.get("lead_channels", [])) if c))
    max_age = float(s.get("direct_max_age_minutes", 90)) * 60
    per_run = int(s.get("direct_max_per_run", s.get("telegram_per_run", 10)))
    now = time.time()
    if "channel_asins" not in ctx:
        ctx["channel_asins"] = sc.channel_recent_asins(
            s.get("channel_preview") or s.get("channel_handle") or "Offerhunter2026",
            s.get("repost_hard_days", 2))
    posted_run, failures, published = set(), 0, 0
    print(f"[direct] channels={chans} max_age={max_age / 60:.0f}min per_run={per_run}")
    for ch in chans:
        try:
            posts = fetch(ch)
        except Exception as e:
            print(f"[direct] {ch}: {e}")
            continue
        new = [p for p in posts if p["pid"] not in book["posts"]]
        print(f"[direct] {ch}: {len(posts)} posts read, {len(new)} new")
        sc.bump(ctx, f"lead_read.{ch}", len(posts))
        sc.bump(ctx, f"lead_new.{ch}", len(new))
        for p in sorted(new, key=lambda x: x["time"]):
            pid = p["pid"]
            book["posts"][pid] = now          # read once, whatever happens next
            if p["time"] and now - p["time"] > max_age and pid not in quiet_held:
                sc.bump(ctx, "direct_skip_old")
                continue
            if pid in quiet_held and now - quiet_held[pid] > 12 * 3600:
                quiet_held.pop(pid, None)             # too old to be worth posting now
                sc.bump(ctx, "direct_skip_old")
                continue
            asins, reasons = post_asins(p["urls"], resolver)
            if not asins:
                sc.bump(ctx, "direct_skip_no_product")
                print(f"[direct] {pid}: no product link ({', '.join(sorted(reasons)) or 'none'})")
                continue
            if len(asins) > 1:
                sc.bump(ctx, "skip_multi")
                print(f"[direct] {pid}: {len(asins)} products -> dropped (single product only)")
                continue
            asin = asins[0]
            title = read_title(p["lines"])
            if not title:
                sc.bump(ctx, "direct_skip_no_title")
                print(f"[direct] {pid}: {asin} has no readable name -> skipped")
                continue
            price, list_price, condition = read_price(p["text"])
            if condition:
                if str(s.get("direct_conditional_price", "skip")).lower() != "show":
                    # the post's price is not the price the buyer pays: no caption can
                    # print it without the coupon/card/quantity it needs, and none of
                    # that is checked here (owner, Dec 17 2026)
                    sc.bump(ctx, "direct_skip_conditional_price")
                    print(f"[direct] {pid}: {price:g} is conditional ({condition}) -> not posted")
                    continue
                list_price = None      # a conditional price has no plain "was" price
            if failures >= 3:
                book["posts"].pop(pid, None)   # not tried: it is read again next run
                continue
            if published >= per_run:
                book["posts"].pop(pid, None)
                sc.bump(ctx, "direct_deferred_run_cap")
                continue
            now_l = datetime.now(tz)
            if (weekly.in_quiet_hours(now_l, s.get("quiet_hours"))
                    or ctx["base_tg"] + ctx["tg_added"] >= s["max_alerts_per_day"]):
                if weekly.in_quiet_hours(now_l, s.get("quiet_hours")):
                    # the sources are asleep too: keep it and publish it when the channel
                    # wakes, instead of letting it go stale overnight (owner, Dec 18 2026)
                    quiet_held.setdefault(pid, now)
                    sc.bump(ctx, "direct_held_for_morning")
                book["posts"].pop(pid, None)
                sc.bump(ctx, "direct_deferred_quiet_or_cap")
                continue
            prev = (seen.get("asins") or {}).get(asin)
            ref_price = price if price is not None else (prev or {}).get("price")
            held = bool(prev) and sc.repost_blocked(prev.get("price"), prev.get("t"),
                                                    ref_price or 0, s)
            # same rule as publish_telegram: the channel itself is the second memory
            on_channel = asin in (ctx.get("channel_asins") or {}) and (not prev or held)
            if asin in posted_run or held or on_channel:
                sc.bump(ctx, "skip_on_channel")
                print(f"[direct] {asin}: already on the channel inside the repost window")
                continue
            link = sc.product_link(asin, s)
            caption = caption_for(sc, s, title, price, list_price,
                                  read_specs(p["lines"], title, price, list_price) if s.get("direct_specs", True) else None,
                                  read_reference(p["text"]), condition)
            card = None
            text_only = pid.split("/")[0].lower() in {
                str(c).lstrip("@").lower() for c in (s.get("direct_text_only_channels") or [])}
            if price is not None and not sc.DRY_RUN and not text_only:
                disc = ((1 - price / list_price) * 100) if list_price else 0
                # the source post's own picture first (owner, Dec 15 2026), then Amazon's
                # picture by ASIN, and our logo only when neither has one
                img = source_image(sc, p.get("photo"), s)
                if img is not None:
                    img = crop_for_channel(sc, img, ch, s)
                    sc.bump(ctx, "direct_image_source")
                else:
                    img = amazon_image(sc, asin, s)
                    sc.bump(ctx, "direct_image_ok" if img is not None else "direct_image_none")
                card = _card(sc, img, disc, price, list_price, s)
            mode = sc.send_deal(caption, None, card, link, s.get("channel_handle", ""))
            print(f"[post][telegram] {asin} mode={mode} | {title[:60]} | {pid}")
            if sc.DRY_RUN:
                ctx["posted_new"]["telegram"][asin] = weekly._iso(now_l)
                ctx["tg_added"] += 1
                posted_run.add(asin)
                published += 1
                continue
            if mode in ("failed", "none"):
                failures += 1
                book["posts"].pop(pid, None)   # nothing went out: try again next run
                continue
            posted_run.add(asin)
            quiet_held.pop(pid, None)
            # a post without a price still needs a number here: repost_blocked ignores a 0
            seen["asins"][asin] = {"price": price if price is not None else 1.0,
                                   "t": time.time()}
            sc.save_seen(seen)                 # remember at once, even if the run dies later
            sc.bump(ctx, f"lead_published.{pid.split('/')[0]}")
            ctx["posted_new"]["telegram"][asin] = weekly._iso(now_l)
            ctx["tg_added"] += 1
            published += 1
            print(f"[direct] {pid}: published #{sc.LAST_SENT.get('message_id')}")
            facebook_mirror(sc, s, ctx, asin, title, price, list_price, link, caption, card)
            lo, hi = s.get("direct_delay_between_posts") or s.get("delay_between_posts", [15, 15])
            sleep(random.uniform(lo, hi))
    print(f"[direct] published {published} posts this run")
    return published
