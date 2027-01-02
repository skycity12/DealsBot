"""Direct mode for the lead channels (owner, Dec 14 2026; reworked Dec 21 2026).

Every new post of the lead channels that names an amazon.eg product — or one grouped
collection/search link — goes out on our channel, without opening a single Amazon page:

  * the ASIN comes from the post's own link (short links are followed only across the
    approved redirect hosts, see leads.resolve_product);
  * the link on our post is built from that ASIN with our own affiliate tag, so the
    source channel's tag never reaches our readers;
  * title, price and "was" price are read from the post's text, the picture is
    a real product image (source picture, or Amazon's own image by ASIN);
    a post with no product picture after every fetch attempt is held and
    retried on later runs, never published with our logo card (owner,
    Jan 2 2027, post 5133), and the post is laid out with our template;
  * nothing about the seller or the shipping is claimed, because nothing was checked.

No Amazon request means no robot-check page. The cost is that the price is the source
channel's word, not the page's: the caption says so ("السعر زي ما نزل في القناة").

`run(sc, s, seen, ctx)` is called from scanner.main with the scanner module as `sc`,
so this file needs no import of scanner (which would load it a second time).
"""
import hashlib
import math
import random
import unicodedata
import re
import time
from urllib.parse import parse_qsl, urlencode, urlparse, urlunparse
from datetime import datetime, timezone
from html import escape as html_escape

import requests
from bs4 import BeautifulSoup

import leads
import weekly

_AR_DIGITS = str.maketrans("٠١٢٣٤٥٦٧٨٩٫٬،", "0123456789.,,")
# a comma followed by digits is part of the number: "12,50" (decimal comma) and
# "1,250" (thousands) are told apart in _num; a comma with no digit after it is not
NUM = r"([0-9](?:[0-9]|,(?=[0-9]))*(?:\.[0-9]+)?)"
CUR = r"(?:جنيه|جنية|ج\.م|ج\.?\s*م|EGP|LE|L\.E|ج(?![\u0600-\u06FF]))"
_UNIT_AFTER = r"(?!\s*(?:لتر|كجم|كيلو|جم|جرام|قطعة|قطع|سم|ملم|مل|بوصة|شهر|شهور|سنة|سنه|رام|جيجا|واط|وات|%|٪))"
PRICE_RES = (
    # "السعر الحالي/الآن 700" — but never "السعر قبل الخصم 1000" (قبل blocks the match
    # here, and the was-price span check in read_price excludes it everywhere else)
    re.compile(r"(?:السعر|سعره|سعرها|بسعر|سعر)\s*(?:الحالي|الان|الآن|اليوم|بعد\s+الخصم)?\s*[:：]?\s*(?:بـ|ب)?\s*" + NUM + _UNIT_AFTER, re.I),
    re.compile(r"(?:بعد\s+(?:الخصم|التخفيض))\s*[:：]?\s*(?:بـ|ب)?\s*" + NUM + _UNIT_AFTER, re.I),
    # "بقى بـ700" / "دلوقتي 700 جنيه" / "الآن بـ700 بس"
    re.compile(r"(?:بقى|بقي|بقا|الآن|دلوقتي|دلوقت)\s*[:：]?\s*(?:بـ|ب)?\s*" + NUM +
               r"(?:\s*" + CUR + r"|\s*(?:بس|فقط)(?![\u0600-\u06FF])|" + _UNIT_AFTER + r")", re.I),
    # a floor or an installment is still the stated price, with its condition attached
    re.compile(r"(?:يبدأ\s+من|تبدأ\s+من|ابتداءً\s+من|ابتداء\s+من|من\s+أول)\s*[:：]?\s*(?:بـ|ب)?\s*" + NUM + _UNIT_AFTER, re.I),
    re.compile(r"(?:تقسيط|القسط\s+الشهري|قسط\s+شهري|القسط)\s*[:：]?\s*(?:بـ|ب)?\s*" + NUM + _UNIT_AFTER, re.I),
    re.compile(r"(?:بـ|ب)\s*" + NUM + r"\s*" + CUR, re.I),      # "بـ 3,653ج"
    re.compile(NUM + r"\s*" + CUR, re.I),
    re.compile(r"(?:بـ|ب)\s*" + NUM + r"\s*(?:بس|فقط)(?![\u0600-\u06FF])", re.I),   # "ب 240 بس"
    re.compile(r"(?:بـ|ب)\s*" + NUM + r"[ \t]*$", re.I | re.M),                       # "بـ119" alone on a line
    # last resort: "ب119" with no currency at all, unless the number counts something
    re.compile(r"(?:بـ|ب)\s*" + NUM + _UNIT_AFTER, re.I),
)
# the "was" price: كان/بدلاً من/قبل الخصم govern their number, so that number is the
# list price and never the current one ("كان بـ1000 وبقى بـ700" -> 700, was 1000)
LIST_RES = (
    re.compile(r"(?:بدلاً\s*من|بدلا\s*من|بدلاً|بدلا|بدل|قبل\s+الخصم|قبل\s+التخفيض|"
               r"السعر\s+قبل(?:\s+الخصم)?|سعر\s+قبل(?:\s+الخصم)?|"
               r"السعر\s+الأصلي|السعر\s+الاصلي|سعره\s+الأصلي|سعرها\s+الأصلي)"
               r"\s*[:：]?\s*(?:بـ|ب)?\s*" + NUM, re.I),
    re.compile(r"كان(?:ت)?\s+(?:سعره|سعرها|السعر|سعر)\s*[:：]?\s*(?:بـ|ب)?\s*" + NUM, re.I),
    re.compile(r"كان(?:ت)?\s*(?:بـ|ب)\s*" + NUM, re.I),
    re.compile(r"كان(?:ت)?\s+" + NUM + r"\s*" + CUR, re.I),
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
# an installment or a starting-from floor is a condition on the price, not the
# plain price: "بـ500 شهرياً", "تقسيط 500", "يبدأ من 500 جنيه"
_INSTALLMENT_BEFORE = re.compile(
    r"(?:تقسيط|القسط\s+الشهري|قسط\s+شهري|القسط|شهرياً|شهريا|شهري)\s*[:：]?\s*(?:بـ|ب)?\s*$")
_INSTALLMENT_AFTER = re.compile(
    r"^\s*[-–—:،,|]?\s*(?:جنيه|جنية|ج\.م|ج)?\s*"
    r"(?:شهرياً|شهريا|شهري|في\s+الشهر|كل\s+شهر|تقسيط|بالأقساط|بالاقساط|"
    r"على\s+(?P<months>[0-9]+)\s*(?:شهر|شهور|أقساط|اقساط|قسط))")
_STARTING_BEFORE = re.compile(
    r"(?:يبدأ\s+من|تبدأ\s+من|ابتداءً\s+من|ابتداء\s+من|من\s+أول)\s*[:：]?\s*(?:بـ|ب)?\s*$")
EMOJI_RE = re.compile(
    "[\U0001F000-\U0001FAFF☀-➿⬀-⯿️‍‎‏←-⇿"
    "■-◿•✅❌]+")
URL_RE = re.compile(r"https?://\S+|www\.\S+|"
                    r"(?:amzn\.to|amzn\.eu|amzn\.com|amzn\.asia|a\.co|link\.amazon|"
                    r"amazon\.eg|3rrood\.com|amzlinks\.in|amzon\.my)/\S+|t\.me/\S+|@\w+", re.I)
SKIP_LINE_RE = re.compile(
    r"^(?:السعر|بسعر|سعر|بدلا|بدلاً|كان|قبل\s+الخصم|يبدأ\s+من|تبدأ\s+من|تقسيط|القسط|"
    r"خصم|وفر|وفّر|اشتري|اشترى|لينك|رابط|للشراء|الرابط|"
    r"شحن|البائع|الكود|كوبون|اشترك|تابع|انضم|قناة|اطلب|اطلبوا|احجز|اشتر|من هنا)", re.I)
BAD_TITLE_RE = re.compile(r"^[\d\s.,%:\-–|/+]+$")
# where a name stops and the price phrase starts: "... موديل 2498 بـ 3,653ج (بدلا من ..."
TITLE_CUT_RE = re.compile(
    r"\s*(?:[\(\[]\s*(?:بدلا|بدلاً|بدل|كان|السعر|سعر|بسعر)(?![\u0600-\u06FF])|"
    r"(?<![\u0600-\u06FF])(?:بسعر|السعر|سعره|سعر|بدلا من|بدلاً من|بدل|كان|الآن|دلوقتي|"
    r"يبدأ من|تبدأ من|تقسيط|القسط الشهري|قبل الخصم)"
    r"(?![\u0600-\u06FF])|(?<![\u0600-\u06FF])(?:بـ|ب)\s*[0-9])")


def _norm(text):
    return (text or "").translate(_AR_DIGITS)


def _num(raw):
    """A stated number as a float. A comma before exactly three digits groups
    thousands ("1,250" -> 1250, "1,250,000" -> 1250000); a comma before one or
    two final digits is a decimal comma ("12,50" -> 12.5, never 1250)."""
    try:
        s = str(raw).strip().replace(" ", "")
        if "," in s and "." in s:
            if s.rfind(",") > s.rfind("."):        # "1.250,50": dot groups, comma decimals
                s = s.replace(".", "").replace(",", ".")
            else:                                  # "1,250.50"
                s = s.replace(",", "")
        elif "," in s:
            head, _, tail = s.rpartition(",")
            if len(tail) in (1, 2) and head.replace(",", "").isdigit():
                s = head.replace(",", "") + "." + tail
            else:
                s = s.replace(",", "")
        return float(s)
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
    is a discount, a saving or a spend threshold is skipped, never printed as the price,
    and a number governed by كان/بدلاً من/قبل الخصم is the "was" price, never the
    current one ("كان بـ1000 وبقى بـ700" -> 700, was 1000). A condition the post
    attaches to the price (a coupon, a card, a quantity, an installment شهري/تقسيط,
    a starting-from يبدأ من floor) comes back with it, so the caller can print it.
    A price the text does not state is None, never a guess; a "was" price below the
    price is dropped. A text stating only a "was" price returns (None, was, None)."""
    # the channels stretch words ("بــــ 240"); the marks are dropped but the line breaks stay
    t = re.sub("[" + _STRETCH + "]", "", _norm(text))
    was = []                                    # (value, number_start, number_end)
    for rx in LIST_RES:
        for m in rx.finditer(t):
            v = _num(m.group(1))
            if v and v > 0:
                was.append((v, m.start(1), m.end(1)))
    was.sort(key=lambda x: x[1])
    price = condition = None
    for rx in PRICE_RES:
        for m in rx.finditer(t):
            value = _num(m.group(1))
            if not value or value <= 0:
                continue
            if any(m.start(1) < end and start < m.end(1) for _, start, end in was):
                continue                        # كان/بدلاً/قبل الخصم number: not current
            before = t[max(0, m.start(1) - 32):m.start(1)]
            tail = _CUR_RE.sub("", t[m.end():m.end() + 64], count=1)
            if (_NOT_A_PRICE_BEFORE.search(before)
                    and not re.search(r"(?:بعد|قبل)\s+(?:الخصم|التخفيض)\s*[:：]?\s*(?:بـ|ب)?\s*$", before)) \
                    or _NOT_A_PRICE_AFTER.search(tail):
                continue
            price = value
            conds = []
            hit = _CONDITION_AFTER.match(EMOJI_RE.sub(" ", tail))
            if hit:
                conds.append(_clean_condition(hit.group("cond")))
            else:
                hit = _CONDITION_BEFORE.search(before)
                if hit:
                    conds.append(_clean_condition(hit.group(0)))
            if _STARTING_BEFORE.search(before):
                conds.append("يبدأ من")
            inst_after = _INSTALLMENT_AFTER.match(EMOJI_RE.sub(" ", tail))
            if _INSTALLMENT_BEFORE.search(before) or inst_after:
                if inst_after and inst_after.group("months"):
                    conds.append(f"تقسيط على {inst_after.group('months')} شهر")
                elif "شهري" in before or (inst_after and "شهر" in inst_after.group(0)):
                    conds.append("تقسيط شهري")
                else:
                    conds.append("تقسيط")
            condition = "، ".join(dict.fromkeys(c for c in conds if c)) or None
            break
        if price is not None:
            break
    list_price = was[0][0] if was else None
    if price is None:
        return None, list_price, None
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


_LIST_NUMBERING_RE = re.compile(r"^\s*\d{1,2}\s*[.)\-–]\s+")
_TRAILING_ELLIPSIS_RE = re.compile(r"(?:\.{2,}|…)\s*$")


def clean_title(t):
    """Drop the source channel's own branding and calls to action from a product name, so
    the post reads in our voice. Falls back to the original when nothing is left.
    Also strips leaked list numbering («2. هيرو بيبي…», posts 3732/3761 Dec 24 2026)
    and a trailing ellipsis on an otherwise complete name (posts 3716/3736/3744)."""
    c = BRAND_RE.sub(" ", t or "")
    c = _LIST_NUMBERING_RE.sub("", c.strip())
    c = _TRAILING_ELLIPSIS_RE.sub("", c)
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
        if re.search(r"(?:موديل|model)\s*$", line, re.I):
            for nxt_line in clean[i + 1:i + 3]:
                if re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9\-]{2,}", nxt_line):
                    line = f"{line} {nxt_line}"   # "… موديل" + "OK-1078" is one name
                    break
        return clean_title(line)[:200]
    return ""


SPEC_DROP_RE = re.compile(
    r"للدعم\s+والاستفسارات|جميع\s+كوبونات\s+الخصم|كل\s+كوبونات\s+الخصم|"
    r"^باقي\s+(?:عروض|منتجات)\b|صفحة\s+العروض\s+اليومية|"
    # Dec 24 2026 remnants in spec lines (posts 3727/3728/3729/3741):
    # collection marketing, «جمعتلكم», restock of another product, half-price shout
    r"^(?:خصومات|تخفيضات|عروض)\s+(?:كويسة|كويسه|ممتازة|ممتازه|جيدة|جيده|حلوة|حلوه|قوية|قويه|كبيرة|كبيره)?\s*(?:جدا|جداً)?\s*(?:على|علي|لمنتجات|لمنتج)\b|"
    r"^جمعتلكم\b|^اتوفر\s+تاني\b|^توفر\s+تاني\b|"
    # Jan 2 2027 audit (posts 5074/5082/5090/5093/5124/5131/5132): category
    # banners and source patter that leaked into spec lines
    r"^(?:خصومات|تخفيضات)\b|بخصومات\b|^بسعر\s+(?:ممتاز|كويس|حلو|رائع)\s*$|"
    r"^اتوفر\s+كمية\b|^توفر\s+كمية\b|^نفس\s+(?:الأوفر|الاوفر|العرض|السعر)\s+متوفر\b|"
    r"موصلش\s+الأصلي|موصلش\s+الاصلي|كلم\s+خدمة\s+العملاء\s+وهترجع|"
    r"https?://?\S*(?:…|\.\.\.)|"
    r"اشترك|اشتركوا|تابع|انضم|شارك(?:وا)?\s+القناة|قناتنا|جروب|"
    r"لينك|رابط|للشراء|اطلب|احجز|الحق|سارع|"
    r"شحن|توصيل|بائع|البائع|يباع|مبيعات|مخزون|تقييم|مراجعة|ريفيو|"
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
        if (nxt and len(cur) <= 45 and len(nxt) > len(cur) + 15
                and not cur.endswith((".", "،"))
                and not re.search(r"السعر|بدلا|بدلاً|جنيه|ج\b", _norm(cur))):
            out.append(f"{cur}: {nxt}")
            i += 2
        else:
            out.append(cur)
            i += 1
    return out


_COUPON_CODE_RE = re.compile(
    r"(?:كود|كوبون|coupon|promo(?:\s*code)?)[^\n]{0,24}?\b(?=[A-Za-z0-9]*[A-Za-z])[A-Za-z0-9]{3,}\b",
    re.I)
_DISCOUNT_LINE_RE = re.compile(
    r"^(?:خصم|تخفيض|وفر|وفرت|وفروا|توفير|هتوفر|بتوفر)\b[^\n]*\d"
    r"|(?:خصم|تخفيض)\s*(?:إضافي|اضافي|إضافية)?\s*\d+(?:[.,]\d+)?\s*(?:%|٪|جنيه|جنية|ج\b)"
    r"|\d+(?:[.,]\d+)?\s*(?:%|٪)\s*(?:خصم|تخفيض)"
    r"|(?:وفر|وفرت|توفير|هتوفر|بتوفر)\s*(?:بـ|ب)?\s*\d")
_SPEND_PROMO_RE = re.compile(r"(?:عند\s*(?:شراء|الشراء)|لما\s*تشتري|لما\s*تشترى|لو\s*اشتريت)")


def _bare(text):
    """Core text without Arabic diacritics, so وفّرت matches وفرت."""
    return re.sub(r"[\u064b-\u0652\u0640]", "", text or "")


def read_specs(lines, title, price=None, list_price=None, condition=None):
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
        core = EMOJI_RE.sub("", n).strip(" -–|:*·")
        core = TITLE_PREFIX_RE.sub("", core).strip(" -–|:*·")
        # leaked list item from a multi-product source post (3732: «3. عروض
        # ممتازة… على برفيوم Fogg» under another perfume): a numbered spec
        # line is another product or its marketing, never this product's spec
        if _LIST_NUMBERING_RE.match(core):
            continue
        if re.search(r"https?\b|http…|http\.\.\.", core):
            continue                                     # truncated link remnant (3733)
        if name and (core == name or (len(name) >= 12 and name in core)
                     or (len(core) >= 12 and core in name)):
            continue                                     # the product name itself, repeated
        # condition line repeating the price first ("ب 53,240: بالنسبة لمنتجات
        # العربي…", post 3507): keep the condition, drop the repeated price
        line = re.sub(r"^(?:بـ|ب)\s*[\d,]+(?:\.\d+)?\s*(?:جنيه|ج)?\s*[:：]\s*", "", line)
        core = re.sub(r"^(?:بـ|ب)\s*[\d,]+(?:\.\d+)?\s*(?:جنيه|ج)?\s*[:：]\s*", "", core)
        n = _norm(line)
        bare = _bare(core)
        coupon_code = bool(_COUPON_CODE_RE.search(line))
        if not coupon_code and (SPEC_DROP_RE.search(line)
                                or SPEC_HEADER_RE.match(EMOJI_RE.sub("", line).strip())):
            continue
        if not coupon_code and shown and re.search(CUR, n) and any(
                v in {_num(m) for m in re.findall(NUM, n)} for v in shown):
            continue                                     # a price we print ourselves
        # Broken-post fixes (Dec 22 2026, channel posts 3472-3490): the source's
        # own discount/price lines duplicated our computed lines (sometimes with
        # a different %), and other products' price lines leaked into specs. Any
        # source discount/saving line carrying a number goes ("خصم 65% لفترة
        # محدودة", "وفّرت 136 جنيه"); a coupon-code line stays, and so does a
        # spend-threshold promo on a grouped post (no single price speaks for it).
        if not coupon_code and _DISCOUNT_LINE_RE.search(bare) \
                and not (price is None and _SPEND_PROMO_RE.search(bare)):
            continue
        if price is not None and re.search(r"(?:تقسيط|شهرياً|شهريا|شهري|يبدأ\s+من|تبدأ\s+من)", bare) \
                and price in {_num(m) for m in re.findall(NUM, n)}:
            continue                                     # installment/floor price we print
        if condition and _norm(condition) in n:
            continue                                     # condition already in price lines
        if price is not None and "رسمي" not in core and re.match(r"(?:بسعر|السعر|سعر|بقى|بقي|كان|بدلا|بدلاً|بدل)\b", core) and re.search(r"\d", core):
            continue                                     # a price phrase, not a spec
        if price is not None and re.search(r"(?:بسعر|سعر)\s*(?:بـ|ب)?\s*\d", n) \
                and price in {_num(m) for m in re.findall(NUM, n)}:
            continue            # «فيبا نزلت سعر ال2 كيلو بسعر 67» (5103): price repeated
        _tc = re.search(r"(\d+)\s*(?:قطعة|قطع)", _norm(title or ""))
        _sc = re.search(r"(\d+)\s*(?:قطعة|قطع)", n)
        if _tc and _sc and _tc.group(1) != _sc.group(1) and _is_name_like(core):
            continue            # «فوط يومية… 72 قطعة» under a 48-piece title (5112)
        if price is not None and re.search(r"(?:بدلا|بدلاً|بدل)\s*(?:من\s*)?\d", n):
            continue                                     # was-price phrase (maybe another product)
        if price is not None and re.search(r"(?:^|\s)(?:بـ|ب)\s*\d[\d,]*(?:\.\d+)?\s*(?:جنيه|ج\b|[:：]|$)", n) and len(core.split()) >= 3:
            continue                                     # another product's "name ب119" line
        if re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9\-]{2,}", core):
            continue                                     # model code alone on a line
        if price is None and not coupon_code and not _SPEND_PROMO_RE.search(bare) \
                and not _DISCOUNT_LINE_RE.search(bare) \
                and re.search(r"(?:^|\s)(?:بـ|ب)\s*\d[\d,]*(?:\.\d+)?\s*(?:جنيه|ج\b|[:：]|$)", n):
            # grouped post (3506): a per-item price line means a second product
            # leaked in; drop it and the product/model lines right before it
            while out and (re.search(r"موديل", out[-1]) or _is_name_like(out[-1])):
                out.pop()
                break
            continue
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


GROUPED_PATH_RE = re.compile(r"^/(?:s|b|stores|gp/search|gp/goldbox|gp/browse|promotion|deals)(?:/|$)")
_SOURCE_TOKEN_RE = re.compile(r"mego|3lmashi|deals3almashy|egydiscounts|amazonegyptoffer|"
                              r"hot_offer|telegram|offers?_on", re.I)
# grouped links keep ONLY parameters that define the destination; everything else
# (tag/ref/linkCode/ascsubtag/qid/crid/sprefix/pf_rd_*/dib/... and any parameter
# Amazon invents next) is tracking or source attribution and never reaches readers
_GROUPED_ALLOWED = {"k", "rh", "hidden-keywords", "i", "node", "bb", "s", "dc",
                    "page", "low-price", "high-price", "field-keywords",
                    "field-brandtextbin", "field-price", "url", "language",
                    "currency", "dealid", "promoid", "promotionid"}


def _grouped_path(url):
    return re.sub(r"^/-/[a-z]{2}(?:-[a-z]{2})?/", "/",
                  urlparse(leads.normalize_url(url)).path)


def _is_generic_search(url):
    """A plain keyword search (amazon.eg/s?k=شاشة) is not a collection: no ASIN
    list, no filter (rh), no hidden-keywords, no node/deals id defines it, so
    there is no grouped destination to preserve — it must not go out as
    «تشكيلة عروض». A filtered search (rh=..., hidden-keywords, k=A|B|C) is."""
    if _grouped_path(url) not in ("/s", "/gp/search"):
        return False
    if len(leads.asins_in_query(url)) > 1:
        return False
    pairs = parse_qsl(urlparse(leads.normalize_url(url)).query, keep_blank_values=True)
    for k, v in pairs:
        lk = k.lower()
        if lk in ("rh", "node", "dc") and v:
            return False
        if lk == "hidden-keywords" and any(
                x and not _SOURCE_TOKEN_RE.search(x) for x in v.split("|")):
            return False
    return True


def is_grouped_url(url):
    """A collection / deals page (one link, many offers), not one product and
    not a generic keyword search."""
    if not url or leads.url_kind(url) != "amazon":
        return False
    if _is_generic_search(url):
        return False
    return bool(GROUPED_PATH_RE.match(_grouped_path(url))) \
        or len(leads.asins_in_query(url)) > 1


def _clean_grouped_query(pairs):
    """Allowlist-clean a grouped link's query: keep the destination (search words,
    filters, ASIN lists, node/deals ids); drop every other parameter and any
    token that brands the link as a source channel's (k=Mego_Reviews,
    hidden-keywords carrying the channel name). ASIN tokens inside
    hidden-keywords are the collection itself, so they stay."""
    out, hidden_asins = [], []
    for k, v in pairs:
        lk = k.lower()
        if lk not in _GROUPED_ALLOWED:
            continue
        if lk == "hidden-keywords":
            toks = [x for x in v.split("|") if x and not _SOURCE_TOKEN_RE.search(x)]
            hidden_asins = [x for x in toks if re.fullmatch(r"[A-Z0-9]{10}", x)]
            if toks:
                out.append((k, "|".join(toks)))
            continue
        if lk == "k":
            toks = [x for x in re.split(r"[|]", v)
                    if x and not _SOURCE_TOKEN_RE.search(x)]
            toks = [" ".join(w for w in x.split()
                             if not _SOURCE_TOKEN_RE.search(w)) for x in toks]
            toks = [x for x in toks if x]
            if toks:
                out.append((k, "|".join(toks)))
            continue                     # else replaced below by the ASIN list
        if _SOURCE_TOKEN_RE.search(v):
            continue
        if lk == "s" and not re.fullmatch(r"[A-Za-z0-9_-]+", v):
            continue
        if lk in ("page", "node") and not re.fullmatch(r"[0-9,]+", v):
            continue
        out.append((k, v))
    if hidden_asins and not any(k.lower() == "k" for k, _ in out):
        out.insert(0, ("k", "|".join(hidden_asins)))
    return out


def rewrite_grouped_link(url, s):
    """The same grouped destination, with our affiliate tag instead of the source's."""
    u = urlparse(leads.normalize_url(url))
    pairs = _clean_grouped_query(parse_qsl(u.query, keep_blank_values=True))
    if s.get("affiliate_tag") and not s.get("growth_mode"):
        pairs.append(("tag", s["affiliate_tag"]))
    return urlunparse(("https", "www.amazon.eg", u.path, "", urlencode(pairs), ""))


def _product_link(sc, asin, s, url=None):
    """Our buy link for a product. The source/final URL is passed through so
    variant parameters (th/psc) survive when scanner.product_link accepts the
    optional url kwarg; older signatures fall back to the plain ASIN link."""
    try:
        return sc.product_link(asin, s, url=url)
    except TypeError:
        return sc.product_link(asin, s)


def classify_posts(urls, s, resolver=None):
    """-> (deals, reasons). Each deal is {kind: single|grouped, asins, key, link, url}.

    Owner, Dec 21 2026: a post naming several products is split — every product
    gets its own post, caption, card and buy link, deduped per ASIN. The grouped
    «تشكيلة عروض» treatment is only for ONE collection/search/deals link with no
    individual product link. Short links are followed only across approved
    redirect hosts to learn the destination; the Amazon page is never requested."""
    asins, asin_url, grouped_url, reasons = [], {}, None, set()
    for raw_u in urls or []:
        u = leads.normalize_url(raw_u)
        kind = leads.url_kind(u)
        if kind is None:
            reasons.add("not_amazon")
            continue
        final = u if kind == "amazon" else (leads.final_url(u) if resolver is None else None)
        if final and leads.url_kind(final) == "amazon":
            final = leads.normalize_url(final)
            path = re.sub(r"^/-/[a-z]{2}(?:-[a-z]{2})?/", "/", urlparse(final).path)
            asin = leads.asin_from(final) if re.match(
                r"^/(?:[^/]+/)?(?:dp|gp/product|gp/aw/d)/", path) else None
            if asin:
                if asin not in asins:
                    asins.append(asin)
                    # the final Amazon URL, so variant params (th/psc) can be
                    # preserved by product_link; the short link itself cannot
                    asin_url[asin] = final
            elif is_grouped_url(final):
                grouped_url = grouped_url or final
            elif _is_generic_search(final):
                reasons.add("generic_search")
            else:
                reasons.add("skip_category")
            continue
        asin, reason = (resolver or leads.resolve_product)(u)
        if asin:
            if asin not in asins:
                asins.append(asin)
                asin_url[asin] = u
        else:
            reasons.add(reason or "skip_category")
    if asins:
        # individual products win over a grouped link clustered at the end of
        # the same post: each product splits, the collection link is dropped
        return [{"kind": "single", "asins": [a], "key": a, "link": None,
                 "url": asin_url[a]} for a in asins], reasons
    if grouped_url:
        link = rewrite_grouped_link(grouped_url, s)
        key = "grp:" + hashlib.sha1(link.split("&tag=")[0].encode()).hexdigest()[:16]
        return [{"kind": "grouped", "asins": [], "key": key, "link": link,
                 "url": grouped_url}], reasons
    return [], reasons


def classify_post(urls, s, resolver=None):
    """First deal of classify_posts (kept for callers that preview one post)."""
    deals, reasons = classify_posts(urls, s, resolver)
    return (deals[0] if deals else None), reasons


def _line_core(line):
    """A line stripped of links/emoji/stretching, digits normalized, for classifying it."""
    core = URL_RE.sub(" ", line or "")
    core = EMOJI_RE.sub(" ", core)
    core = re.sub(r"#\S+", " ", core)
    return _norm(_unstyle(re.sub(r"\s+", " ", core).strip(" -–|:*•·")))


def _is_link_only(line):
    core = _line_core(line)
    return not core or bool(re.fullmatch(
        r"(?:لينك|رابط|اشتري|اشترى|من هنا|اضغط هنا|تشكيلة عروض|كل العروض|عروض أكتر|"
        r"offer link|buy now|link)", core, re.I))


def _line_has_price(line):
    """A current price stated on this line. A كان/بدلاً من line states only the
    "was" price (read_price returns price None for it), so it never counts as a
    product's price line; a bare size number ("مكرونة بصوص المشروم 158", grams)
    is not a price either."""
    core = _line_core(line)
    if read_price(core)[0] is None:
        return False
    return bool(re.search(CUR, core) or re.search(
        r"(?:بـ|ب|السعر|بسعر|سعر|بقى|بقي|دلوقتي|يبدأ من|تقسيط)\s*[:：]?\s*(?:بـ|ب)?\s*\d", core))


def _is_was_or_discount(line):
    core = _bare(_line_core(line))
    return bool(re.match(r"(?:كان|بدلا|بدلاً|بدل|قبل الخصم|خصم|تخفيض|وفر|وفرت|توفير)\b", core)
                or _DISCOUNT_LINE_RE.search(core))


def _is_name_like(line):
    """A line that can start a product block: a readable name (a name+price line
    counts), not a price/was/discount/coupon/link/call-to-action line."""
    core = _line_core(line)
    if len(core) < 6 or _is_link_only(line) or _is_was_or_discount(line):
        return False
    if SKIP_LINE_RE.match(core) or TITLE_JUNK_RE.match(core) or SPEC_DROP_RE.search(core):
        return False
    if _COUPON_CODE_RE.search(core):
        return False
    cut = TITLE_CUT_RE.search(core)
    name_part = core[:cut.start()].strip() if cut else core
    letters = re.sub(r"[\d\s.,%:\-–|/+]+", "", name_part)
    return len(name_part) >= 6 and len(letters) >= 4


def _segment_score(seg, first=False, expected=0):
    prices = sum(1 for ln in seg if _line_has_price(ln))
    score = 12 if prices == 1 else (0 if prices == 0 else -25 * (prices - 1))
    if _is_name_like(seg[0]):
        score += 8
        if re.search(r"\d", _line_core(seg[0])):
            score += 2                   # a size/model number reads as a product name,
                                         # not as a description line starting a block
    elif _line_has_price(seg[0]) or _is_was_or_discount(seg[0]):
        score -= 8
    elif first and (TITLE_JUNK_RE.match(_line_core(seg[0]))
                    or SKIP_LINE_RE.match(_line_core(seg[0]))):
        score -= 3                       # a marketing header above product one
    else:
        score -= 4
    score += 4 if read_title(seg) else -6
    # a name+price line buried inside the segment is another product starting
    for ln in seg[1:]:
        if _is_name_like(ln) and _line_has_price(ln):
            score -= 12
    if _line_has_price(seg[-1]) or _is_was_or_discount(seg[-1]):
        score += 2
    elif prices == 1 and _is_name_like(seg[-1]) and len(seg) > 1:
        score -= 4                       # trailing name: likely the next product
    score -= 0.3 * max(0, len(seg) - 4)
    if expected:
        score -= abs(len(seg) - expected)   # split blocks are usually alike in size
    return score


def split_segments(lines, deals):
    """One slice of the post's lines per split product, so each product keeps its
    own name, price and notes and nothing leaks into a neighbour's caption.

    The post is partitioned into exactly len(deals) contiguous blocks on
    product-name/price boundaries (best-scoring partition): link-only lines —
    interleaved or clustered at the end — carry no product text and are dropped;
    كان/بدلاً lines belong to their product and never count as a price line; a
    product with no stated price (e.g. "مكرونة بصوص المشروم 158", where 158 is
    grams) still gets its own block. The whole post is only repeated for every
    product when no confident partition exists."""
    lines = [ln for ln in (lines or []) if not _is_link_only(ln)]
    if len(deals) <= 1:
        return [list(lines or [])]
    n = len(deals)
    if len(lines) < n:
        return [list(lines) for _ in deals]
    # best partition of lines into n non-empty contiguous segments (DP)
    neg = float("-inf")
    dp = [[neg] * (len(lines) + 1) for _ in range(n + 1)]
    cut_at = [[None] * (len(lines) + 1) for _ in range(n + 1)]
    dp[0][0] = 0
    seg_score = {}
    for k in range(1, n + 1):
        for end in range(k, len(lines) + 1):
            for start in range(k - 1, end):
                if dp[k - 1][start] == neg:
                    continue
                key = (start, end, k == 1)
                if key not in seg_score:
                    seg_score[key] = _segment_score(lines[start:end], first=(k == 1),
                                                    expected=len(lines) / n)
                val = dp[k - 1][start] + seg_score[key]
                if val > dp[k][end]:
                    dp[k][end], cut_at[k][end] = val, start
    if dp[n][len(lines)] == neg:
        return [list(lines) for _ in deals]
    segs, end = [], len(lines)
    for k in range(n, 0, -1):
        start = cut_at[k][end]
        segs.append(lines[start:end])
        end = start
    segs.reverse()
    # confident? every block reads as one product: a title, at most one current
    # price, and either enough price lines or a clean name line per product
    price_lines = sum(1 for ln in lines if _line_has_price(ln))
    name_lines = sum(1 for ln in lines if _is_name_like(ln))
    confident = (
        all(read_title(seg) for seg in segs)
        and all(sum(1 for ln in seg if _line_has_price(ln)) <= 1 for seg in segs)
        and (price_lines >= n - 1 or name_lines == n
             or all(sum(1 for ln in seg if _is_name_like(ln)) == 1 for seg in segs)))
    if not confident:
        return [list(lines) for _ in deals]
    out = []
    for seg in segs:
        seg = list(seg)
        # drop a marketing header sitting above the first real name in a block
        while len(seg) > 1 and not _is_name_like(seg[0]) \
                and not _COUPON_CODE_RE.search(seg[0]) \
                and any(_is_name_like(ln) for ln in seg[1:]):
            seg.pop(0)
        out.append(seg)
    return out


def fallback_title(lines, grouped=False):
    """A usable name when read_title finds none: the longest clean line that is not a
    price, a link or a call to action; grouped posts fall back to a collection name."""
    best = ""
    for line in _title_lines(lines):
        lead = TITLE_PREFIX_RE.sub("", line).strip(" -–|:*•·")
        if len(lead) < 8 or SKIP_LINE_RE.match(lead) or SPEC_DROP_RE.search(lead):
            continue
        cut = TITLE_CUT_RE.search(_norm(lead))
        if cut and cut.start() >= 8:
            lead = lead[:cut.start()].strip(" -–|:*•·")
        if len(lead) > len(best):
            best = lead
    if best:
        return clean_title(best)[:200]
    return "تشكيلة عروض مجمعة" if grouped else ""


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
    urls = []
    for host in IMAGE_HOSTS:
        for fmt in ("_SL600_", "_AC_SL600_", "_SL500_", "_AC_UL600_", "_SL1000_"):
            urls.append(f"https://{host}/widgets/q?_encoding=UTF8&ASIN={asin}&Format={fmt}"
                        f"&ID=AsinImage&MarketPlace=EG&ServiceVersion=20070822&WS=1&tag={tag}")
    # Amazon's static product-image pattern: works for ASINs the affiliate
    # widget only serves a placeholder for (owner report, Dec 23 2026: posts
    # went out with our logo instead of the product picture)
    for host in ("images-na.ssl-images-amazon.com", "images-eu.ssl-images-amazon.com"):
        for suffix in ("01._SL600_", "01._AC_SL600_", "01.LZZZZZZZ", "01._SL500_"):
            urls.append(f"https://{host}/images/P/{asin}.{suffix}.jpg")
    for url in urls:
        try:
            img = sc.download_image(url)
        except Exception as e:                      # a failing image must never stop a post
            print(f"[direct] image {url.split('/')[2]}: {e}")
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
    for attempt in range(2):                    # one retry: a transient fetch
        try:                                    # failure cost post 5133 its picture
            img = sc.download_image(url)
        except Exception as e:                  # a failing image must never stop a post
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


def zoom_crop(img, s):
    """Zoom into the source picture (owner, Dec 21 2026): trim every edge so a source
    channel logo sitting in a corner is cut out of the frame before the picture goes
    into our card. Modest by default so a collage keeps its products."""
    w, h = img.size
    left = float(s.get("direct_zoom_left", 0.07)); right = float(s.get("direct_zoom_right", 0.07))
    top = float(s.get("direct_zoom_top", 0.05)); bottom = float(s.get("direct_zoom_bottom", 0.09))
    box = (int(w * left), int(h * top), int(w * (1 - right)), int(h * (1 - bottom)))
    if box[2] - box[0] < 200 or box[3] - box[1] < 120:
        return img
    return img.crop(box)


def crop_for_channel(sc, img, channel, s):
    """Screenshot-style sources get the strong trim (their badge sits inside the left
    25% / bottom 12% of an Amazon page screenshot); every other source picture gets
    the edge zoom so its corner logo does not reach our card."""
    raw = (s["direct_crop_channels"] if "direct_crop_channels" in s
           else DIRECT_CROP_DEFAULTS["direct_crop_channels"])
    chans = {str(c).lstrip("@").lower() for c in (raw or [])}
    if str(channel or "").lower() in chans and looks_like_page_screenshot(img):
        left = float(s.get("direct_crop_left", DIRECT_CROP_DEFAULTS["direct_crop_left"]))
        bottom = float(s.get("direct_crop_bottom", DIRECT_CROP_DEFAULTS["direct_crop_bottom"]))
        top = float(s.get("direct_crop_top", DIRECT_CROP_DEFAULTS["direct_crop_top"]))
        w, h = img.size
        box = (int(w * left), int(h * top), w, int(h * (1 - bottom)))
        if box[2] - box[0] >= 200 and box[3] - box[1] >= 120:
            return img.crop(box)
    return zoom_crop(img, s)


HEADS_PLAIN = ["💰 <b>عرض النهاردة</b>", "🛒 <b>عرض جديد</b>", "👀 <b>لقطة النهاردة</b>"]
HEADS_SMALL = ["💰 <b>عرض حلو</b>", "🛒 <b>سعر كويس</b>", "👌 <b>عرض يستاهل نظرة</b>"]
NOTES = ["⏱️ السعر زي ما نزل في القناة وممكن يتغير في أي لحظة",
         "⏱️ السعر ممكن يتغير في أي لحظة، اتأكد منه عند الشراء",
         "⏱️ السعر زي ما اتنشر، وممكن يتغير قبل ما تطلب"]


def _pick(options, key):
    """Stable choice per product, so a repost of the same product reads the same."""
    n = sum(ord(ch) for ch in str(key)) if key else 0
    return options[n % len(options)]


def caption_for(sc, s, title, price, list_price, specs=None, ref_text=None, condition=None,
                grouped=False):
    t = html_escape(sc.fit_title(clean_title(title)), quote=False)
    if grouped:
        head, price_lines = "🧺 <b>تشكيلة عروض مجمعة</b>", []
    elif price is None:
        head, price_lines = _pick(HEADS_PLAIN, title), []
    elif list_price:
        discount = (1 - price / list_price) * 100
        shown_discount = min(99, math.floor(discount))   # never round a saving up
        head = sc.headline(discount, s) if discount >= 10 else _pick(HEADS_SMALL, title)
        price_lines = [
            f"❌ كان: <s>{sc._money(list_price)} جنيه</s>",
            f"✅ بقى: <b>{sc._money(price)} جنيه</b>",
            f"📉 خصم <b>{shown_discount}%</b>",
        ]
    else:
        line = f"✅ السعر: <b>{sc._money(price)} جنيه</b>"
        head, price_lines = _pick(HEADS_PLAIN, title), [line]
    if condition and price is not None:
        price_lines = [*price_lines, f"🎟️ {html_escape(condition, quote=False)}"]
    if ref_text and price is not None:
        price_lines = [*price_lines,
                       f"💵 السعر الرسمي على الموقع: <b>{html_escape(ref_text, quote=False)}</b>"]
    dup_title = grouped and _norm(title or "").strip() in ("تشكيلة عروض مجمعة", "تشكيلة عروض")
    lines = [head] + ([] if dup_title else ["", f"🛍 <b>{t}</b>"]) + (["", *price_lines] if price_lines else [])
    if specs:
        lines += [""] + [html_escape(x, quote=False) for x in specs]
    lines += ["", "⏱️ الأسعار والعروض داخل اللينك ممكن تتغير في أي لحظة" if grouped
              else _pick(NOTES, title)]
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
            best = caption_for(sc, s, title, price, list_price, cand, ref_text, condition, grouped)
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


def _post_hash(post):
    """Hash of a source post's text and links: an edit that changes the price,
    title or link changes the hash and the post is reprocessed (within the age
    limit, dedup still guarding); a photo-only change does not."""
    raw = (post.get("text") or "") + "\n" + "\n".join(post.get("urls") or [])
    return hashlib.sha1(raw.encode("utf-8", "replace")).hexdigest()[:16]


def _stored_hash(book, pid):
    rec = (book.get("hashes") or {}).get(pid)
    if isinstance(rec, dict):
        return rec.get("h")
    return rec if isinstance(rec, str) else None


def _record_done(book, pid, key, seg_hash, price, now):
    """Remember one deal's known outcome for this exact segment of the post, so
    a retry after a partial failure redoes only the deals that did not finish,
    and an edit elsewhere in the post does not redo an unchanged product."""
    rec = book.setdefault("done", {}).setdefault(pid, {"t": now, "deals": {}})
    if not isinstance(rec, dict) or "deals" not in rec:
        rec = book["done"][pid] = {"t": now, "deals": {}}
    rec["t"] = now
    rec["deals"][key] = {"seg": seg_hash, "price": price}


def _done_seg(book, pid, key):
    rec = (book.get("done") or {}).get(pid)
    if isinstance(rec, dict):
        deal = (rec.get("deals") or {}).get(key)
        if isinstance(deal, dict):
            return deal.get("seg")
    return None


def _cleanup_book(book, seen, now):
    """Forget old leads-book entries so seen state does not grow forever:
    quiet-held posts after a day, read posts/hashes/done records after 14 days
    (far beyond the age limit and the repost window), fingerprints after 60."""
    quiet = book.setdefault("quiet_seen", {})
    for k in [k for k, t in quiet.items() if now - float(t or 0) > 24 * 3600]:
        quiet.pop(k, None)
    cutoff = now - 14 * 86400
    for pid in [k for k, t in (book.get("posts") or {}).items()
                if not isinstance(t, (int, float)) or t < cutoff]:
        book["posts"].pop(pid, None)
        (book.get("hashes") or {}).pop(pid, None)
        (book.get("done") or {}).pop(pid, None)
    for name in ("hashes", "done"):
        recs = book.setdefault(name, {})
        for pid in [k for k, v in recs.items()
                    if isinstance(v, dict) and float(v.get("t") or 0) < cutoff]:
            recs.pop(pid, None)
    holds = book.setdefault("image_holds", {})
    for k in [k for k, v in holds.items()
              if not isinstance(v, dict) or float(v.get("t") or 0) < cutoff]:
        holds.pop(k, None)
    fps = seen.setdefault("fps", {})
    for fp in [k for k, t in fps.items()
               if not isinstance(t, (int, float)) or t < now - 60 * 86400]:
        fps.pop(fp, None)
    products = seen.setdefault("products", {})
    for k in [k for k, v in products.items()
              if not isinstance(v, dict) or float(v.get("t") or 0) < now - 60 * 86400]:
        products.pop(k, None)
    hist = seen.setdefault("price_history", {})
    for k in [k for k, v in hist.items()
              if not isinstance(v, dict) or not v.get("obs")
              or float(v["obs"][-1][0]) < now - 180 * 86400]:
        hist.pop(k, None)
    if len(hist) > 3000:
        for k, _v in sorted(hist.items(),
                            key=lambda kv: float(kv[1]["obs"][-1][0]))[:-3000]:
            hist.pop(k, None)
    if len(products) > 2000:             # keep the newest signatures only
        for k, _v in sorted(products.items(),
                            key=lambda kv: float(kv[1].get("t") or 0))[:-2000]:
            products.pop(k, None)


def _fingerprint(sc, title, price):
    """Title+price fingerprint (scanner.fingerprint when available): the same
    product under another ASIN/variant at the same price is one post, not two."""
    fn = getattr(sc, "fingerprint", None)
    if fn is not None:
        try:
            return fn(title, price)
        except Exception:
            pass
    text = unicodedata.normalize("NFKC", clean_title(title or "")).lower()
    text = "".join(c for c in text if not unicodedata.combining(c))
    text = text.translate(str.maketrans({"إ": "ا", "أ": "ا", "آ": "ا", "ة": "ه",
                                         "ى": "ي", "ؤ": "و", "ئ": "ي", "ـ": ""}))
    text = _norm(text)
    words = re.sub(r"[^a-z0-9\u0600-\u06ff]+", " ", text).split()
    try:
        exact = f"{float(price):.2f}"
    except (TypeError, ValueError):
        exact = ""
    return f"{' '.join(words[:8])}|{exact}"


# Cross-channel dedup (owner, Dec 22 2026): if the four source channels post
# the same product, only one goes out. Same ASIN was already blocked by the
# repost window, but the same product under another ASIN/variant, reworded
# title or a slightly different price slipped past the exact title+price
# fingerprint. A normalized-title signature is now kept per published
# product and compared by token similarity under the SAME repost policy:
# nothing inside repost_after_days (24 h), between 24-48 h only a drop of
# repost_min_drop (10%) or more earns a repost, after repost_hard_days
# (48 h) any price does.
_TITLE_STOP = {"عرض", "عروض", "خصم", "جديد", "جديده", "اصلي", "الاصلي",
               "حصري", "لفتره", "محدوده", "الان", "دلوقتي", "بسعر", "سعر",
               "جنيه", "offer", "sale", "new", "original", "best", "deal"}


def _title_tokens(title):
    text = unicodedata.normalize("NFKC", clean_title(title or "")).lower()
    text = "".join(c for c in text if not unicodedata.combining(c))
    text = text.translate(str.maketrans({"إ": "ا", "أ": "ا", "آ": "ا", "ة": "ه",
                                         "ى": "ي", "ؤ": "و", "ئ": "ي", "ـ": ""}))
    text = _norm(text)
    words = re.sub(r"[^a-z0-9\u0600-\u06ff]+", " ", text).split()
    return [w for w in words if w not in _TITLE_STOP and len(w) > 1]


def _similar_product(tokens_a, tokens_b):
    """Same product under reworded titles? Token-set similarity, with a hard
    guard on number/model tokens: 55 vs 65 inch, iPhone 15 vs 16, 12 vs 24
    pieces are different products and must both publish."""
    a, b = set(tokens_a or []), set(tokens_b or [])
    if not a or not b:
        return False
    if a == b:
        return True
    nums_a = {w for w in a if any(c.isdigit() for c in w)}
    nums_b = {w for w in b if any(c.isdigit() for c in w)}
    if nums_a and nums_b and not (nums_a <= nums_b or nums_b <= nums_a):
        return False                      # conflicting size/model/quantity
    inter = len(a & b)
    if inter < 2:
        return False
    jaccard = inter / len(a | b)
    containment = inter / min(len(a), len(b))
    return jaccard >= 0.55 or (containment >= 0.8 and inter >= 3)


def _repost_blocked_at(prev_price, prev_t, price, s, now):
    """scanner.repost_blocked against an explicit clock (run()'s `now`)."""
    if not prev_t:
        return False
    age = now - float(prev_t)
    if age < float(s.get("repost_after_days", 1)) * 86400:
        return True
    if age < float(s.get("repost_hard_days", 2)) * 86400:
        if not prev_price or price is None:
            return True                   # no proven drop, no repost yet
        return float(price) > float(prev_price) * (1 - float(s.get("repost_min_drop", 0.10)))
    return False


def _published_signatures(seen, posted_sigs):
    """Signatures to compare against: this run's, the persisted product
    book, and legacy title+price fingerprints (so state written before this
    change still guards the first runs after it)."""
    sigs = list(posted_sigs)
    for rec in (seen.get("products") or {}).values():
        if isinstance(rec, dict) and rec.get("tokens"):
            sigs.append(rec)
    known = [set(sig.get("tokens") or []) for sig in sigs]
    for fp, t in (seen.get("fps") or {}).items():
        words, _, exact = str(fp).rpartition("|")
        if words and set(words.split()) not in known:
            try:
                price = float(exact)
            except ValueError:
                price = None
            sigs.append({"tokens": words.split(), "price": price, "t": t})
    return sigs


def _duplicate_product(seen, posted_sigs, title, price, s, now):
    """The earlier signature this deal duplicates, or None. Similarity plus
    the repost policy: a close price inside the window is a duplicate, a
    real drop after 24 h (or any price after 48 h) is a legitimate repost."""
    tokens = _title_tokens(title)
    if len(set(tokens)) < 3:
        return None   # a short/generic fallback title names no product
    for sig in _published_signatures(seen, posted_sigs):
        if _similar_product(tokens, sig.get("tokens")) and _repost_blocked_at(
                sig.get("price"), sig.get("t"), price, s, now):
            return sig
    return None


def _fetch(ch, max_age_minutes=90, max_pages=5, get=None, now=None):
    """Read a channel's public preview, paging backwards (?before=<id>) while
    the oldest post on the page is still inside the age limit — a burst of
    posts must not push still-fresh ones off the first page unseen. Bounded
    by max_pages; a failed later page keeps what was already read."""
    get = get or (lambda url: requests.get(url, headers=leads.UA, timeout=20))
    now = time.time() if now is None else now
    max_age = float(max_age_minutes) * 60
    pages = max(1, min(int(max_pages or 1), 10))
    posts, seen_pids, before = [], set(), None
    for _ in range(pages):
        url = f"https://t.me/s/{ch}" + (f"?before={before}" if before else "")
        r = get(url)
        if r.status_code != 200:
            print(f"[direct] {ch}: HTTP {r.status_code}")
            break
        page = parse_posts(r.text)
        fresh = [p for p in page if p["pid"] not in seen_pids]
        for p in fresh:
            seen_pids.add(p["pid"])
        posts.extend(fresh)
        if not page:
            break
        oldest = min(page, key=lambda p: p["time"] or float("inf"))
        if not oldest["time"] or now - oldest["time"] > max_age:
            break                        # already past the age limit: stop paging
        try:
            next_before = int(str(oldest["pid"]).rsplit("/", 1)[-1])
        except ValueError:
            break
        if before is not None and next_before >= before:
            break                        # not moving backwards: do not loop
        before = next_before
    return sorted(posts, key=lambda p: p["time"])


# ---------- post-publish self-review (owner, Dec 22 2026) ----------
# Full control loop: every published post is validated; a fixable caption is
# edited in place, a duplicate is deleted, and the message_id + caption
# fingerprint are kept in state so later runs can still reach the post.
_MODEL_ONLY_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9\-]{2,}$")
_PRICE_PREFIX_RE = re.compile(r"^(?:بـ|ب)\s*[\d,]+(?:\.\d+)?\s*(?:جنيه|ج)?\s*[:：]\s*")
_LEAKED_PRICE_RE = re.compile(
    r"(?:^|\s)(?:بسعر|بـ|ب)\s*\d[\d,]*(?:\.\d+)?\s*(?:جنيه|ج\b|[:：]|$|في\s)")


def clean_caption(caption, grouped=False):
    """(cleaned, issues): repair the known broken-caption patterns in place.
    Idempotent — cleaning a clean caption returns it unchanged, so the
    self-review edit can never loop."""
    issues, out, seen_lines = [], [], set()
    discount_kept = price_kept = grouped_kept = False
    for raw in (caption or "").split("\n"):
        line = raw.rstrip()
        core = EMOJI_RE.sub("", re.sub(r"<[^>]+>", "", line)).strip()
        if _SOURCE_REMNANT_RE.search(_bare(core)):
            issues.append("source_remnant_removed")
            continue
        if not line.startswith(("🛍", "🧺", "✅", "❌", "📉", "⏱", "📢", "🎟")) \
                and SPEC_DROP_RE.search(_bare(core)):
            issues.append("spec_remnant_removed")   # 3727/3741 collection marketing
            continue
        if not line.startswith(("🛍", "🧺", "✅", "❌", "📉", "⏱", "📢", "🎟")) \
                and _LIST_NUMBERING_RE.match(core):
            issues.append("numbered_spec_removed")   # 3732 leaked next list item
            continue
        if line.startswith("🛍"):
            fixed = re.sub(r"(🛍\s*<b>)\s*\d{1,2}\s*[.)\-–]\s+", r"\1", line)
            fixed = re.sub(r"(?:\.{2,}|…)\s*(</b>)?\s*$", r"\1", fixed)
            if fixed != line:
                issues.append("title_numbering_or_ellipsis_removed")
                line = fixed
                core = EMOJI_RE.sub("", re.sub(r"<[^>]+>", "", line)).strip()
        if core.lower() in ("offer link", "offers link", "link"):
            issues.append("offer_link_title")
            continue
        if "تشكيلة عروض" in core:
            if grouped_kept:
                issues.append("grouped_title_dup")
                continue
            grouped_kept = True
        if line.startswith("📉"):
            if discount_kept:
                issues.append("discount_dup")
                continue
            discount_kept = True
        elif _DISCOUNT_LINE_RE.search(_bare(core)) and re.search(r"\d", core) \
                and not _COUPON_CODE_RE.search(core):
            issues.append("source_discount_line")
            continue
        if line.startswith("✅"):
            if price_kept:
                issues.append("price_dup")
                continue
            price_kept = True
        stripped = _PRICE_PREFIX_RE.sub("", line)
        if stripped != line and len(stripped) >= 8:
            issues.append("condition_price_repeat")
            line = stripped
            core = EMOJI_RE.sub("", re.sub(r"<[^>]+>", "", line)).strip()
        if grouped and _LEAKED_PRICE_RE.search(_norm(core)) \
                and not line.startswith(("✅", "❌", "📉", "🧺", "🛍")):
            issues.append("grouped_price_leak")
            # the leaked product's name/model lines sit right above its price
            while out and out[-1].strip() and not out[-1].startswith(("🛍", "🧺", "⏱", "📢")) \
                    and ("موديل" in out[-1] or _MODEL_ONLY_RE.match(
                        EMOJI_RE.sub("", re.sub(r"<[^>]+>", "", out[-1])).strip())):
                out.pop()
            if out and out[-1].strip() and not out[-1].startswith(("🛍", "🧺", "⏱", "📢")) \
                    and _is_name_like(re.sub(r"<[^>]+>", "", out[-1])):
                # only when a model line was just removed is the name above a leak;
                # a plain description line above a price stays
                if "grouped_price_leak" in issues and any(
                        "موديل" in x for x in [core]):
                    out.pop()
            continue
        if _MODEL_ONLY_RE.match(core):
            issues.append("model_only_line")
            for j in range(len(out) - 1, -1, -1):
                if out[j].strip():
                    if re.search(r"موديل\s*(?:</b>)?\s*$", out[j]):
                        out[j] = re.sub(r"(موديل)\s*(</b>)?\s*$",
                                        rf"\1 {core}\2", out[j])
                    break
            continue
        key = core.lower()
        if key and key in seen_lines and not line.startswith(("⏱", "📢")):
            issues.append("line_dup")
            continue
        if key:
            seen_lines.add(key)
        out.append(line)
    cleaned = re.sub(r"\n{3,}", "\n\n", "\n".join(out)).strip()
    if not grouped and not re.search(r"✅|بقى:", cleaned):
        issues.append("empty_price")
    return cleaned, issues



# Explicit source-channel remnants that must never reach our readers
# (owner, Dec 23 2026: post 3696 carried «للدعم والاستفسارات» and
# «جميع كوبونات الخصم»). clean_caption strips the line; the pre-publish
# review still blocks if one somehow survives.
_SOURCE_REMNANT_RE = re.compile(
    r"للدعم\s+والاستفسارات|(?:جميع|كل)\s+كوبونات\s+الخصم|"
    r"^باقي\s+(?:عروض|منتجات)\b|صفحة\s+العروض\s+اليومية")

# Marketing words that are not a product name: a title made only of these
# («توفرت من جديد وبتخلص بسرعه», post 3696) names nothing the reader can buy.
_MARKETING_WORDS = {
    "توفرت", "اتوفرت", "اتوفر", "توفر", "كمية", "كميه", "وبيخلص", "بيخلص",
    "وبتخلص", "بتخلص", "بسرعة", "بسرعه", "جديد", "جديدة", "جديده", "من",
    "عرض", "عروض", "لقطة", "لقطه", "خصم", "تخفيض", "النهاردة", "النهارده",
    "الحق", "سارع", "فرصة", "فرصه", "حصري", "حصرى", "ممتاز", "رائع", "كبير",
    "قوي", "خرافي", "مميز", "رجع", "تاني", "وصل", "نزل", "نزلت", "خلص",
    "ينفد", "محدودة", "محدوده", "لفترة", "لفتره", "بسعر", "باقل", "بأقل",
    "ارخص", "أرخص", "ببلاش", "الآن", "دلوقتي", "علي", "على", "في", "لحد",
    "حتى", "بالكود", "بالكوبون", "كود", "كوبون", "الكود", "الكوبون",
}


def _title_name_problem(clean_t):
    """Why this title does not name a product, or None. Conservative: only
    empty/digits-only, pure marketing, a coupon-code fragment, a descriptive
    fragment («النسخة ال 5G كما موضح فى الصورة…», post 3613) or a title cut
    mid-phrase («أقراص غسالة الاطباق الكل في واحد 30 قرص من», post 3535)."""
    t = _bare(_norm(clean_t or "")).strip()
    if len(t) < 8 or t.lower() in ("offer link", "offers link", "link"):
        return "bad_title"
    if BAD_TITLE_RE.match(t) or not re.search(r"[\u0600-\u06FFA-Za-z]{3,}", t):
        return "bad_title"
    words = [w.strip(" -–|:*•·،.") for w in t.split()]
    real = [w for w in words if w and w not in _MARKETING_WORDS
            and not re.fullmatch(r"[\d.,%]+", w)]
    if not real or sum(len(w) for w in real) < 4:
        return "marketing_title"
    if len(words) <= 4 and re.search(r"كود|كوبون", t):
        return "marketing_title"   # «بالكود الس8اعة» (post 3660) names no product
    if re.search(r"كما\s+موضح|نفس\s+الفون|نفس\s+الموبايل", t):
        return "fragment_title"
    # Dec 24 2026: «قطعة لكل حساب» (3721) names no product; «غني بمركب…»
    # (3714) is a descriptive fragment; «في تخفيضات على احذية اديداس» (3728)
    # is collection marketing carrying one product's price
    if re.search(r"لكل\s+حساب|قطعة\s+واحدة\s+لكل", t):
        return "fragment_title"
    if re.match(r"^(?:غني|غنية|يحتوي|يحتوى|مصنوع|مصمم|مناسب)\s+ب", t):
        return "fragment_title"
    if re.match(r"^(?:في|فيه)?\s*(?:تخفيضات|خصومات|عروض)\s+(?:على|علي)\b", t):
        return "marketing_title"
    if words and words[-1] in ("من", "في", "على", "علي", "الى", "إلى", "مع", "موديل"):
        return "truncated_title"
    # Jan 2 2027 audit: «فيبا نزلت» (5103) is a brand + a restock shout, and
    # «توت ب 187ج» (5108) is a fragment carrying its price, not a product name
    if len(words) <= 3 and words and words[-1] in (
            "نزلت", "نزل", "رجع", "رجعت", "اتوفرت", "توفرت", "وصل", "وصلت"):
        return "marketing_title"
    if re.search(r"(?:^|\s)(?:بـ|ب)\s*\d[\d,]*(?:\.\d+)?\s*(?:جنيه|ج)\s*$", t) \
            and len([w for w in words if not re.fullmatch(r"[\d.,%ج]+", w)]) <= 3:
        return "fragment_title"
    # «ضمان سنتين - الشاشة 4K … ب» (5093) and «صنع فى البرازيل - محتويات
    # العبوة: 1 × سكين…» (5113) are spec fragments, not names
    if re.match(r"^(?:ضمان\s+\S+\s*-|صنع\s+ف[يى]\s+\S+\s*-|محتويات\s+العبوة)", t):
        return "fragment_title"
    if words and len(words[-1]) == 1 and re.search(r"[\u0600-\u06FF]", words[-1]):
        return "truncated_title"
    if _TRAILING_ELLIPSIS_RE.search(clean_t or "") and len(words) < 5:
        return "truncated_title"   # ellipsis on a fragment, not a full name
    return None


def _implausible_price(title, caption, price):
    """A price that cannot be what the buyer pays (owner, Dec 23 2026):
    under 10 EGP (post 3538 went out at 2 EGP, lifted from «اشتري 3 بسعر 2»),
    a quantity-deal count read as the price, or the pack weight in grams/ml
    read as the price at 500+ (post 3617: 680 g jam at 680 EGP). The weight
    rule starts at 500 so a real 200 g coffee at 200 EGP (post 3520) passes."""
    if price is None:
        return False
    if price < 10:
        return True
    text = _bare(_norm(caption or ""))
    if re.search(r"(?:اشتري|اشترى|خد|خذ)\s+\d+\s+بسعر\s+"
                 + re.escape(f"{price:g}") + r"(?![\d.,])", text):
        return True
    if price >= 500:
        for m in re.finditer(r"([0-9][0-9,]*(?:\.[0-9]+)?)\s*"
                             r"(?:جم|جرام|غرام|مل|ملليلتر)(?![\u0600-\u06FF])",
                             _norm(title or "")):
            if _num(m.group(1)) == price:
                return True
    # Dec 24 2026 post 3741: 850 g mushrooms at exactly 10 EGP slipped past
    # the under-10 rule. A big pack priced under 1 EGP per 30 g/ml is a
    # misread, while 950 g vine leaves at 50 EGP (3727) still passes.
    if price <= 15:
        for m in re.finditer(r"([0-9][0-9,]*(?:\.[0-9]+)?)\s*"
                             r"(?:جم|جرام|غرام|مل|ملليلتر)(?![\u0600-\u06FF])",
                             _norm(title or "")):
            if _num(m.group(1)) > price * 30:
                return True
    return False


# A currency amount in a spec line that contradicts the printed price
# (post 3696: «و 5570ج» under a 2,300 EGP price; post 3534: «و 1350ج»).
# Coupon caps, savings, spend thresholds, installments, shipping and the
# official-price reference are legitimate amounts, never a contradiction.
_EXTRA_PRICE_OK_RE = re.compile(
    r"خصم|وفر|وفّر|كوبون|كود|بحد|لحد|حتى|عند\s+شراء|لما\s+تشتري|تقسيط|"
    r"شهري|رسمي|شحن|هدية|كاش\s*باك|اشتري|اشترى")
_EXTRA_PRICE_RE = re.compile(NUM + r"\s*" + CUR, re.I)


def _extra_price_mismatch(caption, price, list_price):
    shown = {float(x) for x in (price, list_price) if x}
    for raw in (caption or "").splitlines():
        if raw.startswith(("✅", "❌", "📉", "⏱", "📢", "🛍", "💵", "🎟")):
            continue
        core = _bare(_norm(EMOJI_RE.sub("", re.sub(r"<[^>]+>", "", raw))))
        if _EXTRA_PRICE_OK_RE.search(core):
            continue
        for m in _EXTRA_PRICE_RE.finditer(core):
            val = _num(m.group(1))
            if val and val not in shown:
                return True
        # leaked next product «… ب99 http…» (3733): a bare ب<amount> that is
        # not our price, with no coupon/spend wording to explain it
        for m in re.finditer(r"(?:^|\s)(?:بـ|ب)\s*(\d[\d,]*(?:\.\d+)?)(?=\s|$|http)",
                             core):
            val = _num(m.group(1))
            if val and val not in shown and len(core.split()) >= 3:
                return True
    return False


def pre_publish_issues(caption, grouped, title, price, list_price, link,
                       clean_issues=(), source_channels=()):
    """Final mistake check before anything goes out (owner, Dec 23 2026:
    publish source deals normally, but review well so no post carries an
    error). This is NOT a quality gate — it never judges whether a deal is
    strong enough, only whether the post itself is correct and complete:
    a title that actually names a product, a present and plausible price
    whose printed line matches the parsed price, a discount % that matches
    the two prices, no contradicting extra amount, a buy link, and no
    leaked source-channel name/link/remnant. Tightened Dec 23 2026 after
    eight broken posts (3535-3696) slipped through; still no judgement of
    deal strength, discount size or volume. Returns blocking issue names;
    empty means publish."""
    issues = []
    text = caption or ""
    clean_t = clean_title(title or "")
    # a grouped collection may carry no product title at all; a single
    # product must name what is being sold
    if not grouped or clean_t.strip() not in ("", "تشكيلة عروض مجمعة", "تشكيلة عروض"):
        # a real collection («خصومات كويسة جدا لمنتجات الجمال», 3759) may
        # carry a marketing title; a single product may not (3728)
        if not (grouped and "تشكيلة عروض" in text):
            problem = _title_name_problem(title or clean_t)
            if problem:
                issues.append(problem)
    if _LIST_NUMBERING_RE.match((title or "").strip()):
        issues.append("title_numbering")   # cleaning normally strips it first
    if _SOURCE_REMNANT_RE.search(_bare(_norm(text))):
        issues.append("source_remnant")
    if not link or not str(link).startswith("http"):
        issues.append("no_link")
    low = text.lower()
    if "t.me/" in low:
        issues.append("source_link_leak")
    for ch in source_channels or ():
        name = str(ch).lstrip("@").strip().lower()
        if name and ("@" + name in low
                     or re.search(r"(?<![a-z0-9_])" + re.escape(name) + r"(?![a-z0-9_])", low)):
            issues.append("source_name_leak")
            break
    if grouped:
        if "تشكيلة عروض" not in text:
            issues.append("grouped_title_missing")
        # Jan 2 2027 audit: a collection with no title at all (5081) or a
        # title naming nothing («فرق سعر واضح عن الصيدلية», 5111) is a
        # mistake; a collection naming its category/brand («خصومات كويسة
        # جدا علي شوكلاتة مارفيل», 5089) stays publishable
        if clean_t.strip() in ("", "تشكيلة عروض مجمعة", "تشكيلة عروض"):
            issues.append("grouped_no_title")
        elif (_title_name_problem(clean_t) or re.search(
                r"فرق\s+سعر|أرخص\s+من|ارخص\s+من", _bare(_norm(clean_t)))) \
                and not re.search(
                r"(?:على|علي|لمنتجات|لمنتج)\s+\S+", _bare(_norm(clean_t))):
            issues.append("grouped_marketing_title")
        # one named device with its specs is a single product misfiled as a
        # collection, and it carries no price (post 3637: an Infinix phone
        # under «تشكيلة عروض مجمعة»). A real collection title stays exempt.
        if (re.search(r"موبايل|هاتف|تليفون|تلفون", clean_t)
                and re.search(r"رام|جيجا|\bGB\b|\bRAM\b", _norm(clean_t), re.I)
                and re.search(r"[A-Za-z]{3,}", clean_t)):
            issues.append("grouped_single_product")
        return issues
    if not any(line.startswith("🛍") and len(
            EMOJI_RE.sub("", re.sub(r"<[^>]+>", "", line)).strip()) >= 4
            for line in text.splitlines()):
        issues.append("title_line_missing")   # post 3670: prices, no product
    if not price or price <= 0:
        # a single product with no readable price does not go out (owner,
        # Dec 23 2026, post 3535); grouped collections above stay exempt
        issues.append("no_price")
        if "✅" in text or "📉" in text:
            issues.append("unverified_price_line")
        return issues
    if _implausible_price(clean_t, text, float(price)):
        issues.append("implausible_price")
    if _extra_price_mismatch(text, price, list_price):
        issues.append("extra_price_mismatch")
    # the printed price must be the parsed price (Arabic digits normalised)
    m = re.search(r"✅[^\n]*?([0-9][0-9,]*(?:\.[0-9]+)?)", text.translate(_AR_DIGITS))
    if not m:
        issues.append("price_line_missing")
    elif abs(float(m.group(1).replace(",", "")) - float(price)) > 0.01:
        issues.append("price_line_mismatch")
    if list_price and list_price > price:
        m = re.search(r"📉[^\n]*?(\d{1,3})\s*%", text.translate(_AR_DIGITS))
        want = min(99, math.floor((1 - price / list_price) * 100))
        if not m:
            issues.append("discount_line_missing")
        elif int(m.group(1)) != want:
            issues.append("discount_line_mismatch")
    elif "📉" in text:
        issues.append("discount_without_list_price")
    return issues


def _caption_fp(caption):
    return hashlib.sha1((caption or "").encode("utf-8", "replace")).hexdigest()[:16]


def _register_published(book, message_id, fp, caption, now, extra=None):
    if not message_id:
        return
    reg = book.setdefault("published", {})
    rec = {"fp": fp, "hash": _caption_fp(caption), "t": now}
    if extra:
        rec.update(extra)
    reg[str(message_id)] = rec
    # keep the registry bounded: newest 500, nothing older than 60 days
    for mid in [k for k, v in reg.items()
                if not isinstance(v, dict) or now - float(v.get("t") or 0) > 60 * 86400]:
        reg.pop(mid, None)
    if len(reg) > 500:
        for mid in sorted(reg, key=lambda k: float(reg[k].get("t") or 0))[:len(reg) - 500]:
            reg.pop(mid, None)


def self_review(sc, s, book, message_id, caption, link, grouped, fp, now):
    """Validate a just-published post and fix it in place. One edit attempt,
    no loops; a duplicate fingerprint deletes the new post. Returns action."""
    if not message_id or getattr(sc, "DRY_RUN", False):
        return "skipped"
    reg = book.get("published") or {}
    if fp:
        for mid, rec in reg.items():
            if mid != str(message_id) and isinstance(rec, dict) and rec.get("fp") == fp \
                    and now - float(rec.get("t") or 0) < 2 * 86400:
                delete = getattr(sc, "delete_message", None)
                if delete and delete(message_id):
                    print(f"[review] #{message_id}: duplicate of #{mid} -> deleted")
                    reg.pop(str(message_id), None)
                    return "deleted_duplicate"
                print(f"[review] #{message_id}: duplicate of #{mid}, delete failed")
                return "duplicate_undeleted"
    cleaned, issues = clean_caption(caption, grouped)
    if issues:
        print(f"[review] #{message_id}: issues {issues}")
    if cleaned != (caption or "").strip() and cleaned:
        edit = getattr(sc, "edit_caption", None)
        if edit and edit(message_id, cleaned, link, s.get("channel_handle", "")):
            print(f"[review] #{message_id}: caption edited in place")
            old_rec = reg.get(str(message_id)) or {}
            _register_published(book, message_id, fp, cleaned, now,
                                extra={k: old_rec[k] for k in
                                       ("asin", "img", "link", "price", "list_price", "disc")
                                       if k in old_rec})
            return "edited"
        print(f"[review] #{message_id}: edit failed (not admin / too old?)")
        return "edit_failed"
    return "clean"


# One-time repair of the two broken posts the owner pointed at (Dec 22 2026).
# Cleaned captions are exact; the buy-button link is read back from the
# channel preview so the edit does not drop the button.
REPAIR_POSTS = {
    "3506": ("🧺 <b>تشكيلة عروض مجمعة</b>\n\n"
             "🛍 <b>زجاجة مياة ترايتن من تانك 800 مل</b>\n\n"
             "خالية من مادة BPA وآمنة للمياة والعصائر - مانعة التسريب ومقاومة للبقع والرائحة\n\n"
             "⏱️ الأسعار والعروض داخل اللينك ممكن تتغير في أي لحظة\n\n"
             "📢 اشترك في «صيّاد العروض» عشان توصلك أقوى العروض أول بأول"),
    "3507": ("💰 <b>عرض حلو</b>\n\n"
             "🛍 <b>تكييف تورنيدو اسبليت 4 حصان بارد - ساخن انفرتر ديچيتال بلازما شيلد موديل TY-X30CEE</b>\n\n"
             "❌ كان: <s>79,310 جنيه</s>\n"
             "✅ بقى: <b>53,240 جنيه</b>\n"
             "📉 خصم <b>32%</b>\n\n"
             "بالنسبة لمنتجات العربي, بعد الشراء من امازون تواصل مع خدمة عملاء العربي "
             "وهيتم التركيب مجانا بدون اي رسوم اضافية\n\n"
             "⏱️ السعر ممكن يتغير في أي لحظة، اتأكد منه عند الشراء\n\n"
             "📢 اشترك في «صيّاد العروض» عشان توصلك أقوى العروض أول بأول"),
}


def _channel_button_link(handle, message_id, get=None):
    """The buy-button URL of one of our channel posts, from its public preview."""
    get = get or (lambda url: requests.get(url, headers=leads.UA, timeout=20))
    try:
        r = get(f"https://t.me/s/{handle}?before={int(message_id) + 1}")
        if r.status_code != 200:
            return None
        soup = BeautifulSoup(r.text, "html.parser")
        for msg in soup.select(".tgme_widget_message"):
            if (msg.get("data-post") or "").rsplit("/", 1)[-1] != str(message_id):
                continue
            btn = msg.select_one("a.tgme_widget_message_inline_button")
            if btn and btn.get("href"):
                return btn["href"]
    except Exception as e:
        print(f"[repair] button link lookup failed: {str(e)[:80]}")
    return None


def repair_known_posts(sc, s, book, now, get=None):
    """Edit posts 3506/3507 once (max 3 attempts across runs, then stop)."""
    if getattr(sc, "DRY_RUN", False):
        return
    edit = getattr(sc, "edit_caption", None)
    if not edit:
        return
    repairs = book.setdefault("repairs", {})
    handle = (s.get("channel_handle") or "Offerhunter2026").lstrip("@")
    for mid, caption in REPAIR_POSTS.items():
        rec = repairs.get(mid) or {}
        if rec.get("done") or int(rec.get("attempts") or 0) >= 3:
            continue
        link = _channel_button_link(handle, mid, get)
        ok = bool(edit(int(mid), caption, link, s.get("channel_handle", "")))
        repairs[mid] = {"attempts": int(rec.get("attempts") or 0) + 1,
                        "done": ok, "t": now}
        print(f"[repair] #{mid}: {'caption fixed' if ok else 'edit failed'} "
              f"(attempt {repairs[mid]['attempts']}/3)")


# Posts the owner pointed at on Dec 23 2026: published with our logo card
# because the product picture was not fetched. Repaired in place with a real
# product picture (caption and buy button read back from the channel preview).
REPAIR_IMAGE_POSTS = {
    "3520": {"asin": "B0GY97MPT2", "price": 200.0, "title": "قهوة سادة فاتحة العبد"},
    "3521": {"asin": "B091Q7TL1D", "price": 1477.0, "title": "عربة أطفال ارجو"},
}


def _channel_post(handle, message_id, get=None):
    """(caption_html, buy_link) of one of our channel posts, from its preview."""
    get = get or (lambda url: requests.get(url, headers=leads.UA, timeout=20))
    try:
        r = get(f"https://t.me/s/{handle}?before={int(message_id) + 1}")
        if r.status_code != 200:
            return None, None
        soup = BeautifulSoup(r.text, "html.parser")
        for msg in soup.select(".tgme_widget_message"):
            if (msg.get("data-post") or "").rsplit("/", 1)[-1] != str(message_id):
                continue
            btn = msg.select_one("a.tgme_widget_message_inline_button")
            link = btn.get("href") if btn else None
            node = msg.select_one(".tgme_widget_message_text")
            if not node:
                return None, link
            for br in node.find_all("br"):
                br.replace_with("\n")
            for tag in node.find_all(True):
                if tag.name not in ("b", "s", "i", "u", "code", "a"):
                    tag.unwrap()
                else:
                    tag.attrs = {"href": tag["href"]} if tag.name == "a" and tag.get("href") else {}
            caption = node.decode_contents().strip()
            caption = re.sub(r"\n{3,}", "\n\n", caption)
            return caption or None, link
    except Exception as e:
        print(f"[repair] channel post lookup failed: {str(e)[:80]}")
    return None, None


def _source_picture_for_asin(sc, s, asin, title=None, fetch=None):
    """The picture of the recent source post that carried this product, for
    repairing a logo-card post when Amazon serves no picture. Source links
    are usually shortened, so match by title tokens as well as by ASIN."""
    fetch = fetch or _fetch
    chans = list(dict.fromkeys(c for c in map(sc._norm_chan, s.get("lead_channels", [])) if c))
    want = set(_title_tokens(title or ""))
    for ch in chans:
        try:
            posts = fetch(ch, max_age_minutes=780, max_pages=5) if fetch is _fetch else fetch(ch)
        except Exception:
            continue
        for post in posts:
            by_asin = any(asin in (u or "") for u in post.get("urls") or [])
            by_title = bool(want) and len(want & set(_title_tokens(
                " ".join(post.get("lines") or [])))) >= max(2, len(want) - 1)
            if by_asin or by_title:
                img = source_image(sc, post.get("photo"), s)
                if img is not None:
                    return img
    return None


def repair_image_posts(sc, s, book, now, get=None):
    """Replace the logo card on posts that went out without a product picture:
    the two the owner named, plus any recent registry entry marked img=none.
    Max 3 attempts per post across runs, then stop."""
    if getattr(sc, "DRY_RUN", False):
        return
    edit_media = getattr(sc, "edit_media", None)
    if not edit_media:
        return
    repairs = book.setdefault("repairs", {})
    handle = (s.get("channel_handle") or "Offerhunter2026").lstrip("@")
    targets = dict(REPAIR_IMAGE_POSTS)
    for mid, rec in (book.get("published") or {}).items():
        if isinstance(rec, dict) and rec.get("img") == "none" and rec.get("asin") \
                and now - float(rec.get("t") or 0) < 48 * 3600:
            targets.setdefault(str(mid), {"asin": rec["asin"],
                                          "price": rec.get("price"),
                                          "list_price": rec.get("list_price"),
                                          "disc": rec.get("disc")})
    for mid, info in targets.items():
        key = f"img:{mid}"
        rec = repairs.get(key) or {}
        if rec.get("done") or int(rec.get("attempts") or 0) >= 6:
            continue
        img = amazon_image(sc, info["asin"], s)
        if img is None:
            img = _source_picture_for_asin(sc, s, info["asin"], info.get("title"))
        if img is None:
            repairs[key] = {"attempts": int(rec.get("attempts") or 0) + 1,
                            "done": False, "t": now, "reason": "no_image"}
            print(f"[repair] #{mid}: still no product picture for {info['asin']} "
                  f"(attempt {repairs[key]['attempts']}/6)")
            continue
        caption, link = _channel_post(handle, mid, get)
        price, list_price = info.get("price"), info.get("list_price")
        disc = info.get("disc")
        if disc is None:
            disc = min(99, math.floor((1 - price / list_price) * 100)) \
                if price and list_price else 0
        card = _card(sc, img, disc, price, list_price, s)
        ok = bool(card and caption and edit_media(
            int(mid), card, caption, link, s.get("channel_handle", "")))
        repairs[key] = {"attempts": int(rec.get("attempts") or 0) + 1,
                        "done": ok, "t": now,
                        "reason": "ok" if ok else ("no_caption" if not caption
                                                    else "edit_failed")}
        if ok and str(mid) in (book.get("published") or {}):
            book["published"][str(mid)]["img"] = "amazon-repaired"
        print(f"[repair] #{mid}: {'picture fixed' if ok else 'media edit failed'} "
              f"(attempt {repairs[key]['attempts']}/6)")


# ---------- quality gate + price history (owner, Dec 22 2026) ----------
# 142 posts/day to 62 subscribers kills the channel: only the strongest
# deals go out (~20-30/day). A list-price discount alone proves nothing
# (the "was" price is often invented), so every price a source channel
# prints is recorded per product and the current price is judged against
# what we have actually seen: below the median / near the lowest observed
# is a real deal. Discount % is a weak signal only. A product with no
# history is "unproven" and needs a stronger discount AND saving to pass.
# Pacing: hourly + daily caps; over-cap and below-gate deals are discarded,
# never queued for a burst later.

def _quality_cfg(s):
    q = s.get("quality") or {}
    return q if q.get("enabled") else None


def _history_key(asin, title):
    if asin and not str(asin).startswith("grp:"):
        return str(asin)
    return "title:" + " ".join(_title_tokens(title)[:8])


def _seed_price_history(seen):
    """Seed history from what state already knows: last published price per
    ASIN (seen["asins"]) and per product signature (seen["products"])."""
    hist = seen.setdefault("price_history", {})
    for asin, rec in (seen.get("asins") or {}).items():
        if isinstance(rec, dict) and rec.get("price") and rec.get("t"):
            entry = hist.setdefault(str(asin), {"obs": []})
            if not entry["obs"]:
                entry["obs"] = [[float(rec["t"]), float(rec["price"])]]
    for asin, rec in (seen.get("products") or {}).items():
        if isinstance(rec, dict) and rec.get("price") and rec.get("t"):
            entry = hist.setdefault(str(asin), {"obs": []})
            obs = [float(rec["t"]), float(rec["price"])]
            if obs not in entry["obs"]:
                entry["obs"].append(obs)
    return hist


def _record_observation(seen, asin, title, price, now):
    if not price:
        return
    hist = seen.setdefault("price_history", {})
    entry = hist.setdefault(_history_key(asin, title),
                            {"tokens": _title_tokens(title), "obs": []})
    entry["tokens"] = _title_tokens(title)
    obs = entry.setdefault("obs", [])
    # same price re-seen within an hour is the same observation, not history
    if obs and abs(obs[-1][1] - float(price)) < 0.01 and now - obs[-1][0] < 3600:
        return
    obs.append([float(now), float(price)])
    del obs[:-60]


def _history_prices(seen, asin, title):
    """Previously observed prices for this product (by ASIN, else by a
    similar title signature), oldest first, current observation excluded
    by the caller recording only after scoring."""
    hist = seen.get("price_history") or {}
    entry = hist.get(_history_key(asin, title))
    if entry and entry.get("obs"):
        return [float(pr) for _t, pr in entry["obs"]]
    tokens = _title_tokens(title)
    if len(set(tokens)) >= 3:
        for rec in hist.values():
            if isinstance(rec, dict) and rec.get("obs") and \
                    _similar_product(tokens, rec.get("tokens")):
                return [float(pr) for _t, pr in rec["obs"]]
    return []


def quality_decision(s, seen, asin, title, price, list_price, condition,
                     seg_text, grouped):
    """(passes, score, label, reason). Score ranks deals; the gate decides.
    History beats list-price theatre: vs-median and vs-lowest observed are
    the strong signals, absolute saving next, discount % weakest."""
    q = _quality_cfg(s)
    if q is None:
        return True, 0.0, "off", "quality gate off"
    if grouped:
        m = re.search(r"(?:خصم|تخفيض)\s*(\d{1,3})\s*[%٪]", seg_text or "")
        pct = int(m.group(1)) if m else 0
        coupon = bool(re.search(r"كوبون|coupon|كود\s*خصم", seg_text or "", re.I))
        need = float(q.get("grouped_min_discount", 25))
        if pct >= need or coupon:
            return True, float(pct) + (20 if coupon else 0), "grouped", \
                f"grouped {pct}%{' +coupon' if coupon else ''}"
        return False, float(pct), "grouped", f"grouped only {pct}% (<{need:.0f})"
    if not price:
        return False, 0.0, "no_price", "no readable price, cannot verify"
    disc = (1 - price / list_price) * 100 if list_price and list_price > price else 0.0
    saving = (list_price - price) if list_price and list_price > price else 0.0
    hist = _history_prices(seen, asin, title)
    # weak signals only: discount % and saving can support, never prove
    score = disc * 0.3 + min(40.0, math.log10(saving + 1) * 12) if saving else disc * 0.3
    if condition:
        score += 5
    if len(hist) >= 2:
        ordered = sorted(hist)
        median = ordered[len(ordered) // 2] if len(ordered) % 2 else \
            (ordered[len(ordered) // 2 - 1] + ordered[len(ordered) // 2]) / 2
        lowest = ordered[0]
        vs_median = (1 - price / median) * 100 if median else 0.0
        vs_lowest = (price / lowest - 1) * 100 if lowest else 999.0
        score += max(0.0, vs_median) * 2 + (25 if vs_lowest <= 2 else 0)
        need_drop = float(q.get("history_min_drop_vs_median", 10))
        if vs_median >= need_drop:
            return True, score, "proven", \
                f"{vs_median:.0f}% below median seen ({median:.0f}), lowest {lowest:.0f}"
        if vs_lowest <= float(q.get("history_max_above_lowest", 5)) and \
                vs_median >= 5 and \
                (median - price) >= float(q.get("history_min_saving", 200)):
            return True, score, "proven", \
                f"near lowest seen ({lowest:.0f}), saving {saving:.0f}"
        return False, score, "proven", \
            f"only {vs_median:.0f}% vs median seen ({median:.0f}), lowest {lowest:.0f}"
    if len(hist) == 1:
        drop = (1 - price / hist[0]) * 100 if hist[0] else 0.0
        score += max(0.0, drop) * 2
        if drop >= float(q.get("history_min_drop_vs_median", 10)):
            return True, score, "proven", f"{drop:.0f}% below last seen ({hist[0]:.0f})"
    # no usable history: unproven — list discount must be strong AND the
    # saving real money, because either alone is easy to fake
    if disc >= float(q.get("unproven_min_discount", 50)) and \
            saving >= float(q.get("unproven_min_saving", 300)):
        return True, score, "unproven", f"unproven: {disc:.0f}% and saving {saving:.0f}"
    if disc >= float(q.get("min_discount", 40)) and \
            saving >= float(q.get("big_saving_egp", 1000)):
        return True, score, "unproven", f"unproven big saving: {disc:.0f}%, {saving:.0f}"
    return False, score, "unproven", \
        f"unproven: {disc:.0f}% saving {saving:.0f} not strong enough"


def _published_this_hour(book, tz, now):
    """Posts already published in the current Cairo clock hour, from the
    self-review registry (survives across runs)."""
    hour_start = datetime.fromtimestamp(now, tz).replace(
        minute=0, second=0, microsecond=0).timestamp()
    return sum(1 for rec in (book.get("published") or {}).values()
               if isinstance(rec, dict) and float(rec.get("t") or 0) >= hour_start)


# ---------- importance ranking + daily distribution (owner, Jan 2 2027) ----------
# Replaces open publishing: at most 30 posts/day, spread over the
# non-quiet hours, most important first. Importance points:
#   discount % (x0.5) + saving in EGP (log scale, capped)
#   + price drop vs observed history (x2, strongest signal)
#   + category weight (electronics/appliances > consumables)
# Quotas (Cairo): 07-12 one/hour, 13-23 two/hour, 00-01 one/hour
# = 6 + 22 + 2 = 30. Over-quota deals are deferred unread and retry
# on later runs until the normal age limit discards them.
_CATEGORY_WEIGHTS = [
    (12, ("شاشة", "تلفزيون", "لابتوب", "موبايل", "ايفون", "ثلاجة", "غسالة",
          "تكييف", "بلايستيشن", "تابلت", "ساعة ذكية")),
    (8, ("خلاط", "مكنسة", "اير فراير", "قلاية", "ميكروويف", "سماعة",
         "عجان", "سخان", "مروحة", "كاميرا")),
    (3, ("شوكولاتة", "قهوة", "شاي", "سناكس", "حفاضات", "مناديل", "شامبو")),
]

def _ranking_cfg(s):
    r = s.get("direct_ranking") or {}
    return r if r.get("enabled") else None

def importance_score(s, seen, asin, title, price, list_price, condition,
                     seg_text, grouped):
    if grouped:
        m = re.search(r"(?:خصم|تخفيض)\s*(\d{1,3})\s*[%٪]", seg_text or "")
        pct = int(m.group(1)) if m else 0
        coupon = bool(re.search(r"كوبون|coupon|كود\s*خصم", seg_text or "", re.I))
        return pct * 0.8 + (15 if coupon else 0)
    disc = (1 - price / list_price) * 100 if price and list_price and list_price > price else 0.0
    saving = (list_price - price) if price and list_price and list_price > price else 0.0
    score = disc * 0.5 + (min(45.0, math.log10(saving + 1) * 14) if saving else 0)
    if condition:
        score += 5
    hist = _history_prices(seen, asin, title) if price else []
    if hist:
        ordered = sorted(hist)
        median = ordered[len(ordered) // 2]
        drop = (1 - price / median) * 100 if median else 0.0
        score += max(0.0, drop) * 2 + (20 if price <= ordered[0] * 1.02 else 0)
    low = (title or "").lower()
    for weight, words in _CATEGORY_WEIGHTS:
        if any(w in low for w in words):
            score += weight
            break
    return score

def _hour_quota(r, hour):
    quotas = r.get("hourly_quotas") or {}
    if str(hour) in quotas:
        return int(quotas[str(hour)])
    if 13 <= hour <= 23:
        return 2
    if 7 <= hour <= 12 or hour in (0, 1):
        return 1
    return 0

def _published_today(book, tz, now):
    day_start = datetime.fromtimestamp(now, tz).replace(
        hour=0, minute=0, second=0, microsecond=0).timestamp()
    return sum(1 for rec in (book.get("published") or {}).values()
               if isinstance(rec, dict) and float(rec.get("t") or 0) >= day_start)



def run(sc, s, seen, ctx, fetch=None, resolver=None, sleep=time.sleep, now=None):
    """Read the lead channels once and publish what is new. Never raises a post's
    failure into the run: one bad post is logged and skipped.

    A source post is marked read (with its text hash) only when every deal in
    it has a known outcome — published, or terminally skipped. A deferred or
    failed deal leaves the post unread for the next run, with the finished
    deals recorded in book["done"] so a partial failure retries only the
    remainder. An edited post whose hash changed is reprocessed within the
    age limit; ASIN/fingerprint dedup still guards against a repost."""
    fetch = fetch or _fetch
    tz = ctx["tz"]
    book = seen.setdefault("leads", {"posts": {}, "asins": {}})
    book.setdefault("posts", {})
    book.setdefault("hashes", {})
    book.setdefault("done", {})
    seen.setdefault("asins", {})
    seen.setdefault("fps", {})
    seen.setdefault("products", {})
    quiet_held = book.setdefault("quiet_seen", {})    # legacy quiet-held posts (discarded)
    now = time.time() if now is None else now
    now_l = datetime.fromtimestamp(now, tz)
    # Quiet hours restored (owner, Dec 22 2026): 02:00-07:00 Cairo nothing
    # posts, and deals first seen then are discarded for good — marked read,
    # never queued for a morning burst.
    quiet_now = weekly.in_quiet_hours(now_l, s.get("quiet_hours"))
    _cleanup_book(book, seen, now)
    if _quality_cfg(s) or _ranking_cfg(s):
        _seed_price_history(seen)
    repair_known_posts(sc, s, book, now)
    repair_image_posts(sc, s, book, now)
    chans = list(dict.fromkeys(c for c in map(sc._norm_chan, s.get("lead_channels", [])) if c))
    max_age = float(s.get("direct_max_age_minutes", 90)) * 60
    per_run = int(s.get("direct_max_per_run", s.get("telegram_per_run", 10)))
    # One-time reprocess window (owner, Dec 23 2026): deals the quality gate
    # rejected earlier today were recorded as read, so forgetting today's
    # non-quiet read markers once lets them publish now that the gate is off
    # (dedup still blocks anything already on the channel, and the
    # pre-publish mistake review still applies). Quiet-hours discards stay
    # discarded. The window self-expires at direct_reprocess_until.
    repro_until = float(s.get("direct_reprocess_until") or 0)
    if repro_until and now < repro_until:
        max_age = max(max_age, float(s.get("direct_reprocess_max_age_minutes", 780)) * 60)
        per_run = max(per_run, int(s.get("direct_reprocess_per_run", 8)))
        if book.get("reprocess_done_for") != repro_until:
            since = float(s.get("direct_reprocess_since") or 0)
            cleared = 0
            for pid, t in list(book["posts"].items()):
                if not isinstance(t, (int, float)) or t < since:
                    continue
                read_l = datetime.fromtimestamp(t, tz)
                if weekly.in_quiet_hours(read_l, s.get("quiet_hours")):
                    continue
                book["posts"].pop(pid, None)
                book["hashes"].pop(pid, None)
                book["done"].pop(pid, None)
                cleared += 1
            book["reprocess_done_for"] = repro_until
            print(f"[direct] reprocess window: forgot {cleared} read markers "
                  f"from today so gate-rejected deals can publish")
    if "channel_asins" not in ctx:
        ctx["channel_asins"] = sc.channel_recent_asins(
            s.get("channel_preview") or s.get("channel_handle") or "Offerhunter2026",
            s.get("repost_hard_days", 2))
    posted_run, posted_keys, posted_sigs, failures, published = set(), set(), [], 0, 0
    posted_hashes = set()
    print(f"[direct] channels={chans} max_age={max_age / 60:.0f}min per_run={per_run}")
    all_candidates = []
    for ch in chans:
        try:
            if fetch is _fetch:
                posts = fetch(ch, max_age_minutes=max_age / 60,
                              max_pages=s.get("direct_fetch_max_pages", 5))
            else:
                posts = fetch(ch)
        except Exception as e:
            print(f"[direct] {ch}: {e}")
            continue
        candidates = []
        for p in posts:
            pid, phash = p["pid"], _post_hash(p)
            stored = _stored_hash(book, pid)
            if pid not in book["posts"]:
                candidates.append(p)
            elif stored is None:
                book["hashes"][pid] = {"h": phash, "t": now}
            elif stored != phash:
                candidates.append(p)
                sc.bump(ctx, "direct_edited_reprocess")
        print(f"[direct] {ch}: {len(posts)} posts read, {len(candidates)} new/edited")
        sc.bump(ctx, f"lead_read.{ch}", len(posts))
        sc.bump(ctx, f"lead_new.{ch}", len(candidates))
        all_candidates.extend(candidates)
    # Importance ranking (owner, Jan 2 2027): most important first.
    if _ranking_cfg(s) and not quiet_now:
        def _post_score(p):
            try:
                deals, _r = classify_posts(p["urls"], s, resolver)
                if not deals:
                    return -1.0
                segs = split_segments(p["lines"], deals)
                best = -1.0
                for deal, seg_lines in zip(deals, segs):
                    grouped = deal["kind"] == "grouped"
                    title = read_title(seg_lines) or fallback_title(seg_lines, grouped)
                    price, list_price, condition = read_price("\n".join(seg_lines))
                    if grouped:
                        price = list_price = condition = None
                    best = max(best, importance_score(
                        s, seen, deal["key"], title, price, list_price,
                        condition, "\n".join(seg_lines), grouped))
                return best
            except Exception:
                return -1.0
        all_candidates.sort(key=lambda p: (-_post_score(p), p["time"]))
    else:
        all_candidates.sort(key=lambda x: x["time"])
    for p in all_candidates:
        pid, phash = p["pid"], _post_hash(p)

        def mark_read():
            book["posts"][pid] = now
            book["hashes"][pid] = {"h": phash, "t": now}
            quiet_held.pop(pid, None)

        if quiet_now or pid in quiet_held:
            # discard permanently: no posting in quiet hours and no
            # backlog afterwards (legacy quiet-held posts included)
            sc.bump(ctx, "direct_skip_quiet")
            mark_read()
            continue
        if p["time"] and now - p["time"] > max_age:
            sc.bump(ctx, "direct_skip_old")
            mark_read()
            continue
        try:
            deals, reasons = classify_posts(p["urls"], s, resolver)
            if not deals:
                sc.bump(ctx, "direct_skip_no_product")
                print(f"[direct] {pid}: no product link ({', '.join(sorted(reasons)) or 'none'})")
                mark_read()
                continue
            if len(deals) > 1:
                sc.bump(ctx, "direct_split", len(deals))
            segments = split_segments(p["lines"], deals)
            if _ranking_cfg(s) and len(deals) > 1:
                def _seg_score(ds):
                    deal, seg_lines = ds
                    grouped = deal["kind"] == "grouped"
                    title = read_title(seg_lines) or fallback_title(seg_lines, grouped)
                    price, list_price, condition = (None, None, None) if grouped else read_price("\n".join(seg_lines))
                    return -importance_score(s, seen, deal["key"], title, price,
                                             list_price, condition,
                                             "\n".join(seg_lines), grouped)
                paired = sorted(zip(deals, segments), key=_seg_score)
                deals = [d for d, _sg in paired]
                segments = [sg for _d, sg in paired]
            complete = True
            for deal, seg_lines in zip(deals, segments):
                grouped = deal["kind"] == "grouped"
                asin = deal["key"]          # dedup key: ASIN, or grp:<hash>
                seg_text = "\n".join(seg_lines)
                seg_hash = hashlib.sha1(
                    (asin + "\n" + seg_text + "\n" + str(deal.get("url") or ""))
                    .encode("utf-8", "replace")).hexdigest()[:16]
                if _done_seg(book, pid, asin) == seg_hash:
                    continue                # this exact deal already has an outcome
                title = read_title(seg_lines) or fallback_title(seg_lines, grouped)
                price, list_price, condition = read_price(seg_text)
                if grouped:
                    # no single price speaks for a collection; per-item prices stay
                    # in the description lines, the card carries no invented price
                    price = list_price = condition = None
                if not title:
                    sc.bump(ctx, "direct_skip_no_title")
                    print(f"[direct] {pid}: {asin} has no readable name -> skipped")
                    _record_done(book, pid, asin, seg_hash, price, now)
                    continue
                # a conditional price (coupon / card / quantity / installment /
                # starting-from) is shown WITH its condition in the caption
                if failures >= 3:
                    complete = False        # not tried: read again next run
                    break
                if published >= per_run:
                    complete = False
                    sc.bump(ctx, "direct_deferred_run_cap")
                    break
                now_l = datetime.fromtimestamp(now, tz)
                q = _quality_cfg(s)
                if q:
                    passes, qscore, qlabel, qreason = quality_decision(
                        s, seen, asin, title, price, list_price,
                        condition, seg_text, grouped)
                    _record_observation(seen, asin, title, price, now)
                    if not passes:
                        sc.bump(ctx, "direct_skip_quality")
                        print(f"[direct] {pid}: {asin} below quality gate "
                              f"({qreason}) -> discarded")
                        _record_done(book, pid, asin, seg_hash, price, now)
                        continue
                    daily_cap = min(int(s["max_alerts_per_day"]),
                                    int(q.get("daily_cap", 30)))
                    if ctx["base_tg"] + ctx["tg_added"] >= daily_cap:
                        sc.bump(ctx, "direct_skip_daily_cap")
                        print(f"[direct] {pid}: {asin} daily cap "
                              f"{daily_cap} reached -> discarded, not queued")
                        _record_done(book, pid, asin, seg_hash, price, now)
                        continue
                    hourly_cap = int(q.get("hourly_cap", 2))
                    if max(_published_this_hour(book, tz, now), published) >= hourly_cap:
                        sc.bump(ctx, "direct_skip_hourly_cap")
                        print(f"[direct] {pid}: {asin} hourly cap "
                              f"{hourly_cap} reached -> discarded, not queued")
                        _record_done(book, pid, asin, seg_hash, price, now)
                        continue
                    print(f"[direct] {pid}: {asin} quality {qlabel} "
                          f"score={qscore:.0f} ({qreason})")
                elif ctx["base_tg"] + ctx["tg_added"] >= s["max_alerts_per_day"]:
                    complete = False
                    sc.bump(ctx, "direct_deferred_daily_cap")
                    break
                rank = _ranking_cfg(s)
                if rank:
                    _record_observation(seen, asin, title, price, now)
                    daily_cap = int(rank.get("daily_cap", 30))
                    today = max(_published_today(book, tz, now),
                                ctx["base_tg"] + ctx["tg_added"])
                    quota = _hour_quota(rank, now_l.hour)
                    this_hour = max(_published_this_hour(book, tz, now), published)
                    if today >= daily_cap or this_hour >= quota:
                        complete = False
                        sc.bump(ctx, "direct_deferred_ranking_quota")
                        print(f"[direct] {pid}: {asin} deferred by ranking quota "
                              f"(today {today}/{daily_cap}, hour {now_l.hour} "
                              f"{this_hour}/{quota}) -> waits for a later slot")
                        break
                    print(f"[direct] {pid}: {asin} importance "
                          f"{importance_score(s, seen, asin, title, price, list_price, condition, seg_text, grouped):.0f}")
                prev = (seen.get("asins") or {}).get(asin)
                ref_price = price if price is not None else (prev or {}).get("price")
                held = bool(prev) and sc.repost_blocked(prev.get("price"), prev.get("t"),
                                                        ref_price or 0, s)
                on_channel = (not grouped and asin in (ctx.get("channel_asins") or {})
                              and (not prev or held))
                dup_key = (_norm(title).strip(), price)
                if price is not None and dup_key in posted_keys:
                    sc.bump(ctx, "direct_skip_duplicate_caption")
                    print(f"[direct] {pid}: same title+price already posted this run")
                    _record_done(book, pid, asin, seg_hash, price, now)
                    continue
                fp = _fingerprint(sc, title, price) if price is not None and not grouped else None
                fp_recent = bool(fp) and float(seen["fps"].get(fp) or 0) > \
                    now - float(s.get("repost_after_days", 1)) * 86400
                if asin in posted_run or held or on_channel:
                    sc.bump(ctx, "skip_on_channel")
                    print(f"[direct] {asin}: already on the channel inside the repost window")
                    _record_done(book, pid, asin, seg_hash, price, now)
                    continue
                if fp_recent:
                    sc.bump(ctx, "direct_skip_fingerprint")
                    print(f"[direct] {asin}: same title+price already posted (fingerprint)")
                    _record_done(book, pid, asin, seg_hash, price, now)
                    continue
                # same product from another channel under another
                # ASIN/variant, reworded title or slightly different
                # price: one post only (owner, Dec 22 2026)
                dup_sig = None if grouped else _duplicate_product(
                    seen, posted_sigs, title, price, s, now)
                if dup_sig is not None:
                    sc.bump(ctx, "direct_skip_duplicate_product")
                    print(f"[direct] {asin}: same product already posted "
                          f"({' '.join(dup_sig.get('tokens') or [])[:60]})")
                    _record_done(book, pid, asin, seg_hash, price, now)
                    continue
                link = deal["link"] or _product_link(sc, asin, s, deal.get("url"))
                if list_price and price and list_price <= price:
                    list_price = None   # a "was" price at/below today's is an error, drop it
                caption = caption_for(sc, s, title, price, list_price,
                                      read_specs(seg_lines, title, price, list_price, condition)
                                      if s.get("direct_specs", True) else None,
                                      read_reference(seg_text) if not grouped else None,
                                      condition, grouped)
                caption, _issues = clean_caption(caption, grouped)
                review = pre_publish_issues(
                    caption, grouped, title, price, list_price, link,
                    clean_issues=_issues, source_channels=chans)
                if grouped and not review:
                    # 5084/5085: the same collection caption went out twice
                    # under two grouped keys (one extra ASIN in the link);
                    # the caption hash is the identity readers see
                    _ch = _caption_fp(caption)
                    _reg = book.get("published") or {}
                    if _ch in posted_hashes or any(
                            isinstance(r, dict) and r.get("hash") == _ch
                            and now - float(r.get("t") or 0) < 2 * 86400
                            for r in _reg.values()):
                        review = ["grouped_duplicate_caption"]
                if review:
                    sc.bump(ctx, "direct_skip_review")
                    print(f"[direct] {pid}: {asin} held by pre-publish review "
                          f"({', '.join(review)}) -> not published")
                    _record_done(book, pid, asin, seg_hash, price, now)
                    continue
                card, img_kind, disc = None, "none", 0
                text_only = pid.split("/")[0].lower() in {
                    str(c).lstrip("@").lower()
                    for c in (s.get("direct_text_only_channels") or [])}
                if not sc.DRY_RUN and not text_only:
                    disc = min(99, math.floor((1 - price / list_price) * 100)) \
                        if price and list_price else 0
                    img = None
                    if len(deals) > 1 and not grouped:
                        # split product: its own Amazon picture first. If
                        # Amazon serves none, the source post's picture is
                        # still better than our logo placeholder (owner,
                        # Dec 23 2026); the card cover-zooms past the
                        # source corner logo.
                        img = amazon_image(sc, asin, s)
                        if img is not None:
                            img_kind = "amazon"
                            sc.bump(ctx, "direct_image_ok")
                        else:
                            img = source_image(sc, p.get("photo"), s)
                            if img is not None:
                                img_kind = "source-split"
                                sc.bump(ctx, "direct_image_source_split")
                            else:
                                sc.bump(ctx, "direct_image_none")
                    else:
                        img = source_image(sc, p.get("photo"), s)
                        if img is not None:
                            img_kind = "source"
                            # _cover zooms 10% past the full-picture fit,
                            # anchored top-right (owner, Dec 22 2026).
                            sc.bump(ctx, "direct_image_source")
                        elif not grouped:
                            img = amazon_image(sc, asin, s)
                            img_kind = "amazon" if img is not None else "none"
                            sc.bump(ctx, "direct_image_ok" if img is not None
                                    else "direct_image_none")
                        else:
                            # grouped: no source picture -> try Amazon's
                            # picture for an ASIN named in the collection
                            # link before holding the post
                            for cand in re.findall(
                                    r"\bB[0-9A-Z]{9}\b",
                                    str(deal.get("url") or ""))[:3]:
                                img = amazon_image(sc, cand, s)
                                if img is not None:
                                    break
                            img_kind = "amazon" if img is not None else "none"
                            sc.bump(ctx, "direct_image_ok" if img is not None
                                    else "direct_image_none")
                    if img_kind == "none":
                        # Owner, Jan 2 2027 (post 5133 went out with the
                        # channel logo): no real product picture after
                        # every fetch attempt -> hold, never publish the
                        # logo card. Not recorded done and the source post
                        # stays unread (complete=False), so later runs
                        # retry the picture until the age limit discards
                        # it like any other stale deal.
                        holds = book.setdefault("image_holds", {})
                        hkey = f"{pid}|{asin}"
                        prev_hold = holds.get(hkey) or {}
                        holds[hkey] = {
                            "reason": "no_product_image", "asin": asin,
                            "title": title, "t": now,
                            "tries": int(prev_hold.get("tries") or 0) + 1}
                        sc.bump(ctx, "direct_hold_no_image")
                        print(f"[direct] {pid}: {asin} held: no product "
                              f"image after all fetch attempts "
                              f"(reason=no_product_image, "
                              f"try {holds[hkey]['tries']}) -> not "
                              f"published, retry next run")
                        complete = False
                        continue
                    card = _card(sc, img, disc, price, list_price, s)
                try:
                    mode = sc.send_deal(caption, None, card, link,
                                        s.get("channel_handle", ""))
                except Exception as e:
                    failures += 1
                    complete = False
                    print(f"[direct] {pid}: {asin} send raised {str(e)[:90]} -> retry")
                    continue
                print(f"[post][telegram] {asin} mode={mode} | {title[:60]} | {pid}")
                if sc.DRY_RUN:
                    ctx["posted_new"]["telegram"][asin] = weekly._iso(now_l)
                    ctx["tg_added"] += 1
                    posted_run.add(asin); posted_keys.add(dup_key); posted_hashes.add(_caption_fp(caption))
                    if not grouped:
                        posted_sigs.append({"tokens": _title_tokens(title),
                                            "price": price, "t": now})
                    _record_done(book, pid, asin, seg_hash, price, now)
                    published += 1
                    continue
                if mode in ("failed", "none"):
                    failures += 1
                    complete = False        # nothing went out: try again next run
                    continue
                posted_run.add(asin); posted_keys.add(dup_key); posted_hashes.add(_caption_fp(caption))
                _record_done(book, pid, asin, seg_hash, price, now)
                if not grouped:
                    sig = {"tokens": _title_tokens(title), "price": price,
                           "t": now, "asin": asin}
                    posted_sigs.append(sig)
                    seen["products"][asin] = sig
                if fp:
                    seen["fps"][fp] = now
                seen["asins"][asin] = {"price": price if price is not None else 1.0,
                                       "t": time.time()}
                sc.save_seen(seen)          # remember at once, even if the run dies later
                sc.bump(ctx, f"lead_published.{pid.split('/')[0]}")
                sc.bump(ctx, "direct_grouped" if grouped else "direct_single")
                ctx["posted_new"]["telegram"][asin] = weekly._iso(now_l)
                ctx["tg_added"] += 1
                published += 1
                print(f"[direct] {pid}: published #{sc.LAST_SENT.get('message_id')}")
                _mid = sc.LAST_SENT.get("message_id")
                _register_published(book, _mid, fp, caption, now, extra={
                    "asin": asin, "img": img_kind, "link": link,
                    "price": price, "list_price": list_price, "disc": disc})
                (book.get("image_holds") or {}).pop(f"{pid}|{asin}", None)
                self_review(sc, s, book, _mid, caption, link, grouped, fp, now)
                sc.save_seen(seen)
                facebook_mirror(sc, s, ctx, asin, title, price, list_price, link, caption, card)
                lo, hi = s.get("direct_delay_between_posts") or s.get("delay_between_posts", [15, 15])
                sleep(random.uniform(lo, hi))
            if complete:
                mark_read()
            else:
                book["posts"].pop(pid, None)   # retry the remainder next run
        except Exception as e:
            failures += 1
            book["posts"].pop(pid, None)
            print(f"[direct] {pid}: {str(e)[:120]} -> left unread for next run")

    print(f"[direct] published {published} posts this run")
    return published
