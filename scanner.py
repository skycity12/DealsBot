#!/usr/bin/env python3
"""Amazon.eg deal scanner: scans listing/search pages and alerts on huge
discounts or suspiciously low prices (possible pricing errors)."""
import json
import math
import os
import random
import re
import sys
import time
import traceback
import unicodedata
from collections import Counter
from datetime import datetime, timedelta, timezone
from pathlib import Path

import requests
from bs4 import BeautifulSoup

BASE = Path(__file__).parent
CONFIG_FILE = BASE / "scanner_config.json"
SEEN_FILE = Path(os.environ.get("SEEN_FILE") or (BASE / "seen.json"))
# Extra read-only seen files (e.g. the other workflow's), so a deal posted by
# the Amazon scan is never reposted by the leads run and vice versa.
SEEN_EXTRA = [Path(x.strip()) for x in (os.environ.get("SEEN_EXTRA") or "").split(",") if x.strip()]

from html import escape as html_escape
from io import BytesIO
from urllib.parse import parse_qs, quote, urlencode, urlparse

from PIL import Image, ImageDraw, ImageFont

import amazon_verify
import botstate
import categories as cats
import collection
import offers
import precheck
import facebook_formatter as fbf
import facebook_publisher as fbp
try:
    import leads          # optional: only needed when settings.lead_channels is used
except ImportError:
    leads = None
import direct
import promos
import shortlink
import splitter
import weekly

TOKEN = os.environ.get("TELEGRAM_BOT_TOKEN")
CHAT_ID = os.environ.get("TELEGRAM_CHAT_ID")          # optional private copy
CHANNEL_ID = os.environ.get("TELEGRAM_CHANNEL_ID")    # e.g. @my_deals_channel
DOMAIN = "https://www.amazon.eg"
DRY_RUN = True   # global lock; main() sets it from settings.dry_run (default: locked)

HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/124.0 Safari/537.36"
    ),
    "Accept-Language": "ar-EG,ar;q=0.9,en-US;q=0.8,en;q=0.7",
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
}


def parse_price(text):
    """A price as a float, whichever separator style wrote it.

    A comma is a decimal comma when it is not a thousands separator:
    "12,50" is 12.50, while "1,234" and "1,234.50" keep their thousands.
    The mirror image ("1.234,50") works too, as do the Arabic separators.
    """
    if not text:
        return None
    cleaned = (str(text).replace("\u066b", ".").replace("\u066c", ","))
    cleaned = re.sub(r"[^\d.,]", "", cleaned).strip(".,")
    if not cleaned:
        return None
    if "," in cleaned and "." in cleaned:
        # the last separator is the decimal one, the other groups thousands
        if cleaned.rfind(",") > cleaned.rfind("."):
            cleaned = cleaned.replace(".", "").replace(",", ".")
        else:
            cleaned = cleaned.replace(",", "")
    elif "," in cleaned:
        if re.fullmatch(r"\d{1,3}(,\d{3})+", cleaned):
            cleaned = cleaned.replace(",", "")          # 1,234 / 12,500: thousands
        elif cleaned.count(",") == 1:
            cleaned = cleaned.replace(",", ".")         # 12,50: decimal comma
        else:                                           # 1,234,56: last comma is decimal
            head, _, tail = cleaned.rpartition(",")
            cleaned = head.replace(",", "") + "." + tail
    elif cleaned.count(".") > 1:
        head, _, tail = cleaned.rpartition(".")
        cleaned = head.replace(".", "") + "." + tail
    try:
        return float(cleaned)
    except ValueError:
        return None


SPONSORED_PREFIX = re.compile(r"^\s*(الإعلان المدعوم|إعلان مدعوم|Sponsored Ad|Sponsored)\s*[-–:|]*\s*", re.I)


def clean_title(title):
    """Amazon prefixes sponsored results with 'الإعلان المدعوم - ': not part of the product name."""
    return SPONSORED_PREFIX.sub("", title or "").strip()


def parse_cards(html):
    """Extract (asin, title, price, list_price) from a search/listing page."""
    soup = BeautifulSoup(html, "html.parser")
    items = []
    for card in soup.select("div[data-asin]"):
        asin = (card.get("data-asin") or "").strip()
        if not asin:
            continue
        price_el = card.select_one(
            'span.a-price:not([data-a-strike="true"]) span.a-offscreen'
        )
        list_el = card.select_one('span.a-price[data-a-strike="true"] span.a-offscreen')
        price = parse_price(price_el.get_text()) if price_el else None
        list_price = parse_price(list_el.get_text()) if list_el else None
        if not price:
            continue
        title_el = card.select_one("h2")
        img_el = card.select_one("img.s-image") or card.select_one("img")
        # Amazon's search h2 is sometimes just the brand ("كاسيو"); the image alt
        # and the h2's aria-label usually hold the full product name. Keep the longest.
        candidates = []
        if title_el:
            candidates.append(title_el.get_text(" ", strip=True))
            candidates.append((title_el.get("aria-label") or "").strip())
        if img_el:
            candidates.append((img_el.get("alt") or "").strip())
        title = clean_title(max(candidates, key=len, default="")) or asin
        image = img_el.get("src") if img_el else None
        items.append((asin, title, price, list_price, image))
    return items


SESSION = requests.Session()
SESSION.headers.update(
    {
        **HEADERS,
        "Accept-Encoding": "gzip, deflate",
        "Upgrade-Insecure-Requests": "1",
        "Sec-Fetch-Dest": "document",
        "Sec-Fetch-Mode": "navigate",
        "Sec-Fetch-Site": "none",
        "Sec-Fetch-User": "?1",
        "Cache-Control": "max-age=0",
    }
)


def fetch_page(url, retries=4):
    """GET with retries: Amazon often answers 503/429 to bursts of requests."""
    last = None
    retry_after_503 = False
    for attempt in range(retries):
        try:
            r = SESSION.get(url, timeout=30)
        except requests.RequestException as e:
            last = f"network error: {e}"
            if retry_after_503:
                break
        else:
            if r.status_code == 200:
                if amazon_verify.looks_blocked(r.text):
                    raise PageBlocked("CAPTCHA (blocked)")
                return r.text
            else:
                last = f"HTTP {r.status_code}"
                if r.status_code in (403, 429):
                    raise PageBlocked(last)
                if r.status_code == 503:
                    if (r.headers.get("Retry-After") or amazon_verify.looks_blocked(r.text)
                            or retry_after_503):
                        raise PageBlocked(last)
                    retry_after_503 = True  # one retry for an unmarked 503, never a third
                    if attempt == retries - 1:
                        raise PageBlocked(last)
                elif retry_after_503 or r.status_code not in (500, 502, 504):
                    break  # not worth retrying (404 etc.)
        if attempt < retries - 1:
            wait = (2 ** attempt) * 8 + random.uniform(2, 8)  # ~10s, ~22s, ~40s
            print(f"   retry {attempt + 1} after {wait:.0f}s ({last})")
            time.sleep(wait)
    raise RuntimeError(last)


CHANNEL_POST_URL = "https://t.me/s/{}"
TG_UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
         "(KHTML, like Gecko) Chrome/120.0 Safari/537.36")


def blocked_error(e):
    """A page that answered with a block or overload."""
    msg = str(e)
    return isinstance(e, PageBlocked) or any(x in msg for x in ("CAPTCHA", "HTTP 403", "HTTP 429", "HTTP 503"))


def channel_recent_asins(handle, days, pages=2):
    """ASINs the public channel already shows inside the repost window.

    seen.json is the first line of defence, but a run that cannot push its memory
    leaves no trace there and two workflows can race, so the channel itself is
    the one place a published post is certain (duplicates on Dec 10 2026 came
    from a memory push that failed four times). Read-only: the same public page
    anyone can open."""
    out = {}
    cutoff = time.time() - max(float(days or 0), 0) * 86400
    name = str(handle or "Offerhunter2026").lstrip("@")
    # t.me/s/<name> is case-sensitive: the wrong case answers with the "Contact"
    # page (HTTP 200, no posts at all), which would silently disable this guard.
    names = [name]
    if name.lower() != name:
        names.append(name.lower())
    for name in names:
        url = CHANNEL_POST_URL.format(name)
        for _ in range(max(1, pages)):
            try:
                r = requests.get(url, headers={"User-Agent": TG_UA}, timeout=20)
            except Exception as e:      # never let this guard take a run down
                print(f"[channel] {name}: {e}")
                return out
            if r.status_code != 200:
                print(f"[channel] {name}: HTTP {r.status_code}")
                return out
            ids = []
            try:
                blocks = re.split(r'(?=data-post=")', r.text)[1:]
            except Exception as e:
                print(f"[channel] {name}: unreadable page ({e})")
                return out
            for block in blocks:
                m = re.match(r'data-post="[^/"]+/(\d+)"', block)
                if not m:
                    continue
                ids.append(int(m.group(1)))
                dt = re.search(r'datetime="([^"]+)"', block)
                t = 0.0
                if dt:
                    try:
                        t = datetime.fromisoformat(
                            dt.group(1).replace("Z", "+00:00")).timestamp()
                    except ValueError:
                        t = 0.0
                if t and t < cutoff:
                    continue
                for a in re.findall(r'/dp/([A-Z0-9]{10})', block):
                    out[a] = max(out.get(a, 0.0), t)
            if not ids:
                print(f"[channel] {name}: no posts on the page (wrong handle?)")
                break
            if _ + 1 < max(1, pages):
                url = CHANNEL_POST_URL.format(name) + f"?before={min(ids)}"
        if out:
            return out
    return out


def on_channel_recently(d, ch_asins, seen, s):
    """True when this post's ASIN (or any ASIN of its bundle) is already on the
    channel inside the repost window and the price has not dropped enough to
    justify a repost. Independent of the repo memory, so a lost memory push or a
    second workflow cannot put the same product out twice."""
    items = [it["asin"] for it in (BUNDLES.get(d["asin"]) or {}).get("items", [])]
    hits = [a for a in items if a in ch_asins]
    if not hits and d["asin"] in ch_asins:
        hits = [d["asin"]]
    if not hits:
        return False
    prev = (seen.get("asins") or {}).get(d["asin"]) or {}
    if prev and not repost_blocked(prev.get("price"), prev.get("t"), d["price"], s):
        return False   # the window is over, or a real drop earns the repost
    return True


AMAZON_NAME = r"(amazon|أمازون|امازون)"
SOLD_BY = r"(sold by|يباع بواسطة|تباع بواسطة|البائع)"


def seller_is_amazon(html):
    """True if the product page says the seller is Amazon itself
    (not just 'fulfilled by Amazon'). None if it can't be determined."""
    soup = BeautifulSoup(html, "html.parser")
    link = soup.select_one("#sellerProfileTriggerId")
    if link:
        return bool(re.search(AMAZON_NAME, link.get_text(), re.I))
    parts = []
    for sel in (
        "#merchantInfoFeature_feature_div",
        "#merchant-info",
        "#tabular-buybox",
        "#shipsFromSoldByInsideBuyBox_feature_div",
    ):
        parts += [el.get_text(" ", strip=True) for el in soup.select(sel)]
    blob = re.sub(r"[ً-ْ]", "", " ".join(parts))  # drop Arabic diacritics
    if not blob.strip():
        return None
    return bool(re.search(SOLD_BY + r"[^A-Za-z؀-ۿ]{0,6}" + AMAZON_NAME, blob, re.I))


SHIPS_FROM = (
    r"(ships from|shipped by|fulfilled by|يشحن من|الشحن من|يتم الشحن من|"
    r"تشحن من|شحن من|يتم الشحن بواسطة|الشحن بواسطة|شحن بواسطة)"
)
# Arabic/English word that sits between "ships from" and the name:
# "الشحن من قبل Amazon" (shipped by Amazon) is the same as "الشحن من Amazon".
SHIP_CONNECTOR = r"(?:\s*(?:قبل|بواسطة|عن طريق|by|via))?"


def _buybox_blob(soup):
    parts = []
    for sel in (
        "#merchantInfoFeature_feature_div",
        "#merchant-info",
        "#tabular-buybox",
        "#shipsFromSoldByInsideBuyBox_feature_div",
        "#fulfillerInfoFeature_feature_div",
    ):
        parts += [el.get_text(" ", strip=True) for el in soup.select(sel)]
    return re.sub(r"[ً-ْ]", "", " ".join(parts))  # drop Arabic diacritics


def _seller_name(soup):
    """Name of the (third-party) seller, or None if it can't be read."""
    link = soup.select_one("#sellerProfileTriggerId")
    if link and link.get_text(strip=True):
        return link.get_text(" ", strip=True)
    for row in soup.select("#tabular-buybox .tabular-buybox-container"):
        label = row.select_one(".tabular-buybox-label")
        value = row.select_one(".tabular-buybox-text")
        if label and value and re.search(SOLD_BY, label.get_text(" ", strip=True), re.I):
            return value.get_text(" ", strip=True) or None
    return None


class PageBlocked(Exception):
    """Amazon served a robot-check/captcha page (HTTP 200, fake content)."""


def fulfillment_info(html):
    """What the product page says about who SELLS and who SHIPS the item.
    Returns {"amazon_sold": bool|None, "seller": str|None,
             "shipped_by_amazon": bool|None}. None = couldn't be determined.
    Raises PageBlocked when Amazon served a robot-check page.

    Two layers: the structured buybox selectors (precise when the layout
    matches) plus amazon_verify's full-page phrase match, which survives
    Amazon moving/renaming the buybox containers - the Nov 23 outage: every
    page fetched fine, no container matched, every deal skipped 'not shipped
    by Amazon (or unknown)'."""
    verdict = amazon_verify.classify_product_page(html)
    if verdict.blocked:
        raise PageBlocked(verdict.reason)
    amazon_sold = seller_is_amazon(html)
    soup = BeautifulSoup(html, "html.parser")
    blob = _buybox_blob(soup)
    if re.search(SHIPS_FROM + SHIP_CONNECTOR + r"[^A-Za-z؀-ۿ]{0,6}" + AMAZON_NAME, blob, re.I):
        shipped = True            # structured buybox says Amazon ships
    elif re.search(SHIPS_FROM, blob, re.I):
        shipped = False           # a "ships from" line exists and it isn't Amazon
    elif verdict.verdict == "amazon":
        shipped = True            # full-page phrase match (buybox moved/renamed)
    elif verdict.verdict == "third_party":
        shipped = False
    else:
        shipped = None            # no shipping info at all -> unknown
    if amazon_sold is True:
        shipped = True            # Amazon sells it, so Amazon ships it
    # what the page actually said, for the log: a skip must be explainable
    m = re.search(SHIPS_FROM + r"[^\n]{0,40}", blob, re.I)
    evidence = (f"buybox: '{m.group(0).strip()[:60]}'" if m
                else f"no ships-from line in the buybox; page check: {verdict.verdict} ({verdict.reason})")
    return {
        "amazon_sold": amazon_sold,
        "seller": None if amazon_sold else (_seller_name(soup) or verdict.seller),
        "shipped_by_amazon": shipped,
        "evidence": evidence,
    }


def cached_fulfillment(cand, s):
    """Fulfillment verdict already stored in bot_state from an earlier run.
    Reusing it is what keeps the bot from hammering /dp/ pages every run (the
    hammering is what gets it blocked). An item is re-checked only after it
    stops appearing in the search results for `recheck_seller_days`
    (last_seen stops being refreshed), so a seller change is picked up."""
    if not cand or not cand.get("verified"):
        return None
    if cand.get("shipped_by_amazon") is None:
        return None
    # Age of the VERDICT itself (verified_at, written only when the product page
    # was really fetched). last_seen cannot be used: weekly.touch() refreshes it
    # just before this call, so the age was always ~0 and a verdict never expired.
    if not cand.get("verified_at"):
        # legacy entry from before verified_at existed: start its clock now
        # (spreads re-checks over the week instead of one big burst)
        cand["verified_at"] = datetime.now(timezone.utc).isoformat(timespec="seconds")
    if not _recent_iso(cand.get("verified_at"), s.get("recheck_seller_days", 7)):
        return None
    return {
        "amazon_sold": cand.get("amazon_sold"),
        "seller": cand.get("seller"),
        "shipped_by_amazon": cand.get("shipped_by_amazon"),
    }


UNAVAILABLE_TEXT = ("Currently unavailable", "غير متوفر حالياً")
UNAVAILABLE_BLOCKS = ("#availability", "#availability_feature_div",
                      "#availabilityInsideBuyBox_feature_div", "#buybox", "#desktop_buybox")


def page_unavailable(html):
    """True only when the buybox says the item cannot be bought right now.

    Scoped to the availability / buybox blocks on purpose. The old check matched
    the phrases anywhere in the page, so a customer review saying
    "غير متوفر حالياً" marked a buyable product unavailable and dropped it for
    good. A page without an availability block now answers False: unknown is not
    a reason to drop, the price/card check decides that.
    """
    soup = BeautifulSoup(html or "", "html.parser")
    if soup.select_one("#outOfStock"):
        return True
    for sel in UNAVAILABLE_BLOCKS:
        for block in soup.select(sel):
            text = block.get_text(" ", strip=True)
            if any(m in text for m in UNAVAILABLE_TEXT):
                return True
    return False


def page_price(html):
    """Current price shown on the product page (None if not readable)."""
    soup = BeautifulSoup(html, "html.parser")
    for sel in (
        ".priceToPay .a-offscreen",
        "#corePrice_feature_div .priceToPay .a-offscreen",
        "#corePriceDisplay_desktop_feature_div .priceToPay .a-offscreen",
        # layouts without .priceToPay (phones, some variant pages): the main price
        # block only, never the strike-through list price or other widgets
        "#corePrice_feature_div .a-price:not(.a-text-price) .a-offscreen",
        "#corePriceDisplay_desktop_feature_div .a-price:not(.a-text-price) .a-offscreen",
        "#apex_desktop .a-price:not(.a-text-price) .a-offscreen",
        "#price_inside_buybox",
        "#priceblock_ourprice",
        "#priceblock_dealprice",
    ):
        el = soup.select_one(sel)
        if el:
            p = parse_price(el.get_text())
            if p:
                return p
    return None


def page_price_debug(html):
    """One line saying why no price was found (what the page has instead)."""
    soup = BeautifulSoup(html or "", "html.parser")
    av = soup.select_one("#availability")
    return (
        f"corePrice={'y' if soup.select_one('#corePrice_feature_div') else 'n'} "
        f"apex={'y' if soup.select_one('#apex_desktop') else 'n'} "
        f"buybox={'y' if soup.select_one('#buybox') else 'n'} "
        f"a-price={len(soup.select('.a-price'))} "
        f"addToCart={'y' if soup.select_one('#add-to-cart-button') else 'n'} "
        f"availability={(av.get_text(' ', strip=True)[:60] if av else '-')!r}"
    )


def page_title(html):
    """Full product name from a product page (#productTitle)."""
    el = BeautifulSoup(html, "html.parser").select_one("#productTitle")
    return el.get_text(" ", strip=True) if el else None


def page_asin(html):
    """The ASIN the fetched product page is showing (None when the page does not say).

    A listing with several sizes/packs keeps one variant selected in the buybox, and
    that selection is not always the ASIN we asked for: on 9 Dec the Imtenan 750 g
    page served the price of a bigger pack (91.80) instead of its own 75.25. The
    price on the page is only usable when the page is the product we asked about."""
    soup = BeautifulSoup(html or "", "html.parser")
    for sel, attr in (("input#ASIN", "value"), ("input[name=ASIN]", "value")):
        el = soup.select_one(sel)
        if el and el.get(attr):
            return el.get(attr).strip().upper()
    el = soup.select_one('link[rel=canonical]')
    if el and el.get("href"):
        m = re.search(r"/(?:dp|gp/product)/([A-Z0-9]{10})", el["href"], re.I)
        if m:
            return m.group(1)
    return None


def product_card(html, asin):
    """(asin, title, price, list_price, image) read from a product page, or None."""
    soup = BeautifulSoup(html, "html.parser")
    title, price = page_title(html), page_price(html)
    if not title or not price:
        return None
    list_price = None
    for sel in (".basisPrice .a-offscreen", "span.a-price.a-text-price .a-offscreen", "#listPrice"):
        el = soup.select_one(sel)
        if el:
            lp = parse_price(el.get_text())
            if lp:
                list_price = lp
                break
    img = soup.select_one("#landingImage")
    image = (img.get("data-old-hires") or img.get("src")) if img else None
    if not image:
        og = soup.select_one('meta[property="og:image"]')
        image = og.get("content") if og else None
    return (asin, title, price, list_price, image or "")


LEAD_FALLBACK = {}   # asin -> seller info, for leads priced from the AzDealsEG post itself
BUNDLES = {}         # "A+B+C" (sorted) -> bundle card info, for posts naming several ASINs
BUNDLE_MAX_ITEMS = 4     # owner, Dec 9 2026: a multi-product post carries at most four
BUNDLE_FAMILY_WORDS = 3  # every title sharing a prefix this long = one product, not a bundle
BUNDLE_FAMILY_SHARE = 0.4  # one product line covering this much of the list = variants
# a short label must never end on one of these: it reads as a cut sentence
DANGLING_WORDS = {"من", "مع", "في", "على", "برائحة", "بنكهة", "بلون", "بال", "ال",
                  "و", "أو", "حجم", "لون", "عدد", "سعة", "قدرة", "نوع"}
COLLECTIONS = {}      # source link -> {"url", "items"} for a collection page
COLLECTION_ASINS = {} # asin -> the collection page it came from
LEAD_SOURCE_RAW = {}   # the source post's own words, for the price fallback (owner, Dec 10 2026)
LEAD_SOURCE_TEXT = {}  # asin -> the source post's own words, to know what offer it claims
LEAD_SOURCE_RAW = {}   # asin -> the whole post text: the only other place a price may come from
LEAD_OFFER_LINES = {}  # asin -> caption line for an offer the Amazon page itself confirmed

_AR_DIGITS = str.maketrans("٠١٢٣٤٥٦٧٨٩٫٬،", "0123456789.,,")


def post_deal_info(channel_html):
    """{post_id: (price, sold_by_amazon)} read from the text of the channel posts
    ("السعر: ٥,٠٠٠ ج.م" and "البائع: Amazon.eg"). Used ONLY as a last-resort price
    when the Amazon page itself shows none."""
    out = {}
    soup = BeautifulSoup(channel_html or "", "html.parser")
    for msg in soup.select(".tgme_widget_message"):
        pid = msg.get("data-post")
        body = msg.select_one(".tgme_widget_message_text")
        if not pid or body is None:
            continue
        text = body.get_text("\n").translate(_AR_DIGITS)
        m = re.search(r"السعر\s*:\s*([0-9][0-9,]*(?:\.[0-9]+)?)", text)
        if not m:
            continue
        try:
            price = float(m.group(1).replace(",", ""))
        except ValueError:
            continue
        sm = re.search(r"البائع\s*:\s*([^\n]+)", text)
        seller = sm.group(1) if sm else ""
        amazon = bool(re.search(r"amazon|أمازون|امازون", seller, re.I)) and "مش أمازون" not in seller
        if price > 0:
            out[pid] = (price, amazon)
    return out


def page_image(html):
    soup = BeautifulSoup(html or "", "html.parser")
    img = soup.select_one("#landingImage")
    image = (img.get("data-old-hires") or img.get("src")) if img else None
    if not image:
        og = soup.select_one('meta[property="og:image"]')
        image = og.get("content") if og else None
    return image or ""


def _common_prefix_words(titles):
    """Words every title starts with ("Ninetimes" for three Ninetimes variants)."""
    split = [t.split() for t in titles if t]
    if not split:
        return []
    out = []
    for i in range(min(len(w) for w in split)):
        if len({w[i].lower() for w in split}) == 1:
            out.append(split[0][i])
        else:
            break
    return out


def bundle_short_name(title, common_words):
    """'Wonder Roses' out of 'Ninetimes Wonder Roses Deodorant - Buy 1 Get 1 ...'."""
    rest = " ".join(title.split()[len(common_words):]).strip() or title
    for sep in (" – ", " - ", " | ", ":", ","):
        if sep in rest:
            rest = rest.split(sep)[0]
    rest = rest.strip(" –|:,")
    if len(rest) > 40:                      # cut at a word boundary, never mid-token
        cut = rest[:40].rsplit(" ", 1)[0].strip()
        rest = cut or rest[:40].rstrip()
    words = rest.split()
    # "سائل تنظيف الأطباق برائحة" reads as a cut sentence: drop the trailing
    # connector so the label ends on the thing itself (owner, Dec 9 2026)
    while len(words) > 2 and words[-1].strip(":،").lower() in DANGLING_WORDS:
        words.pop()
    rest = " ".join(words)
    if not rest:                            # nothing usable: the first words of the title
        rest = " ".join(title.split()[:4])
    return rest


def tidy_short_names(items):
    """Tile labels: drop a word every variant shares ("… Deodorant"), because the
    caption already carries each full name and the 3-up tiles are narrow."""
    for it in items:
        # the bullet carries the real product name when it is short enough to read,
        # and the trimmed tile name otherwise (the tile has only 286 px)
        full = " ".join(it["title"].split())
        it["cap_name"] = full if len(full) <= 60 else it["short"]
    tails = {it["short"].split()[-1].lower() for it in items if it["short"].split()}
    if len(tails) == 1 and len(items) > 1:
        word = items[0]["short"].split()[-1]
        trimmed = [" ".join(it["short"].split()[:-1]) for it in items]
        if all(trimmed):
            for it, t in zip(items, trimmed):
                it["short"] = t
                it["cap_name"] = f"{t} {word}"


def split_bundle_items(items, cap=None):
    """Cut a long list into bundles of at most `cap`, the last one taking the rest.

    Six products post as 4 + 2 and ten as 4 + 4 + 2 (owner, Dec 10 2026): nothing is
    dropped for being over the cap any more, it is posted in a second bundle. A
    remainder of one is kept as its own chunk; the caller posts that one as a normal
    single product, because a bundle of one is not a bundle.
    """
    cap = cap or BUNDLE_MAX_ITEMS
    return [items[i:i + cap] for i in range(0, len(items), cap)]


def _same_product_family(items):
    """True when the list is one product in other sizes, scents or variants.

    A real bundle mixes different products. Either signal is enough: every title
    shares a prefix of BUNDLE_FAMILY_WORDS words, or one product line (the first
    three words of the title) covers BUNDLE_FAMILY_SHARE of the list. Such a list
    is never posted as a bundle (owner, Dec 9 2026)."""
    if len(items) < 3:
        return False
    titles = [it["title"] for it in items if it.get("title")]
    if len(titles) < 3:
        return False
    if len(_common_prefix_words(titles)) >= BUNDLE_FAMILY_WORDS:
        return True
    roots = Counter(" ".join(t.split()[:3]).lower() for t in titles)
    root, n = roots.most_common(1)[0]
    return n >= 3 and n >= BUNDLE_FAMILY_SHARE * len(titles)


def build_bundle(key, s, seen=None, posted=None, ctx=None):
    """Turn a source link that names several ASINs into bundle cards.

    Every member is checked on its own product page with the rules a single lead
    goes through: in stock, a readable price, shipped by Amazon. Members that fail
    drop out. A member already posted inside the repost window, in any post, single
    or bundle, is dropped too (owner, Dec 10 2026): the bundle goes out with what is
    left instead of waiting for the window. What survives posts as bundles of at
    most BUNDLE_MAX_ITEMS, one card each, the remainder in the last one (owner,
    Dec 10 2026); a lone survivor, a variant list, or a remainder of one posts as a
    normal single product. Nothing usable means the bundle is retried on a later run.

    Returns (list of cards, pages used); each card is (key, title, price, list_price,
    image) with key naming the bundle in BUNDLES or an ASIN for a single."""
    items, used = [], 0
    for a in [x for x in key.split("+") if x]:
        if ctx is not None and permanently_blocked(a, ctx):
            bump(ctx, "skip_permanent_block")
            continue
        used += 1
        try:
            time.sleep(random.uniform(3, 6))
            # th=1&psc=1 asks Amazon for this exact variant, not the listing's default
            html = fetch_page(f"{DOMAIN}/dp/{a}?th=1&psc=1")
        except Exception as e:
            print(f"[bundle] {a}: product page failed ({e})")
            if ctx is not None and blocked_error(e):
                book = (seen or {}).get("leads", {"asins": {}})
                if record_blocked_lead(a, e, ctx, book):
                    break
            continue
        shown = page_asin(html)
        if shown and shown != a:
            print(f"[bundle] {a}: page opened on variant {shown} -> dropped from the bundle "
                  f"(its price would be another size's)")
            continue
        if page_unavailable(html):
            print(f"[bundle] {a}: unavailable -> dropped from the bundle")
            continue
        card = product_card(html, a)
        if not card:
            print(f"[bundle] {a}: no price on the page -> dropped from the bundle")
            continue
        if seen is not None and already_posted(a, card[2], seen, posted or {}, s):
            # already on the channel, alone or inside another bundle: it leaves the
            # bundle and the rest still goes out (owner, Dec 10 2026)
            print(f"[bundle] {a}: posted inside the last {s.get('repost_hard_days', 2)} "
                  f"day(s) -> dropped from the bundle")
            continue
        try:
            info = fulfillment_info(html)
        except Exception as e:
            print(f"[bundle] {a}: shipping unknown ({e}) -> dropped from the bundle")
            continue
        if s.get("require_shipped_by_amazon") and info.get("shipped_by_amazon") is not True:
            print(f"[bundle] {a}: not shipped by Amazon -> dropped from the bundle")
            continue
        try:
            item_offers = offers.caption_line(offers.page_offers(html), card[2]) or ""
        except Exception:
            item_offers = ""
        items.append({"asin": a, "title": card[1], "price": card[2],
                      "list_price": card[3], "image": card[4], "seller": info,
                      "offer_lines": [l for l in item_offers.split("\n") if l.strip()]})
    if not items:
        BUNDLES.pop(key, None)
        return [], used
    from_collection = next((COLLECTION_ASINS[i["asin"]] for i in items
                            if i["asin"] in COLLECTION_ASINS), None)
    if from_collection and len(items) < 2:
        # a collection that lost all but one product is not a bundle post (owner,
        # Dec 10 2026): nothing goes out for it
        print(f"[collection] {key}: only one product survived -> nothing to post")
        BUNDLES.pop(key, None)
        return [], used

    def single(it):
        return (it["asin"], it["title"], it["price"], it["list_price"], it["image"])


    if len(items) == 1:
        it = items[0]
        BUNDLES.pop(key, None)
        print(f"[bundle] only {it['asin']} usable -> posting it as a normal single product")
        return [single(it)], used
    items.sort(key=lambda it: it["price"])
    if _same_product_family(items):
        # one product in fifteen sizes and scents is a variant list, not a bundle:
        # post the cheapest one on its own, with its own page price
        it = items[0]
        BUNDLES.pop(key, None)
        print(f"[bundle] {key}: {len(items)} variants of one product -> posting "
              f"{it['asin']} as a normal single product")
        return [single(it)], used
    chunks = split_bundle_items(items)      # 4 + 4 + ... + the rest, nothing dropped
    if len(chunks) > 1:
        print(f"[bundle] {key}: {len(items)} products -> "
              + " + ".join(str(len(c)) for c in chunks) + " across separate bundles")
    out = []
    for chunk in chunks:
        if len(chunk) == 1:
            # a bundle of one is not a bundle: the remainder posts as a normal single
            it = chunk[0]
            print(f"[bundle] {key}: last product {it['asin']} has no partner -> "
                  f"posting it as a normal single product")
            out.append(single(it))
            continue
        head = chunk[0]
        # each bundle's name comes from its own contents, not from the whole source
        common = _common_prefix_words([it["title"] for it in chunk])
        for it in chunk:
            it["short"] = bundle_short_name(it["title"], common)
        tidy_short_names(chunk)
        # the saving belongs to the set that is being sold, not to the best single item
        save = sum((it["list_price"] - it["price"] for it in chunk
                    if it["list_price"] and it["list_price"] > it["price"]))
        bkey = "+".join(sorted(it["asin"] for it in chunk))
        name = " ".join(common)
        BUNDLES[bkey] = {"items": chunk, "seller": head["seller"], "save": save,
                         "collection_url": from_collection,
                         "source_key": key,    # the ASIN set the source post named
                         "title": f"باندل {len(chunk)} أنواع" + (f" — {name}" if name else "")}
        print(f"[bundle] {bkey}: {len(chunk)} variants, from {head['price']:g} EGP, "
              f"save {save:g} | " + " / ".join(f"{it['short']} {it['price']:g}" for it in chunk))
        out.append((bkey, BUNDLES[bkey]["title"], head["price"], head["list_price"], head["image"]))
    return out, used


def price_from_source(card, rec):
    """The price the source post itself states, when it states one.

    Owner, Dec 10 2026: the source post is the reference for the price the buyer
    pays; the product page keeps supplying the was-price and the discount. A page
    that cannot be read leaves the post with the price alone (no was-price, no
    percentage)."""
    post_price = (rec or {}).get("az_price")
    if not post_price or not card or not card[2]:
        return card
    try:
        post_price = float(post_price)
    except (TypeError, ValueError):
        return card
    if abs(post_price - float(card[2])) <= 0.5:
        return card
    print(f"[leads] {card[0]}: price from the source post {post_price:g} "
          f"(page says {card[2]:g})")
    return (card[0], card[1], post_price, card[3], card[4])


def _note_offer(asin, html, price, s):
    """Look for the offer the source post claimed in the page's own promotion block.

    A caption line is written only when the page confirms it; the source's price
    is never printed, because the source is evidence of what the offer is, not of
    what it costs. Nothing found on the page means the post keeps the plain price.

    With settings.offer_reading off this only logs what it saw: the reading is
    built and checked, but no caption changes until the switch is turned on.
    """
    src = LEAD_SOURCE_TEXT.get(asin)
    if isinstance(src, str):
        src = offers.source_offer(src)
    pages = offers.page_offers(html)
    if pages:
        shown = " + ".join(
            f"{p['kind']}"
            + (f" {p['percent']:g}%" if p.get("percent") else "")
            + (f" x{p['pieces']}" if p.get("pieces") else "")
            + (f" (pay {p['pay']})" if p.get("pay") else "")
            for p in pages)
        print(f"[offer] {asin}: page shows {shown} | {pages[0]['quote'][:70]}")
    elif src:
        from_source = src.get("kind") == "qty" and src.get("pieces") == 2 and src.get("pay")
        print(f"[offer] {asin}: source claims {src.get('kind')}"
              f"{' ' + str(src.get('claim')) if src.get('claim') else ''}, page shows nothing -> "
              + ("quantity line from the source post" if from_source else "not stated"))
    line = offers.caption_line(pages, price, src)
    if line:
        LEAD_OFFER_LINES[asin] = line
        print(f"[offer] {asin}: caption line ready ({'on' if s.get('offer_reading') else 'off, log only'})")


def _norm_chan(ch):
    """A channel handle without @, URL or query noise."""
    ch = str(ch or "").strip()
    for prefix in ("https://t.me/", "http://t.me/", "t.me/", "@"):
        if ch.startswith(prefix):
            ch = ch[len(prefix):]
    return ch.strip("/").split("?")[0].strip()


def pick_lead_channels(s, seen, now=None):
    """The lead channels a run reads: the active list, plus standbys that stand in
    for an active channel with no new product for standby_stall_hours (owner, Dec 12
    2026). Returns (channels, swaps); a swap is {'out', 'in', 'stalled_hours'}.
    The standby drops out by itself on the first run the stalled channel produces
    again, because last_new moves forward."""
    now = time.time() if now is None else now
    active = [c for c in (_norm_chan(x) for x in (s.get("lead_channels") or [])) if c]
    book = seen.setdefault("leads", {"posts": {}, "asins": {}})
    ch_state = book.setdefault("channels", {})
    stall = float(s.get("standby_stall_hours", 24) or 24) * 3600
    stalled = []
    for ch in active:
        rec = ch_state.get(ch)
        if rec is None:                       # first sighting is never "stalled"
            ch_state[ch] = {"first_seen": now, "last_new": now, "bootstrapped": False}
            continue
        if now - float(rec.get("last_new") or now) >= stall:
            stalled.append(ch)
    swaps = []
    if not stalled or not s.get("standby_enabled"):
        return active, swaps
    standby = [c for c in (_norm_chan(x) for x in (s.get("standby_channels") or []))
               if c and c not in active]
    if not standby:
        return active, swaps
    # the standby that was active most recently goes first
    standby.sort(key=lambda c: float((ch_state.get(c) or {}).get("last_new") or 0), reverse=True)
    n = min(len(stalled), int(s.get("standby_max", 2) or 2), len(standby))
    for i in range(n):
        ch = stalled[i]
        swaps.append({"out": ch, "in": standby[i],
                      "stalled_hours": round((now - float(ch_state[ch]["last_new"])) / 3600, 1)})
    return active + standby[:n], swaps


def permanently_blocked(asin, ctx):
    blocked = ctx.get("blocked_products", {})
    return any(a in blocked for a in asin.split("+"))


def remember_product_block(asin, error, ctx):
    """Retire one product permanently; never treat a block as product evidence."""
    if not re.fullmatch(r"[A-Z0-9]{10}", asin):
        return
    registry = ctx.setdefault("blocked_products", {})
    now = datetime.now(timezone.utc).isoformat(timespec="seconds")
    entry = registry.setdefault(asin, {"at": now, "reason": str(error)[:120]})
    ctx.setdefault("new_blocked_products", {}).setdefault(asin, entry)
    ctx.get("candidate_records", {}).pop(asin, None)
    ctx.get("prod_cache", {}).pop(asin, None)
    queue = ctx.get("seen", {}).get("leads", {}).get("asins", {})
    for key in list(queue):
        if asin in key.split("+"):
            queue.pop(key)
    path = ctx.get("blocked_state_file")
    if path is not None and not DRY_RUN:
        with botstate.locked(path):
            st = botstate.load(path)
            st["blocked"].setdefault(asin, entry)
            st["candidates"].pop(asin, None)
            botstate.save(path, st)


def record_blocked_lead(asin, error, ctx, book):
    remember_product_block(asin, error, ctx)
    book["asins"].pop(asin, None)
    bump(ctx, "blocked_pages")
    blog = book.setdefault("block_log", [])
    blog.append({"asin": asin,
                 "at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
                 "gap": round(ctx.get("last_pace_wait") or 0, 1)})
    del blog[:-200]
    print(f"[leads] {asin}: permanently excluded after a blocked response")
    blocks_run = ctx.get("lead_blocks_run", 0) + 1
    ctx["lead_blocks_run"] = blocks_run
    if blocks_run >= 2:
        print("[leads] two blocked pages in this run -> stop opening pages this run")
    return blocks_run >= 2


def product_page_for_run(asin, prod_cache):
    """Reuse current-run product HTML, including for the final caption check."""
    if asin not in prod_cache:
        prod_cache[asin] = fetch_page(f"{DOMAIN}/dp/{asin}")
    return prod_cache[asin]


def build_lead_cards(s, seen, ctx, prod_cache):
    """Resolve new posts of the lead channels to ASINs, fetch each product page once
    (reused by the seller check) and return cards for the normal pipeline."""
    rotating = ctx.get("leads_only") and s.get("lead_rotation", False)
    if rotating:
        chans = list(dict.fromkeys(c for c in map(_norm_chan, s.get("lead_channels", [])) if c))
        swaps = []
    else:
        chans, swaps = pick_lead_channels(s, seen)
    if not chans:
        return []
    if leads is None:
        print("[leads] leads.py is missing from the repository -> lead channels skipped")
        return []
    book = seen.setdefault("leads", {"posts": {}, "asins": {}})
    ch_state = book.setdefault("channels", {})
    for key in list(book["asins"]):
        if permanently_blocked(key, ctx):
            book["asins"].pop(key)
            bump(ctx, "skip_permanent_block")
    now = time.time()
    chosen, retries, fresh, fetched_fresh, inspected = None, None, set(), 0, []
    if rotating:
        start = book.get("rotation_index", 0) % len(chans)
        chans = chans[start:] + chans[:start]
        ctx["lead_rotation"] = {"channel": None, "inspected": inspected, "source_posts": 0,
                                "product_attempts": 0, "processed": 0}
    if swaps:
        slog = book.setdefault("standby_log", [])
        for sw in swaps:
            print(f"[standby] {sw['out']}: no new product for {sw['stalled_hours']}h "
                  f"-> in: {sw['in']}")
            slog.append(dict(sw, t=now))
        del slog[:-50]
    for offset, ch in enumerate(chans):
        # accept "AzDealsEG", "@AzDealsEG" or "https://t.me/AzDealsEG"
        ch = _norm_chan(ch)
        if not ch:
            continue
        if rotating:
            inspected.append(ch)
            book["rotation_index"] = (start + offset + 1) % len(chans)
            if retries is None and any(
                (r.get("source_post") or "").startswith(ch + "/") and not r.get("done")
                and (r.get("next_check") or 0) <= now and r["t"] > now - 3 * 86400
                for r in book["asins"].values()
            ):
                retries = (ch, book["rotation_index"])
        before_asins = set(book["asins"])
        rec_ch = ch_state.setdefault(ch, {"first_seen": now, "last_new": now,
                                          "bootstrapped": False})
        try:
            r = requests.get(f"https://t.me/s/{ch}", headers=leads.UA, timeout=20)
            posts = leads.parse_channel(r.text, s["lead_posts_per_run"]) if r.status_code == 200 else []
            post_info = post_deal_info(r.text) if r.status_code == 200 else {}
            if r.status_code != 200:
                print(f"[leads] {ch}: HTTP {r.status_code}")
        except requests.RequestException as e:
            print(f"[leads] {ch}: {e}")
            continue
        if not rec_ch.get("bootstrapped"):
            # First run on a channel: its own newest post says how long it has been
            # quiet, so a channel that went silent before this feature existed is
            # caught on the first run instead of 24 h later (owner, Dec 12 2026).
            stamps = []
            for iso in re.findall(r'datetime="([^"]+)"', r.text)[:60]:
                try:
                    stamps.append(datetime.fromisoformat(iso.replace("Z", "+00:00")).timestamp())
                except ValueError:
                    pass
            if stamps:
                rec_ch["last_new"] = min(max(stamps), now)
            rec_ch["bootstrapped"] = True
            print(f"[standby] {ch}: newest post "
                  f"{round((now - rec_ch['last_new']) / 3600, 1)}h ago")
        new = []
        for item in posts:          # (pid, urls, text[, lines]); tolerant of older forms
            pid, urls = item[0], item[1]
            text = item[2] if len(item) > 2 else ""
            lines = item[3] if len(item) > 3 else text
            if pid not in book["posts"]:
                new.append((pid, urls, text, lines))
        print(f"[leads] {ch}: {len(posts)} posts read, {len(new)} new")
        bump(ctx, f"lead_read.{ch}", len(posts))
        bump(ctx, f"lead_new.{ch}", len(new))
        if rotating:
            if not new:
                continue
            chosen = ch
            new = list(reversed(new[-3:]))
            ctx["lead_rotation"]["source_posts"] = len(new)
        for pid, urls, text, lines in new:
            found = []
            rejected = set()
            # Only the links the post itself calls products are opened; a category or
            # round-up link is skipped without a request (owner, Dec 12 2026).
            picked, skipped_cat, skipped_amb = leads.pick_product_links(lines, urls)
            if skipped_cat:
                rejected.add("skip_category")
                bump(ctx, "skip_category", skipped_cat)
                bump(ctx, f"skip_category.{ch}", skipped_cat)
            if skipped_amb:
                bump(ctx, "skip_ambiguous", skipped_amb)
            for u in picked:
                if leads.url_kind(u) == "short" or s.get("collection_shape") == "single_only":
                    asin, reason = leads.resolve_product(u)
                    if reason:
                        rejected.add(reason)
                        bump(ctx, reason)
                        bump(ctx, f"{reason}.{ch}")
                    else:
                        if asin not in found:
                            found.append(asin)
                    print(f"[leads] {pid}: {u} -> {asin or reason}")
                    continue
                trace = []
                asins = leads.resolve_asin_set(u, trace=trace)
                if not asins:
                    # a link that lands on a search/catalogue page names no product:
                    # take the first few products of that page instead (owner, Dec 10 2026)
                    final = leads._final_url(u)
                    if final and collection.is_collection_url(final):
                        try:
                            page_pace(ctx)
                            page = fetch_page(final)
                            items = collection.items_from_html(
                                page, s.get("collection_items", 5))
                        except Exception as e:
                            items = []
                            print(f"[collection] {pid}: page failed ({str(e)[:60]})")
                        if items:
                            COLLECTIONS[u] = {"url": final, "items": items}
                            for it in items:
                                COLLECTION_ASINS[it["asin"]] = final
                            asins = [it["asin"] for it in items]
                            print(f"[collection] {pid}: {final} -> {len(items)} products")
                            for it in items:
                                print(f"[collection]   {it['asin']} {it['price']:g} | {it['title'][:60]}")
                shown = "+".join(asins) if asins else "not an amazon.eg product"
                print(f"[leads] {pid}: {u} -> {shown} | {' ; '.join(trace)}")
                for a in asins:
                    if a not in found:
                        found.append(a)
            if not found:
                for reason in rejected:
                    bump(ctx, f"{reason}_posts.{ch}")
            if len(found) > 1:
                # one source link naming several products. A collection page is held
                # until the owner picks the shape (owner, Dec 10 2026): nothing is
                # queued, and the post is re-read next run so it is not lost.
                shape = s.get("collection_shape", "hold")
                act = shape_action(shape, len(found))
                if act == "hold":
                    book["posts"].pop(pid, None)
                    print(f"[collection] {pid}: {len(found)} products extracted, shape not "
                          f"decided yet -> held, nothing queued")
                    continue
                if act == "skip_multi":
                    # single products only (owner, Dec 12 2026): a post that names
                    # more than one product is dropped whole, nothing is split and
                    # no bundle is built. It is marked read so it is not re-read.
                    book["posts"][pid] = now
                    bump(ctx, "skip_multi")
                    print(f"[collection] {pid}: {len(found)} products -> post dropped "
                          f"(single_only)")
                    continue
                if act == "bundle":
                    found = ["+".join(sorted(found))]   # one bundle post
                else:
                    print(f"[collection] {pid}: {len(found)} products -> one post each")
            book["posts"][pid] = now
            for a in found:
                if permanently_blocked(a, ctx):
                    bump(ctx, "skip_permanent_block")
                    continue
                if rotating:
                    fresh.add(a)
                if text:
                    # the post's own words, parsed: an offer written in the channel
                    # text is evidence of what the deal is (owner, Dec 10 2026)
                    LEAD_SOURCE_TEXT[a] = offers.source_offer(text) or text
                    LEAD_SOURCE_RAW[a] = text
                rec = book["asins"].get(a)
                if rotating and rec is not None:
                    rec["source_post"] = pid
                if rec is not None and pid in post_info:
                    rec["az_price"], rec["az_amazon"] = post_info[pid]
                if rec is None:
                    book["asins"][a] = {"t": now, "done": False, "source_post": pid}
                    bump(ctx, "lead_queued")
                    if pid in post_info:
                        book["asins"][a]["az_price"], book["asins"][a]["az_amazon"] = post_info[pid]
                elif rec.get("done"):
                    # Dedupe by post id, not by ASIN: every new post in the lead
                    # channel is mirrored, even when the same ASIN was posted or
                    # checked before. Re-queue it for this post.
                    rec["done"] = False
                    rec["tries"] = 0
                    rec["t"] = now
                    rec["source_post"] = pid
                    bump(ctx, "lead_queued")
        added = [a for a in book["asins"] if a not in before_asins]
        if added:
            rec = ch_state.setdefault(ch, {})
            rec["last_new"] = now
            rec["last_added"] = len(added)
        if rotating:
            break
    if rotating and chosen is None and retries is not None:
        chosen, book["rotation_index"] = retries
    if rotating and chosen is None and any(not r.get("source_post") and not r.get("done")
            and (r.get("next_check") or 0) <= now and r["t"] > now - 3 * 86400
            for r in book["asins"].values()):
        chosen = "legacy"
    if rotating:
        ctx["lead_rotation"]["channel"] = chosen
        ctx["lead_rotation"]["legacy_attempts"] = 0
    cut = now - 3 * 86400
    book["posts"] = {k: v for k, v in book["posts"].items() if v > cut}
    book["asins"] = {k: v for k, v in book["asins"].items() if v["t"] > cut}
    cards, fetched = [], 0
    queue = list(book["asins"].items())
    if rotating:
        queue = [(a, r) for a, r in queue if chosen and "+" not in a
                 and (not r.get("source_post") or r["source_post"].startswith(chosen + "/"))]
        queue.sort(key=lambda item: (item[0] not in fresh, not item[1].get("source_post")))
    for asin, rec in queue:
        if rotating and asin not in fresh and ctx["lead_rotation"]["source_posts"] + fetched - fetched_fresh >= 3:
            break
        # done only means "a card was built once". The main loop can still drop it
        # (per-run cap, duplicate, daily cap), so an item that never reached the
        # channel is re-queued a couple of times instead of being lost for good.
        if (rec.get("done") and not rec.get("gave_up") and asin not in seen["asins"]
                and rec.get("requeue", 0) < 2 and now - rec.get("t", 0) < 24 * 3600):
            rec["done"] = False
            rec["requeue"] = rec.get("requeue", 0) + 1
            rec["tries"] = 0
            rec["t"] = now
        if rec.get("done"):
            continue
        nc = rec.get("next_check")
        if nc and now < nc:
            continue      # a page that said unavailable is re-checked later, not every run
        if fetched >= s["lead_max_checks"]:
            break
        if "+" in asin:      # bundle: several ASINs named by one source link
            rec["done"] = True
            built, used = build_bundle(
                asin, s, seen=seen, posted=(ctx.get("st0") or {}).get("posted") or {}, ctx=ctx)
            fetched += max(used, 1)
            if not built:
                if ctx.get("lead_blocks_run", 0) >= 2:
                    break
                rec["done"] = False
                rec["tries"] = rec.get("tries", 0) + 1
                if rec["tries"] >= 3:
                    rec["done"] = True
                    rec["gave_up"] = True
                    print(f"[bundle] {asin}: no usable variant after {rec['tries']} checks -> given up")
                continue
            cards.extend(built)      # one card per bundle; a big source splits into several
            if ctx.get("lead_blocks_run", 0) >= 2:
                break
            continue
        fetched += 1
        if rotating:
            fetched_fresh += int(asin in fresh)
            ctx["lead_rotation"]["product_attempts"] = fetched
            if not rec.get("source_post"):
                ctx["lead_rotation"]["legacy_attempts"] += 1
                print(f"[leads] legacy {asin}: checking unassigned queue item")
        try:
            page_pace(ctx)
            html = product_page_for_run(asin, prod_cache)
        except Exception as e:
            print(f"[leads] {asin}: product page failed ({e})")
            if blocked_error(e):
                if record_blocked_lead(asin, e, ctx, book):
                    break
                time.sleep(random.uniform(4, 8))
                continue
            continue
        rec["done"] = True
        if page_unavailable(html):
            # Not a write-off: the offer can come back (or the page can be wrong).
            # Re-check after a cooldown, give up only after a few spaced checks.
            rec["done"] = False
            rec["tries"] = rec.get("tries", 0) + 1
            cooldown = s.get("lead_unavailable_cooldown_hours", 6)
            rec["next_check"] = now + cooldown * 3600
            if rec["tries"] >= s.get("lead_unavailable_tries", 3):
                rec["done"] = True
                rec["gave_up"] = True
                print(f"[leads] {asin}: unavailable on {rec['tries']} checks -> given up")
            else:
                print(f"[leads] {asin}: product page says unavailable -> "
                      f"re-check in {cooldown}h (check {rec['tries']})")
            continue
        card = product_card(html, asin)
        if not card and s.get("lead_price_fallback", True):
            # The product page sometimes comes back without a buybox price (no
            # location/session): the price is still on the search page for the ASIN.
            # Title/price come from search; the shipping check keeps using the
            # product page already cached below.
            try:
                time.sleep(random.uniform(2, 4))
                search_html = fetch_page(f"{DOMAIN}/s?k={asin}")
                for c in parse_cards(search_html):
                    if c[0] == asin:
                        card = c
                        print(f"[leads] {asin}: no price on the product page -> search price {c[2]:g}")
                        break
            except Exception as e:
                print(f"[leads] {asin}: search fallback failed ({e})")
                if blocked_error(e):
                    if record_blocked_lead(asin, e, ctx, book):
                        break
                    continue
        if not card:
            # An unreadable price is often temporary (Amazon served a variant of the
            # page without the buybox): keep the ASIN queued and try again on the
            # next runs instead of dropping it for good. Give up after 6 tries.
            rec["tries"] = rec.get("tries", 0) + 1
            title_only = page_title(html)
            if (rec["tries"] >= 3 and title_only and rec.get("az_price") and rec.get("az_amazon")
                    and s.get("lead_post_price_fallback", True)):
                # The page still shows no price after the retries. Last resort (owner
                # approved): use the price written in the AzDealsEG post, sold by
                # Amazon per that post. No list price -> the caption shows only the
                # current price, never a "was" price or a discount.
                rec["done"] = True
                card = (asin, title_only, float(rec["az_price"]), None, page_image(html))
                LEAD_FALLBACK[asin] = {
                    "amazon_sold": True, "seller": "Amazon.eg", "shipped_by_amazon": True,
                    "evidence": "AzDealsEG post: seller Amazon.eg, price from the post (page shows none)",
                }
                cards.append(card)
                _note_offer(asin, html, card[2], s)
                print(f"[leads] {asin}: Amazon page has no price after {rec['tries']} tries -> "
                      f"using the AzDealsEG post price {card[2]:g} | {title_only[:60]}")
                continue
            if rec["tries"] < 6:
                rec["done"] = False
                print(f"[leads] {asin}: unreadable price, try {rec['tries']}/6 -> stays queued | {page_price_debug(html)}")
            else:
                print(f"[leads] {asin}: unreadable price after 6 tries -> dropped | {page_price_debug(html)}")
            soup = BeautifulSoup(html, "html.parser")
            print(f"[leads] {asin}: could not read title/price from the page | {len(html)} bytes | "
                  f"title={'yes' if soup.select_one('#productTitle') else 'no'} "
                  f"price={'yes' if page_price(html) else 'no'} "
                  f"blocked={amazon_verify.looks_blocked(html)} | {page_hint(html)}")
            continue
        prod_cache[asin] = html
        card = price_from_source(card, rec)
        cards.append(card)
        _note_offer(asin, html, card[2], s)
        print(f"[leads] {asin}: {card[2]:g} (list {card[3]}) | {card[1][:60]}")
    if rotating:
        ctx["lead_rotation"]["processed"] = ctx["lead_rotation"]["source_posts"] + fetched - fetched_fresh
    return cards


def is_deal(price, list_price, s):
    """Return the discount percentage if this is a crazy deal, else None."""
    if not list_price or list_price <= price:
        return None
    if list_price < s["min_list_price"]:
        return None
    discount = (1 - price / list_price) * 100
    return discount if discount >= s["min_discount"] else None


def affiliate_on(s):
    """Links carry the affiliate tag only when a tag is set AND growth_mode is off."""
    return bool(s.get("affiliate_tag")) and not s.get("growth_mode")


# The only source-URL parameters a rebuilt link keeps: th/psc pin the exact
# variant the source post priced, language/currency keep the buyer's locale.
# Everything else (the source channel's tag, ref, tracking ids) is stripped.
_LINK_KEEP_PARAMS = ("th", "psc", "language", "currency")


def product_link(asin, s, url=None):
    """Our amazon.eg link for an ASIN, carrying our tag when affiliate is on.

    url is the source post's link when known: its variant/locale parameters
    survive (see _LINK_KEEP_PARAMS) so the buyer lands on the priced variant,
    but its tag and tracking parameters never do.
    """
    kept = []
    if url:
        try:
            query = parse_qs(urlparse(str(url)).query)
        except ValueError:
            query = {}
        for name in _LINK_KEEP_PARAMS:
            values = [v for v in query.get(name) or [] if v]
            if values:
                kept.append((name, values[0]))
    if affiliate_on(s):
        kept.append(("tag", s.get("affiliate_tag")))
    if "+" in asin:      # bundle: the amazon.eg page that lists exactly these ASINs
        key = "|".join(sorted(asin.split("+")))
        link = f"{DOMAIN}/s?k={key}"
        full = f"{link}&{urlencode(kept)}" if kept else link
        return shortlink.grouped_short_link(full, s) or full
    # Owner's own shortener (settings.shortener_base): publish
    # <worker>/<ASIN> with no visible tag; the Worker redirects to the
    # tagged amazon.eg link. Empty base = full link below, unchanged.
    short = shortlink.product_short_link(
        asin, s, [(k, v) for k, v in kept if k != "tag"])
    if short:
        return short
    link = f"{DOMAIN}/dp/{asin}"
    return f"{link}?{urlencode(kept)}" if kept else link


DEFAULT_TAGS = {
    "laptop": "#لابتوب #كمبيوتر",
    "mobile": "#موبايل #هواتف",
    "phone": "#موبايل #هواتف",
    "tv": "#شاشات #تلفزيون",
    "headphones": "#سماعات",
    "watch": "#ساعات",
    "air fryer": "#اير_فراير #اجهزة_منزلية",
    "perfume": "#عطور",
    "playstation": "#بلايستيشن #جيمنج",
    "shoes": "#احذية",
    "clothes": "#ملابس",
    "kitchen": "#مطبخ",
    "toys": "#العاب",
    "beauty": "#جمال #عناية",
    "home appliances": "#اجهزة_منزلية",
}


def tags_for(source, s):
    """Hashtags based on the search keyword of the source URL."""
    kw = parse_qs(urlparse(source).query).get("k", [""])[0].lower()   # "" for lead cards
    tags = {**DEFAULT_TAGS, **s.get("hashtags", {})}
    for key, val in tags.items():
        if key in kw:
            return f"{val} #عروض_أمازون"
    return "#عروض_أمازون"


def headline(discount, s):
    if discount >= s["suspicious_discount"]:
        return (
            "🚨🚨 <b>خصم غير طبيعي - ممكن يكون خطأ في السعر!</b> 🚨🚨\n"
            "اطلبه بسرعة قبل ما يتصلح"
        )
    if discount >= 75:
        return "🔥🔥🔥 <b>عرض نااار</b> 🔥🔥🔥"
    if discount >= 60:
        return "🔥🔥 <b>خصم قوي</b> 🔥🔥"
    return "💰 <b>عرض حلو</b>"


def seller_lines(seller, old_price_warning=True):
    """Caption lines saying clearly who sells the item. seller=None keeps the
    old behaviour (sold by Amazon)."""
    if not seller or seller.get("amazon_sold") is True:
        return ["🏪 البائع: أمازون ✅ · 📦 الشحن من أمازون"]
    name = html_escape(seller.get("seller") or "بائع تاني", quote=False)
    if seller.get("amazon_sold") is None:
        # The page never said clearly who sells it (Amazon's buybox was missing or
        # unreadable). Name the seller we could read, but do not claim it is a
        # third party and do not add the third-party price warning: on 30 Nov that
        # printed "البائع: Amazon (مش أمازون)" for items whose seller was Amazon.
        return [f"🏪 البائع: <b>{name}</b> · 📦 الشحن من أمازون"]
    return [
        f"🏪 البائع: <b>{name}</b> (مش أمازون)",
        "📦 الشحن من أمازون",
        *(["⚠️ تنبيه: ده مش أمازون اللي بايع القطعة، والسعر القديم من عند البائع وممكن يكون مبالغ فيه"]
          if old_price_warning else []),   # a bundle deal has no old price to warn about
    ]


def disclosure_text(s):
    """The disclosure line. A missing key means the default; an explicitly empty
    "affiliate_disclosure" in the config means the owner chose to show none."""
    if "affiliate_disclosure" in s:
        return (s.get("affiliate_disclosure") or "").strip()
    return DEFAULT_DISCLOSURE


def bundle_seller_lines(seller):
    """Who sells and who ships, for a bundle post: the same two lines a normal post
    shows, without the "(مش أمازون)" note and without the third-party price warning."""
    if not seller or seller.get("amazon_sold") is True:
        return ["🏪 البائع: أمازون ✅ · 📦 الشحن من أمازون"]
    name = html_escape(seller.get("seller") or "بائع تاني", quote=False)
    return [f"🏪 البائع: <b>{name}</b>", "📦 الشحن من أمازون"]


TITLE_MAX = 130


def _money(value):
    """The price as the buyer pays it: 48.75 stays 48.75, never rounded up."""
    if value is None:
        return ""
    return f"{value:,.2f}".rstrip("0").rstrip(".")


def discount_label(discount):
    """The printed discount: floored, never rounded up, and capped at 99%.

    89.9% prints as 89%, and a 99.6% pricing error prints as 99%, not 100%.
    Only the label is capped; headline() still judges the raw discount.
    """
    try:
        value = float(discount)
    except (TypeError, ValueError):
        value = 0.0
    if not math.isfinite(value):
        value = 0.0
    return f"{max(0, min(99, math.floor(value)))}%"


def _word_cut(text, room):
    """The longest prefix of text that fits in room characters, ending on a word."""
    if room <= 0:
        return ""
    cut = text[:room]
    if " " in cut:
        cut = cut[:cut.rfind(" ")]
    return cut.rstrip(" /\u060c,-")


def fit_title(title, limit=TITLE_MAX):
    """The product name, shortened so it still reads like a sentence (owner, Dec 9 2026).

    A name that does not fit is cut on a word boundary, never mid-word, and the
    tail after the last " + " is kept whole: that tail is the second item of the
    deal (a bag thrown in, the extra product of a bundle), so the head and the
    spec run give way instead. The model sits at the front of an Amazon name and
    survives because the cut comes off the end.
    """
    title = (title or "").strip()
    if len(title) <= limit:
        return title
    tail = ""
    i = title.rfind(" + ")
    if i > 0:
        tail = title[i:]
        head = title[:i]
    else:
        head = title
    room = limit - len(tail) - 4          # 4 = " ..."
    if tail and room > 20:
        cut = _word_cut(head, room)
        if cut:
            return f"{cut} ...{tail}"
    cut = _word_cut(title, limit - 3)
    return f"{cut}..." if cut else title[:limit]


def build_caption(title, price, list_price, discount, s, tags, seller=None, category=None,
                  buy_link=None, promo=None, channel_link=None, cheap=False, bundle=None,
                  offer_line=None):
    t = html_escape(fit_title(title), quote=False)
    variant_lines = []
    if bundle:                    # several products behind one link: one line each
        head = "🎁 <b>عرض باقة</b>"
        price_lines = [f"✅ يبدأ من: <b>{_money(price)} جنيه</b>"]
        if bundle.get("save"):
            price_lines.append(f"📉 توفير الباقة: <b>{_money(bundle['save'])} جنيه</b>")
        variant_lines = [""]
        coupons = []
        for it in bundle["items"]:
            line = (f"• {html_escape(it.get('cap_name') or it['short'], quote=False)}: "
                    f"<b>{_money(it['price'])} جنيه</b>")
            if it.get("list_price") and it["list_price"] > it["price"]:
                line += f" (كان {_money(it['list_price'])})"
            variant_lines.append(line)
            for extra in it.get("offer_lines") or []:
                # the quantity deal belongs under the product it is for; a coupon is
                # the page's, not the product's, so it is collected and printed once
                if extra.startswith(("💳", "🎟️", "🔒", "👥")):
                    if extra not in coupons:
                        coupons.append(extra)
                else:
                    variant_lines.append("   " + extra)
        variant_lines.extend(coupons)
    elif cheap:                     # lead-channel item under the cheap threshold: no discount needed
        head = "🏷️ <b>سعر لقطة</b>"
        price_lines = [f"✅ السعر: <b>{_money(price)} جنيه</b>"]
    elif list_price is None or discount <= 0:   # no discount to show (promo or mirrored lead)
        # one product is never a bundle, even when a promo is what makes it a deal
        # (owner, Dec 9 2026: no "باقة" wording on a single-product post)
        head = "💰 <b>عرض النهاردة</b>"
        price_lines = [f"✅ السعر: <b>{_money(price)} جنيه</b>"]
    else:
        head = headline(discount, s)
        price_lines = [
            f"❌ كان: <s>{_money(list_price)} جنيه</s>",
            f"✅ بقى: <b>{_money(price)} جنيه</b>",
            f"📉 خصم <b>{discount_label(discount)}</b>  ·  💸 وفّرت <b>{_money(list_price - price)} جنيه</b>",
        ]
    promo_lines = []
    if promo:
        promo_lines = [f"🎁 العرض: <b>{html_escape(promo['label'], quote=False)}</b>"
                       f" (يعني خصم حوالي {discount_label(promo['effective'])})"]
    lines = [
        head,
        "",
        f"🛍 <b>{t}</b>",
        "",
        *price_lines,
        *([offer_line] if offer_line else []),
        *variant_lines,
        *promo_lines,
        *(bundle_seller_lines(seller) if bundle
          else seller_lines(seller, list_price is not None)),
        *(["", f"🛒 اشتري الآن: {buy_link}"] if buy_link and not bundle else []),   # Facebook has no button
        "",
        "⏱️ السعر وقت النشر وممكن يتغير في أي لحظة",
    ]
    disc = disclosure_text(s)
    if affiliate_on(s) and disc:   # links carry the tag -> the post says so (owner may blank it in config)
        lines += ["", html_escape(disc, quote=False)]
    if s.get("channel_footer"):
        lines += ["", html_escape(s["channel_footer"], quote=False)]
        if channel_link:
            lines += [f"👉 {channel_link}"]
    elif channel_link:
        lines += ["", f"📢 قناتنا على تليجرام: {channel_link}"]
    # no hashtags in the channel captions any more (owner, Dec 10 2026): neither the
    # source tag nor the category tag. `tags` and `category` stay in the signature
    # because the Facebook formatter and the weekly digest still read them.
    return "\n".join(lines)


# ---------- product image card ----------
# Card text is Arabic (owner, Dec 21 2026). The font is bundled with the repo so the
# card looks the same on GitHub's runner and on the phone runner, neither of which can
# be relied on to carry an Arabic font. Noto Sans Arabic, SIL OFL 1.1 (fonts/OFL.txt).
FONT_CANDIDATES = [
    str(BASE / "fonts" / "NotoSansArabic.ttf"),
    "/usr/share/fonts/truetype/noto/NotoSansArabic-Bold.ttf",
    "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
    "/usr/share/fonts/truetype/liberation/LiberationSans-Bold.ttf",
]


def _font(size):
    for p in FONT_CANDIDATES:
        try:
            # BASIC layout on purpose: Arabic is shaped by _ar_visual() below, so the
            # result is identical whether or not Pillow was built with libraqm.
            f = ImageFont.truetype(p, size, layout_engine=ImageFont.Layout.BASIC)
        except OSError:
            continue
        try:
            f.set_variation_by_name("Bold")     # bundled font is variable-weight
        except Exception:
            pass
        return f
    return ImageFont.load_default(size)


# Arabic shaping without libraqm / arabic-reshaper: presentation forms are derived
# from unicodedata decompositions, then runs are put in visual order. Card strings
# are short (labels, prices), so a small bidi is enough and behaves the same on
# every runner. Numbers stay Western digits, read left-to-right inside the line.
_AR_FORMS = {}
for _cp in range(0xFE80, 0x10000):
    _dec = unicodedata.decomposition(chr(_cp))
    if _dec.startswith("<"):
        _kind, _rest = _dec.split(">")[0][1:], _dec.split(">")[1].split()
        if len(_rest) == 1:
            _AR_FORMS.setdefault(int(_rest[0], 16), {})[_kind] = chr(_cp)
_AR_DUAL = {c for c, f in _AR_FORMS.items() if "medial" in f}   # joins both sides
_AR_LAM_ALEF = {"لا": "\uFEFB", "لأ": "\uFEF7", "لإ": "\uFEF9", "لآ": "\uFEF5"}
_AR_RE = re.compile(r"[\u0600-\u06FF\uFB50-\uFDFF\uFE70-\uFEFF]")


def _ar_shape(text):
    for k, v in _AR_LAM_ALEF.items():
        text = text.replace(k, v)
    chars, out = list(text), []
    for i, ch in enumerate(chars):
        cp = ord(ch)
        if cp not in _AR_FORMS:
            out.append(ch)
            continue
        prev = next((ord(c) for c in reversed(chars[:i])
                     if not unicodedata.combining(c)), None)
        nxt = next((ord(c) for c in chars[i + 1:]
                    if not unicodedata.combining(c)), None)
        join_prev, join_next = prev in _AR_DUAL, cp in _AR_DUAL and nxt in _AR_FORMS
        kind = ("medial" if join_prev and join_next else "final" if join_prev
                else "initial" if join_next else "isolated")
        out.append(_AR_FORMS[cp].get(kind, _AR_FORMS[cp].get("isolated", ch)))
    return "".join(out)


def _ar_visual(text):
    """Logical Arabic -> visual order for Pillow's basic layout engine."""
    if not _AR_RE.search(text or ""):
        return text
    runs = re.findall(_AR_RE.pattern + r"+|[^\u0600-\u06FF\uFB50-\uFDFF\uFE70-\uFEFF]+",
                      _ar_shape(text))
    out = []
    for r in reversed(runs):
        if _AR_RE.match(r):
            clusters = []
            for ch in r:                       # keep combining marks on their letter
                if unicodedata.combining(ch) and clusters:
                    clusters[-1] += ch
                else:
                    clusters.append(ch)
            out.append("".join(reversed(clusters)))
        else:
            out.append(r)
    s = "".join(out).strip()
    # the space between a number and an Arabic word lands at the wrong edge above
    s = re.sub(r"([\uFE70-\uFEFF])([0-9])", r"\1 \2", s)
    s = re.sub(r"([0-9%])([\uFE70-\uFEFF])", r"\1 \2", s)
    return s


def _ctext(d, xy, text, font, fill, anchor="la"):
    d.text(xy, _ar_visual(text), font=font, fill=fill, anchor=anchor)


def _cwidth(d, text, font):
    return d.textlength(_ar_visual(text), font=font)


def _draw_price(d, x, y, price, size, fill, max_w=970):
    """Big Western-digit price with a smaller جنيه beside it (visual left)."""
    num = _money(price)
    while size > 48 and _cwidth(d, num, _font(size)) + _cwidth(d, "جنيه", _font(size // 2)) + 18 > max_w:
        size -= 6
    f_num, f_cur = _font(size), _font(max(28, size // 2))
    w_cur = _cwidth(d, "جنيه", f_cur)
    _ctext(d, (x, y + size - max(28, size // 2)), "جنيه", f_cur, fill)
    d.text((x + w_cur + 18, y), num, font=f_num, fill=fill, anchor="la")
    return w_cur + 18 + _cwidth(d, num, f_num)


def big_image_url(url):
    """Amazon thumbnails carry a size suffix (._AC_UY218_.); ask for a big one."""
    return re.sub(r"\._[A-Za-z0-9_,%-]+_\.", "._AC_SL1000_.", url)


def download_image(url):
    if not url:
        return None
    for u in dict.fromkeys((big_image_url(url), url)):
        try:
            r = requests.get(u, headers=HEADERS, timeout=20)
            if r.ok and r.content:
                img = Image.open(BytesIO(r.content))
                img.load()
                # keep transparency: converting straight to RGB turns the
                # transparent parts of a PNG black; _on_white() composites
                # them onto white when the card is drawn
                if img.mode in ("RGBA", "LA") or (img.mode == "P" and "transparency" in img.info):
                    return img.convert("RGBA")
                return img.convert("RGB")
            print(f"[!] image HTTP {r.status_code} for {u}")
        except Exception as e:
            print(f"[!] image download failed: {e}")
    return None


def _on_white(img):
    """The picture as RGB, any transparency composited onto white."""
    if img.mode in ("RGBA", "LA") or (img.mode == "P" and "transparency" in img.info):
        rgba = img.convert("RGBA")
        canvas = Image.new("RGB", rgba.size, "white")
        canvas.paste(rgba, (0, 0), rgba.split()[3])
        return canvas
    return img.convert("RGB")


# Brand palette (matches the fisherman logo)
SEA_DEEP, SEA, SKY = "#0A5F99", "#2FB2E6", "#7FD0FF"
SUN, ORANGE, GREEN, PURPLE, RED, NAVY = "#FFD23F", "#FF9F1C", "#2ECC71", "#8E5BFF", "#E63946", "#0F1B2D"
SOFT = "#CFE9FA"
LOGO_FILE = BASE / "logo.png"


def _logo_circle(size):
    try:
        lg = Image.open(LOGO_FILE).convert("RGB").resize((size, size), Image.LANCZOS)
    except Exception:
        return None
    mask = Image.new("L", (size, size), 0)
    ImageDraw.Draw(mask).ellipse([0, 0, size - 1, size - 1], fill=255)
    out = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    out.paste(lg, (0, 0), mask)
    return out


def _hex(c):
    return tuple(int(c[i:i + 2], 16) for i in (1, 3, 5))


def _make_card_v1(product_img, discount, price, list_price, handle, s, cheap=False):
    """1080x1080 branded card: product photo + big badge + prices.

    Same template for every post: scan deals show the discount badge, lead items
    with no discount (mirror-all, cheap leads) show an عرض badge instead."""
    W = H = 1080
    bg = Image.new("RGB", (W, H), SEA)
    d = ImageDraw.Draw(bg)
    top, bot = _hex(SEA), _hex(SEA_DEEP)
    for y in range(H):  # sea-blue vertical gradient
        t = y / H
        d.line([(0, y), (W, y)], fill=tuple(int(top[i] + (bot[i] - top[i]) * t) for i in range(3)))

    # owner, Dec 15 2026: the photo was too small in the card. The white panel is taller and
    # wider, and the photo is scaled to fill it (thumbnail() only ever shrank a photo, so a
    # small one stayed small). Upscaling is capped so a tiny picture does not turn to mush.
    panel = (30, 30, 1050, 702)
    d.rounded_rectangle(panel, radius=40, fill="white")
    if product_img is None:
        # no product photo (direct mode never reuses another channel's picture): our logo
        lg_big = _logo_circle(440)
        if lg_big:
            bg.paste(lg_big, ((panel[0] + panel[2] - 440) // 2, (panel[1] + panel[3] - 440) // 2), lg_big)
    else:
        img = product_img.copy()
        box_w, box_h = panel[2] - panel[0] - 40, panel[3] - panel[1] - 40
        scale = min(box_w / img.width, box_h / img.height, 2.0)
        img = _on_white(img.resize((max(1, round(img.width * scale)), max(1, round(img.height * scale))), Image.LANCZOS))
        bg.paste(img, ((panel[0] + panel[2] - img.width) // 2, (panel[1] + panel[3] - img.height) // 2))

    # badge: discount percentage, or عرض when there is no discount to show
    has_discount = bool(price) and bool(list_price) and list_price > price and discount > 0
    if has_discount:
        if discount >= s["suspicious_discount"]:
            color = PURPLE
        elif discount >= 75:
            color = RED
        else:
            color = ORANGE
        txt = f"خصم {discount_label(discount)}"
    else:
        color = GREEN if cheap else ORANGE
        txt = "عرض"
    cx, cy, r = 150, 150, 110       # smaller and tucked into the corner: it covered the photo
    d.ellipse([cx - r - 10, cy - r - 10, cx + r + 10, cy + r + 10], fill="white")
    d.ellipse([cx - r, cy - r, cx + r, cy + r], fill=color)
    _ctext(d, (cx, cy), txt, _font(56 if len(txt) <= 4 else 44), "white", "mm")

    # prices
    if price:
        _ctext(d, (60, 718), "دلوقتي", _font(34), SOFT)
        _draw_price(d, 60, 758, price, 104, SUN, max_w=620 if has_discount else 960)
    else:      # a grouped collection has no single price to print
        _ctext(d, (60, 718), "لينك واحد.. عروض كتير", _font(36), SOFT)
        _ctext(d, (60, 758), "تشكيلة عروض", _font(104), SUN)
    if has_discount:
        old = f"{_money(list_price)} جنيه"
        f_old = _font(50)
        _ctext(d, (60, 890), old, f_old, SOFT)
        b = d.textbbox((60, 890), _ar_visual(old), font=f_old, anchor="la")
        ym = (b[1] + b[3]) // 2
        d.line([(b[0] - 6, ym), (b[2] + 6, ym)], fill=RED, width=6)

        save = f"وفّر {_money(list_price - price)} جنيه"
        f = _font(42)
        sb = d.textbbox((0, 0), _ar_visual(save), font=f, anchor="la")
        w, h = sb[2] - sb[0], sb[3] - sb[1]
        x1, y1 = 1020 - w - 60, 885
        d.rounded_rectangle([x1, y1, 1020, y1 + h + 36], radius=30, fill=GREEN)
        _ctext(d, ((x1 + 1020) // 2, y1 + (h + 36) // 2), save, f, NAVY, "mm")

    # footer: logo + handle
    lg = _logo_circle(88)
    if lg:
        bg.paste(lg, (60, 972), lg)
    if handle:
        d.text((170 if lg else 60, 1016), "@" + handle.lstrip("@"), font=_font(40), fill=SOFT, anchor="lm")

    out = BytesIO()
    bg.save(out, "JPEG", quality=90)
    return out.getvalue()


def _cover(img, box_w, box_h):
    """Picture zoomed 10% past the full-picture fit, anchored top-right
    (owner, Dec 22 2026: «تبتدي من اليمين فوق»).

    The product usually sits on the right of the source picture, so the right
    and top edges stay fixed; the 10% overflow is cropped from the left and
    bottom. The source channel logo sits bottom-left and must never appear
    (owner, Dec 22 2026), so 12% is cropped from the left and 12% from the
    bottom first — that corner is gone at any aspect ratio, while the
    product on the right/top stays intact. Any remaining space (very
    wide/tall pictures) is white on the left/bottom."""
    img = img.crop((round(img.width * 0.12), 0, img.width,
                    round(img.height * 0.88)))
    # upscale at most 2x before the zoom: a tiny source picture stays small
    # rather than turning to mush stretched across the whole card
    scale = min(box_w / img.width, box_h / img.height, 2.0) * 1.10
    img = _on_white(img.resize((max(1, round(img.width * scale)),
                                max(1, round(img.height * scale))), Image.LANCZOS))
    canvas = Image.new("RGB", (box_w, box_h), "white")
    canvas.paste(img, (box_w - img.width, 0))   # right + top edges fixed
    return canvas


def _make_card_v2(product_img, discount, price, list_price, handle, s, cheap=False):
    """1080x1080 card, design v2 (owner asked for another look, same colours).

    Full-bleed photo on top (no white panel inset), orange accent rule, then a
    deep-blue price band: big yellow price on the left, was-price + وفّر pill
    on the right, logo/handle chip bottom-left over the photo, discount pill top-right."""
    W = H = 1080
    split = 730
    bg = Image.new("RGB", (W, H), "white")
    if product_img is None:
        lg_big = _logo_circle(460)
        if lg_big:
            bg.paste(lg_big, ((W - 460) // 2, (split - 460) // 2), lg_big)
    else:
        bg.paste(_cover(product_img.copy(), W, split), (0, 0))
    d = ImageDraw.Draw(bg, "RGBA")
    # price band: navy -> sea-deep gradient with an orange rule on top
    top, bot = _hex(NAVY), _hex(SEA_DEEP)
    for y in range(split, H):
        f = (y - split) / (H - split)
        d.line([(0, y), (W, y)],
               fill=tuple(int(top[i] + (bot[i] - top[i]) * f) for i in range(3)))
    d.rectangle([0, split, W, split + 12], fill=ORANGE)

    has_discount = bool(price) and bool(list_price) and list_price > price and discount > 0
    # discount pill, top-right over the photo
    if has_discount:
        color = PURPLE if discount >= s["suspicious_discount"] else RED if discount >= 75 else ORANGE
        txt = f"خصم {discount_label(discount)}"
    else:
        color, txt = (GREEN if cheap else ORANGE), "عرض"
    f_pill = _font(46)
    pw = _cwidth(d, txt, f_pill)
    d.rounded_rectangle([W - pw - 110, 36, W - 36, 124], radius=44, fill=color)
    _ctext(d, (W - 73 - pw / 2, 80), txt, f_pill, "white", "mm")

    # logo + handle chip, bottom-left over the photo (owner, Dec 21 2026:
    # below on the left, just above the orange divider, not top-left)
    handle_txt = "@" + handle.lstrip("@") if handle else ""
    lg = _logo_circle(84)
    chip_w = 84 + 24 + (d.textlength(handle_txt, font=_font(36)) + 36 if handle_txt else 0)
    chip_top = split - 36 - 96
    d.rounded_rectangle([36, chip_top, 36 + chip_w, chip_top + 96], radius=48,
                        fill=(15, 27, 45, 215))
    if lg:
        bg.paste(lg, (42, chip_top + 6), lg)
        d = ImageDraw.Draw(bg, "RGBA")
    if handle_txt:
        d.text((150, chip_top + 48), handle_txt, font=_font(36), fill="white", anchor="lm")

    if price:
        _ctext(d, (56, split + 44), "دلوقتي", _font(34), SKY)
        _draw_price(d, 52, split + 82, price, 108, SUN,
                    max_w=600 if has_discount else 970)
    else:      # grouped collection: no single price to print
        _ctext(d, (56, split + 44), "لينك واحد.. عروض كتير", _font(36), SKY)
        _ctext(d, (52, split + 82), "تشكيلة عروض", _font(96), SUN)
    if has_discount:
        old = f"{_money(list_price)} جنيه"
        f_old = _font(48)
        ow = _cwidth(d, old, f_old)
        _ctext(d, (W - 56 - ow, split + 58), old, f_old, SOFT)
        # strike through the middle of the old-price text itself: the fixed
        # split+88 sat just above the glyphs (owner, Dec 23 2026), so take
        # the line's y from the drawn text's own bbox, as v1 does
        b = d.textbbox((W - 56 - ow, split + 58), _ar_visual(old),
                       font=f_old, anchor="la")
        ym = (b[1] + b[3]) // 2
        d.line([(b[0] - 6, ym), (b[2] + 6, ym)], fill=RED, width=6)
        save = f"وفّر {_money(list_price - price)} جنيه"
        f_save = _font(40)
        sw = _cwidth(d, save, f_save)
        d.rounded_rectangle([W - sw - 116, split + 140, W - 56, split + 216],
                            radius=38, fill=GREEN)
        _ctext(d, (W - 86 - sw / 2, split + 178), save, f_save, NAVY, "mm")
    out = BytesIO()
    bg.save(out, "JPEG", quality=90)
    return out.getvalue()


def make_card(product_img, discount, price, list_price, handle, s, cheap=False):
    """Card dispatcher: config card_style v2 = full-bleed design, else v1 panel."""
    if str((s or {}).get("card_style", "v1")).lower() == "v2":
        return _make_card_v2(product_img, discount, price, list_price, handle, s, cheap=cheap)
    return _make_card_v1(product_img, discount, price, list_price, handle, s, cheap=cheap)


def make_card_bytes(image_url, discount, price, list_price, s, cheap=False, bundle=None,
                    allow_no_photo=False):
    try:
        if bundle:      # one tile per variant, headline = the cheapest one
            data = make_bundle_card(bundle, price, s.get("channel_handle", ""), s)
            print(f"[card] ok bundle ({len(data) // 1024} KB)")
            return data
        img = download_image(image_url)
        if img is None and not allow_no_photo:
            print(f"[card] FAILED: could not download product image ({image_url})")
            return None
        data = make_card(img, discount, price, list_price, s.get("channel_handle", ""), s, cheap=cheap)
        print(f"[card] ok ({len(data) // 1024} KB)")
        return data
    except Exception as e:
        last = traceback.format_exc().strip().splitlines()[-3:]
        print(f"[card] FAILED: {type(e).__name__}: {e} | {' / '.join(x.strip() for x in last)}")
        return None


def _fit_label(d, text, max_w, size=23, floor=14):
    """Tile label: the biggest font size that fits the tile, then ellipsis if needed."""
    while size > floor:
        f = _font(size)
        if _cwidth(d, text, f) <= max_w:
            return text, f
        size -= 1
    f = _font(floor)
    while text and _cwidth(d, text + "...", f) > max_w:
        text = text[:-1]
    return (text.rstrip() + "...") if text else "", f


def make_bundle_card(bundle, headline_price, handle, s):
    """1080x1080 bundle card: one tile per variant with its own price, the cheapest
    as the headline. Same template, palette, font and footer as make_card()."""
    items = bundle["items"]
    n = len(items)
    W = H = 1080
    bg = Image.new("RGB", (W, H), SEA)
    d = ImageDraw.Draw(bg)
    top, bot = _hex(SEA), _hex(SEA_DEEP)
    for y in range(H):  # sea-blue vertical gradient
        t = y / H
        d.line([(0, y), (W, y)], fill=tuple(int(top[i] + (bot[i] - top[i]) * t) for i in range(3)))

    label = f"باقة · {n} منتجات"
    pf = _font(34)
    pb = d.textbbox((0, 0), _ar_visual(label), font=pf, anchor="la")
    pw = pb[2] - pb[0]
    d.rounded_rectangle([60, 56, 60 + pw + 80, 146], radius=45, fill=SUN)
    _ctext(d, (60 + (pw + 80) // 2, 101), label, pf, NAVY, "mm")

    d.rounded_rectangle([50, 174, 1030, 636], radius=40, fill="white")
    gap = 31 if n >= 3 else 32
    # the tiles share the 980 px card, so their width follows n: a five-item bundle
    # must still fit inside the frame (owner's cap is five, Dec 9 2026)
    tw = (980 - gap * (n - 1)) // n if n >= 3 else 444
    side = min(tw - 24, 244) if n >= 3 else 300
    total = tw * n + gap * (n - 1)
    x0 = 50 + (980 - total) // 2
    for i, it in enumerate(items):
        x = x0 + i * (tw + gap)
        d.rounded_rectangle([x, 194, x + tw, 616], radius=26, fill="#F7FAFD",
                            outline="#DCE9F3", width=3)
        img = download_image(it.get("image"))
        if img is not None:
            w, h = img.size
            sm = min(w, h)
            tile = min(side, max(1, round(sm * 2.0)))   # never upscale past 2x
            img = _on_white(img.crop(((w - sm) // 2, (h - sm) // 2,
                                      (w + sm) // 2, (h + sm) // 2)).resize((tile, tile), Image.LANCZOS))
            bg.paste(img, (x + (tw - tile) // 2, 216 + (side - tile) // 2))
        small = n >= 4 and tw < 250
        label, lf = _fit_label(d, it["short"] if _AR_RE.search(it["short"]) else it["short"].upper(), tw - 16,
                               18 if small else (23 if n >= 3 else 26))
        _ctext(d, (x + tw // 2, 194 + (306 if n >= 3 else 346)),
               label, lf, "#5A7184", "mm")
        # the price must never run into the next tile: fit it to this tile's width
        price_txt = f"{_money(it['price'])} جنيه"
        psize = 34 if small else (44 if n >= 3 else 46)
        while psize > 16 and _cwidth(d, price_txt, _font(psize)) > tw - 16:
            psize -= 2
        _ctext(d, (x + tw // 2, 194 + (356 if n >= 3 else 392)),
               price_txt, _font(psize), SEA_DEEP, "mm")

    _ctext(d, (60, 664), "يبدأ من", _font(36), SOFT)
    if bundle.get("save"):
        save_txt = f"وفّر {_money(bundle['save'])} جنيه"
        f = _font(38)
        sb = d.textbbox((0, 0), _ar_visual(save_txt), font=f, anchor="la")
        w, h = sb[2] - sb[0], sb[3] - sb[1]
        x1 = 1020 - w - 56
        d.rounded_rectangle([x1, 654, 1020, 654 + h + 34], radius=28, fill=GREEN)
        _ctext(d, ((x1 + 1020) // 2, 654 + (h + 34) // 2), save_txt, f, NAVY, "mm")
    _draw_price(d, 60, 700, headline_price, 96, SUN, max_w=700)
    _ctext(d, (60, 836), f"{n} أصناف · أمازون مصر", _font(34), SOFT)

    lg = _logo_circle(88)
    if lg:
        bg.paste(lg, (60, 972), lg)
    if handle:
        d.text((170 if lg else 60, 1016), "@" + handle.lstrip("@"),
               font=_font(40), fill=SOFT, anchor="lm")

    out = BytesIO()
    bg.save(out, "JPEG", quality=90)
    return out.getvalue()


# A network failure mid-send is ambiguous: Telegram may already have the post,
# so it is never retried and send_deal must not fall back to another form of
# the same post either (that is how duplicates happen). _post reports it with
# this marker instead of the plain None an explicit Telegram error returns.
_POST_AMBIGUOUS = {"ok": False, "ambiguous": True}
_TELEGRAM_RETRY_WAIT_CAP = 30     # seconds; a longer retry_after is not waited out


def _telegram_retry_wait(resp, body, status):
    """How long to wait before the one retry of an explicit 429/5xx."""
    wait = None
    if isinstance(body, dict):
        wait = (body.get("parameters") or {}).get("retry_after")
    if wait is None:
        wait = (getattr(resp, "headers", None) or {}).get("Retry-After")
    try:
        wait = float(wait)
    except (TypeError, ValueError):
        wait = 5.0 if status == 429 else 2.0
    return max(0.0, min(wait, _TELEGRAM_RETRY_WAIT_CAP))


def _post(method, payload, files=None):
    """One Telegram API call, retried exactly once on an explicit 429/5xx.

    Telegram saying "too many requests" or "server error" means the post was
    not accepted, so one retry (after retry_after, capped) is safe. Any other
    error is final, and a network timeout/exception is ambiguous -- the post
    may have landed -- so it is never retried.
    """
    url = f"https://api.telegram.org/bot{TOKEN}/{method}"
    for attempt in (0, 1):
        try:
            if files:
                for value in files.values():   # a retry re-reads the upload
                    stream = value[1] if isinstance(value, (tuple, list)) and len(value) > 1 else value
                    if hasattr(stream, "seek"):
                        try:
                            stream.seek(0)
                        except Exception:
                            pass
                resp = requests.post(url, data=payload, files=files, timeout=60)
            else:
                resp = requests.post(url, json=payload, timeout=30)
        except requests.RequestException as e:
            print(f"[!] Telegram {method} network error (not retried, "
                  f"the post may have landed): {e}")
            return dict(_POST_AMBIGUOUS)
        try:
            body = resp.json()
        except ValueError:
            body = None
        status = getattr(resp, "status_code", None)
        if isinstance(body, dict) and body.get("error_code"):
            status = body["error_code"]
        if resp.ok and not (isinstance(body, dict) and body.get("ok") is False):
            return body if isinstance(body, dict) else {}
        print(f"[!] Telegram {method} error:", (resp.text or "")[:300])
        if attempt == 0 and (status == 429 or (isinstance(status, int) and 500 <= status < 600)):
            wait = _telegram_retry_wait(resp, body, status)
            print(f"[!] Telegram {method} {status}: retrying once after {wait:g}s")
            time.sleep(wait)
            continue
        return None
    return None


def _truncate_caption(caption, limit=1024):
    """Caption cut to Telegram's limit without breaking its HTML.

    A photo caption over 1024 characters is rejected outright, which used to
    cost the branded card (the text fallback went out instead). Cutting the
    tail keeps the card; tags are closed and entities are never split.
    """
    caption = caption or ""

    def units(text):   # Telegram counts UTF-16 code units, emoji count double
        return len(text.encode("utf-16-le")) // 2

    if units(caption) <= limit:
        return caption
    out, stack, used = [], [], 0
    for token in re.findall(r"<[^>]+>|&[^;\s]+;|.", caption, flags=re.S):
        m = re.fullmatch(r"<(/?)([a-zA-Z][\w-]*)(?:\s[^>]*)?>", token)
        after = list(stack)
        if m:
            if m.group(1):
                if m.group(2).lower() in after:
                    after.remove(m.group(2).lower())
            elif not token.endswith("/>"):
                after.append(m.group(2).lower())
        closing = "".join(f"</{tag}>" for tag in reversed(after))
        if used + units(token) + 1 + len(closing) > limit:   # 1 = the ellipsis
            break
        out.append(token)
        used += units(token)
        stack = after
    text = "".join(out).rstrip()
    return text + "…" + "".join(f"</{tag}>" for tag in reversed(stack))


def bundle_buttons(key, s):
    """One inline button per product of a bundle: its own name, its own price, its
    own amazon.eg page carrying our tag. None for a normal single-product post."""
    b = BUNDLES.get(key)
    if not b:
        return None
    out = []
    for it in b["items"]:
        name = (it.get("cap_name") or it["short"]).strip()
        if len(name) > 40:
            name = name[:40].rstrip() + "…"
        out.append((f"🛒 {name} · {_money(it['price'])} جنيه", product_link(it["asin"], s)))
    return out


LAST_SENT = {}      # {"message_id": ...} of the last successful post, for the review log


def send_deal(caption, image_url, card, link, handle, buttons=None):
    """Post to the channel (and optionally a private chat).
    Returns how the FIRST target was posted: 'card', 'url-photo', 'text',
    'failed' or 'none' (nothing configured)."""
    if DRY_RUN:
        print("[dry-run] Would post (nothing sent):\n" + caption)
        return "none"
    if not TOKEN:
        print("[!] Telegram not configured. Would post:\n" + caption)
        return "none"
    targets = [t for t in (CHANNEL_ID, CHAT_ID) if t]
    if not targets:
        print("[!] No Telegram target set. Would post:\n" + caption)
        return "none"

    # a bundle post gets one button per product, so a reader can tap the one they want
    markup = _deal_markup(link, handle, buttons)

    photo_caption = _truncate_caption(caption, 1024)   # Telegram's photo-caption cap
    text_caption = _truncate_caption(caption, 4096)    # Telegram's message cap

    def _landed(reply):
        return bool(reply) and not reply.get("ambiguous")

    first_mode = None
    for chat in targets:
        mode = "failed"
        base = {"chat_id": chat, "caption": photo_caption, "parse_mode": "HTML"}
        reply = None
        if card:
            reply = _post(
                "sendPhoto",
                {**base, "reply_markup": json.dumps(markup)},
                files={"photo": ("deal.jpg", card, "image/jpeg")},
            )
            mode = "card" if _landed(reply) else "failed"
        # an ambiguous failure may already be on the channel: no fallback
        # form of the same post goes to this chat, or it would duplicate
        if not reply and image_url:
            reply = _post("sendPhoto", {**base, "photo": image_url, "reply_markup": markup})
            mode = "url-photo" if _landed(reply) else "failed"
        if not reply:
            reply = _post(
                "sendMessage",
                {"chat_id": chat, "text": text_caption, "parse_mode": "HTML", "reply_markup": markup},
            )
            mode = "text" if _landed(reply) else "failed"
        if _landed(reply) and chat == CHANNEL_ID:
            LAST_SENT["message_id"] = (reply.get("result") or {}).get("message_id")
        first_mode = first_mode or mode
        time.sleep(1.5)  # stay under Telegram's rate limits
    return first_mode

def _deal_markup(link, handle, buttons=None):
    rows = ([[{"text": label, "url": url}] for label, url in buttons] if buttons
            else [[{"text": "🛒 اشتري الآن", "url": link}]] if link else [])
    if handle:
        h = handle.lstrip("@")
        share = (f"https://t.me/share/url?url=https://t.me/{h}&text="
                 + quote("أقوى عروض أمازون مصر 🔥"))
        rows.append([{"text": "📤 شارك القناة مع صحابك", "url": share}])
    return {"inline_keyboard": rows}


def edit_caption(message_id, caption, link=None, handle=""):
    """Edit a channel post's caption in place (self-review repair). The buy
    button is rebuilt and passed back, or Telegram would drop it. Returns
    True only on an explicit ok; _post already retries one 429/5xx."""
    if DRY_RUN or not TOKEN or not CHANNEL_ID or not message_id:
        return False
    payload = {"chat_id": CHANNEL_ID, "message_id": message_id,
               "caption": _truncate_caption(caption, 1024), "parse_mode": "HTML"}
    if link:
        payload["reply_markup"] = json.dumps(_deal_markup(link, handle))
    reply = _post("editMessageCaption", payload)
    return bool(reply) and not reply.get("ambiguous") and reply.get("ok", True) is not False


def edit_media(message_id, card, caption, link=None, handle=""):
    """Replace a channel post's photo in place (logo-card repair), keeping the
    caption and buy button. Returns True only on an explicit ok."""
    if DRY_RUN or not TOKEN or not CHANNEL_ID or not message_id or not card:
        return False
    media = {"type": "photo", "media": "attach://deal.jpg",
             "caption": _truncate_caption(caption, 1024), "parse_mode": "HTML"}
    payload = {"chat_id": CHANNEL_ID, "message_id": message_id,
               "media": json.dumps(media)}
    if link:
        payload["reply_markup"] = json.dumps(_deal_markup(link, handle))
    reply = _post("editMessageMedia", payload,
                  files={"deal.jpg": ("deal.jpg", card, "image/jpeg")})
    return bool(reply) and not reply.get("ambiguous") and reply.get("ok", True) is not False


def delete_message(message_id):
    """Delete a channel post (duplicate found by self-review)."""
    if DRY_RUN or not TOKEN or not CHANNEL_ID or not message_id:
        return False
    reply = _post("deleteMessage", {"chat_id": CHANNEL_ID, "message_id": message_id})
    return bool(reply) and not reply.get("ambiguous") and reply.get("ok", True) is not False


# ---------- memory of what was already posted ----------
SCRIPT_VERSION = "2026-11-23-v8 (v6 + verdict expiry, idle when closed, seen.json untouched in dry-run, no CAPTCHA retry)"


# How long each part of the seen memory is kept. asins/fps guard against
# reposting a deal (60 days, as before); unknown-seller strikes fade in a
# week; lead posts are only re-read for a few days (build_lead_cards already
# cut them at 3), and a post held by quiet hours is only worth a day.
_SEEN_KEEP_DAYS = {"asins": 60, "fps": 60, "unknown": 7}
_LEADS_KEEP_DAYS = {"posts": 3, "quiet_seen": 1}


def _epoch(value):
    """A stored timestamp as a float, or None when it is not one."""
    if isinstance(value, dict):
        value = value.get("t")
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return float(value) if math.isfinite(value) else None


def _pruned_seen(seen, now=None):
    """seen with every expired entry dropped; the input is not mutated."""
    now = time.time() if now is None else now
    out = dict(seen) if isinstance(seen, dict) else {}
    for key, days in _SEEN_KEEP_DAYS.items():
        entries = out.get(key)
        if isinstance(entries, dict):
            cutoff = now - days * 86400
            out[key] = {k: v for k, v in entries.items()
                        if (_epoch(v) or 0) > cutoff}
    book = out.get("leads")
    if isinstance(book, dict):
        book = dict(book)
        for key, days in _LEADS_KEEP_DAYS.items():
            entries = book.get(key)
            if isinstance(entries, dict):
                cutoff = now - days * 86400
                book[key] = {k: v for k, v in entries.items()
                             if (_epoch(v) or 0) > cutoff}
        out["leads"] = book
    return out


def _backup_corrupt_seen(path, data):
    """Keep a copy of an unreadable seen file before anything replaces it."""
    try:
        for old in path.parent.glob(path.name + ".corrupt-*"):
            if old.read_bytes() == data:
                return old          # this exact corruption is already backed up
        backup = path.with_name(f"{path.name}.corrupt-{int(time.time())}")
        n = 1
        while backup.exists():
            n += 1
            backup = path.with_name(f"{path.name}.corrupt-{int(time.time())}-{n}")
        backup.write_bytes(data)
        return backup
    except Exception as e:
        print(f"[!] could not back up corrupt {path.name}: {e}")
        return None


def load_seen():
    """seen.json = {"asins": {asin: {"price", "t"}}, "fps": {fingerprint: t}}

    A corrupt file is backed up (seen.json.corrupt-<epoch>) and the run
    starts from an empty memory instead of crashing; the original is left
    in place until save_seen() atomically replaces it, so nothing is wiped
    without a copy surviving.
    """
    now = time.time()
    raw = {}
    if SEEN_FILE.exists():
        data = b""
        try:
            data = SEEN_FILE.read_bytes()
            raw = json.loads(data.decode("utf-8"))
            if not isinstance(raw, dict):
                raise ValueError("top level is not an object")
            for key in ("asins", "fps", "unknown", "leads"):
                if key in raw and not isinstance(raw[key], dict):
                    raise ValueError(f"{key} is not an object")
        except Exception as e:
            backup = _backup_corrupt_seen(SEEN_FILE, data)
            print(f"[!] seen.json unreadable ({e}); starting empty"
                  + (f", corrupt copy kept at {backup.name}" if backup else ""))
            raw = {}
    if "asins" not in raw:  # migrate old flat format {asin: price}
        raw = {
            "asins": {
                k: {"price": v, "t": now}
                for k, v in raw.items()
                if isinstance(v, (int, float)) and not isinstance(v, bool)
            },
            "fps": {},
        }
    raw.setdefault("fps", {})
    raw.setdefault("unknown", {})   # asin -> {"n": strikes, "t": last failure}
    for _extra in SEEN_EXTRA:      # merge the other workflow's memory (read-only)
        try:
            _other = json.loads(Path(_extra).read_text(encoding="utf-8"))
        except Exception:
            continue
        if not isinstance(_other, dict):
            continue
        for _a, _v in (_other.get("asins") or {}).items():
            _cur = raw["asins"].get(_a)
            if not _cur or (_epoch(_v) or 0) > (_epoch(_cur) or 0):
                raw["asins"][_a] = _v
        for _f, _t in (_other.get("fps") or {}).items():
            if _epoch(_t) is not None:
                raw["fps"][_f] = max(_t, raw["fps"].get(_f, 0)
                                     if _epoch(raw["fps"].get(_f)) is not None else 0)
    return _pruned_seen(raw, now)


def save_seen(seen):
    """Write seen.json atomically: temp file in the same folder, fsync, replace.

    A run killed mid-write leaves the previous seen.json intact instead of a
    truncated one the next run would have to discard. Expired entries are
    pruned on the way out too, so the file cannot grow without bound.
    """
    out = {k: v for k, v in _pruned_seen(seen).items()
           if not (k == "unknown" and not v)}
    SEEN_FILE.parent.mkdir(parents=True, exist_ok=True)
    tmp = SEEN_FILE.with_name(f".{SEEN_FILE.name}.tmp-{os.getpid()}")
    try:
        with open(tmp, "w", encoding="utf-8") as f:
            f.write(json.dumps(out, ensure_ascii=False, indent=1))
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, SEEN_FILE)
    except BaseException:
        try:
            tmp.unlink()
        except OSError:
            pass
        raise
    try:   # make the rename itself durable, where the platform allows it
        fd = os.open(SEEN_FILE.parent, os.O_RDONLY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)
    except OSError:
        pass


_AR_FOLD = str.maketrans({"إ": "ا", "أ": "ا", "آ": "ا", "ة": "ه", "ى": "ي",
                          "ؤ": "و", "ئ": "ي", "ـ": ""})


def fingerprint(title, price):
    """Same product sold as several variants/ASINs gets the same fingerprint.

    The title is normalized (case, punctuation, Arabic letter variants and
    diacritics, Arabic-Indic digits) and the price is exact: 73.50 and 74
    are different deals, where the old nearest-10 rounding merged them.
    """
    text = unicodedata.normalize("NFKC", clean_title(title or "")).lower()
    text = "".join(c for c in text if not unicodedata.combining(c))
    text = text.translate(_AR_FOLD)
    text = "".join(str(unicodedata.digit(c)) if c.isdigit() and not c.isascii() else c
                   for c in text)
    words = re.sub(r"[^a-z0-9\u0600-\u06ff]+", " ", text).split()
    try:
        exact = f"{float(price):.2f}"
    except (TypeError, ValueError):
        exact = ""
    return f"{' '.join(words[:8])}|{exact}"


def is_recent(t, days):
    return (time.time() - t) < days * 86400


def paged(url, page):
    if page == 1:
        return url
    sep = "&" if "?" in url else "?"
    return f"{url}{sep}page={page}"


def page_hint(html):
    """Short description of a page that held no products (for the log)."""
    try:
        soup = BeautifulSoup(html, "html.parser")
        title = soup.title.get_text(" ", strip=True) if soup.title else "(no title)"
        text = soup.get_text(" ", strip=True)[:140]       # what the page actually says
        return f"{title[:60] or '(no title)'} | text: {text or '(no visible text)'}"
    except Exception:
        return "(unreadable)"


# Owner (Dec 21 2026): no affiliate disclosure line at all.
DEFAULT_DISCLOSURE = ""


def alert_owner(text, live):
    """Private heads-up to the owner (TELEGRAM_CHAT_ID), never to the channel."""
    if live and TOKEN and CHAT_ID:
        _post("sendMessage", {"chat_id": CHAT_ID, "text": text})
    else:
        print(f"[alert] (dry-run / no private chat) would tell the owner: {text}")


REVIEW_LOG = BASE / "review_log.jsonl"
COLLECTION_DRAFT = BASE / "collection_draft.json"


def review_record(d, caption, s, facts):
    """One line per published post: what went out, what the page said in the same
    run, and any difference. main reads this to build the post's review package
    (owner, Dec 10 2026)."""
    src = LEAD_SOURCE_TEXT.get(d["asin"])
    if isinstance(src, dict):
        src = src.get("quote") or json.dumps(src, ensure_ascii=False)
    rec = {
        "t": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "id": LAST_SENT.get("message_id"),
        "asin": d["asin"],
        "title": d["title"],
        "caption": caption,
        "source": src,
        "source_post": s.get("_review_source_post"),
        "page": facts,
        "diffs": ["مطابق"],
    }
    with REVIEW_LOG.open("a", encoding="utf-8") as f:
        f.write(json.dumps(rec, ensure_ascii=False) + "\n")
    print(f"[review] {d['asin']}: record written (post {rec['id']})")


def shape_action(shape, n_found):
    """What a post that named n_found products should do (owner, Dec 12 2026):
    single_only drops the whole post, separate gives each product its own post,
    bundle keeps them in one post, hold waits for a decision."""
    if n_found <= 1:
        return "queue"
    if shape == "single_only":
        return "skip_multi"
    if shape == "hold":
        return "hold"
    if shape == "separate":
        return "each"
    return "bundle"


def page_pace(ctx, s=None):
    """A random, human-looking gap before opening an Amazon page (owner, Dec 12 2026):
    3-8 s before the first page of the run, 6-12 s between pages, and a 20-35 s pause
    every 3-4 pages. The gap is logged so the block rate can be compared with it."""
    n = ctx.get("lead_pages", 0) + 1
    ctx["lead_pages"] = n
    bump(ctx, "pages_fetched")
    if n == 1:
        wait, kind = random.uniform(3, 8), "first page"
    else:
        every = ctx.setdefault("lead_pace_every", random.choice([3, 4]))
        if (n - 1) % every == 0:
            wait, kind = random.uniform(20, 35), f"pause after {every} pages"
        elif ctx.get("lead_blocks_run"):
            # a page was already blocked in this run: slow down instead of stopping
            wait, kind = random.uniform(12, 20), "after a block"
        else:
            wait, kind = random.uniform(6, 12), "between pages"
    print(f"[pace] page {n}: {kind} -> wait {wait:.1f}s")
    ctx["last_pace_wait"] = wait
    time.sleep(wait)
    return wait


def record_run_stats(seen, stats, day=None, tz=None):
    """Keep this run's counters in the state, per day, so the daily report can say
    why a run produced nothing without reading the run log (owner, Dec 12 2026)."""
    book = seen.setdefault("leads", {})
    zone = tz or timezone.utc
    day = day or datetime.now(zone).date()
    day = day.isoformat() if hasattr(day, "isoformat") else str(day)
    per = book.setdefault("stats", {}).setdefault(day, {})
    for key, val in (stats or {}).items():
        per[key] = per.get(key, 0) + val
    book["last_run"] = {"at": datetime.now(zone).isoformat(timespec="seconds"),
                        "stats": dict(stats or {})}
    book["stats"] = {d: book["stats"][d] for d in sorted(book["stats"])[-7:]}
    return per


def bump(ctx, key, n=1):
    """One counter per skip/outcome, printed as the end-of-run summary so a
    silent run explains itself in one line."""
    st = ctx.setdefault("stats", {})
    st[key] = st.get(key, 0) + n


def _recent_iso(ts, days):
    try:
        return (datetime.now(timezone.utc) - datetime.fromisoformat(ts)).days < days
    except (TypeError, ValueError):
        return False


def _iso_epoch(ts):
    try:
        return datetime.fromisoformat(ts).timestamp()
    except (TypeError, ValueError):
        return None


def repost_blocked(prev_price, prev_epoch, price, s):
    """True when the same product must not go out again yet (owner, Dec 11 2026).

    Nothing comes back before repost_after_days (24 h). Between 24 h and
    repost_hard_days (48 h) only a price at least repost_min_drop (10%) below the
    last posted price brings it back. After 48 h any price does."""
    if not prev_epoch or not prev_price:
        return False
    age = time.time() - prev_epoch
    if age < s["repost_after_days"] * 86400:
        return True
    if age < s.get("repost_hard_days", 2) * 86400:
        return price > prev_price * (1 - s["repost_min_drop"])
    return False


def already_posted(asin, price, seen, posted, s):
    """The only duplicate rule (owner, Dec 11 2026): one skip reason, the same ASIN
    whatever channel it came from. 24 h is the floor, 48 h the ceiling; in between
    a real price drop is what earns a repost (see repost_blocked). Reads the shared
    seen.json memory plus each platform's own log."""
    prev = seen["asins"].get(asin)
    if prev and repost_blocked(prev.get("price"), prev.get("t"), price, s):
        return True
    prev_price = (prev or {}).get("price")
    platforms = ("telegram",) if s.get("split_mode") == "mirror" else ("telegram", "facebook")
    for platform in platforms:
        ep = _iso_epoch(posted.get(platform, {}).get(asin))
        if ep and repost_blocked(prev_price, ep, price, s):
            return True
    return False


BUNDLE_OVERLAP_HOLD_HOURS = 6   # a bundle waits this long after one of its items went
                               # out on its own, so the channel never shows the same
                               # product twice in a row (posts 2032/2033, Dec 9 2026).
                               # The bundle is the fuller post, so it is never trimmed:
                               # it goes out whole once the window passes. A single can
                               # only post once per repost window, so the
                               # wait is always bounded.


def bundle_items_posted_recently(bundle, seen, hours=BUNDLE_OVERLAP_HOLD_HOURS):
    """Which of this bundle's items went out on their own inside the hold window."""
    cutoff = time.time() - hours * 3600
    return [it["asin"] for it in (bundle or {}).get("items", [])
            if (seen["asins"].get(it["asin"]) or {}).get("t", 0) > cutoff]


def bundle_members_in(deals):
    """ASINs that appear inside a bundle queued in the same run."""
    members = set()
    for d in deals:
        members.update(it["asin"] for it in (BUNDLES.get(d["asin"]) or {}).get("items", []))
    return members


def publish_telegram(deals, ctx):
    s, tz, seen = ctx["s"], ctx["tz"], ctx["seen"]
    if "channel_asins" not in ctx:
        # t.me/s/<name> is case-sensitive and the preview handle is not always
        # the same casing as the @handle used in captions, so the config names it.
        ctx["channel_asins"] = channel_recent_asins(
            s.get("channel_preview") or s.get("channel_handle") or "Offerhunter2026",
            s.get("repost_hard_days", 2))
        if ctx["channel_asins"]:
            print(f"[channel] {len(ctx['channel_asins'])} ASINs already on the channel "
                  f"inside the repost window")
    failures = 0
    posted_bundle_items = set()   # ASINs inside a bundle that already went out in this run
    bundle_members = bundle_members_in(deals)   # ...or that a queued bundle carries
    for d in deals:
        if permanently_blocked(d["asin"], ctx):
            bump(ctx, "skip_permanent_block")
            continue
        if d["asin"] in posted_bundle_items:
            print(f"[skip] {d['asin']}: already inside the bundle posted a moment ago")
            continue
        if d["asin"] in bundle_members:
            # the bundle is the fuller post: the single steps aside, in this run only
            print(f"[skip] {d['asin']}: the same product goes out inside a bundle in this run")
            continue
        if on_channel_recently(d, ctx.get("channel_asins") or {}, seen, s):
            print(f"[skip] {d['asin']}: already on the channel inside the repost "
                  f"window -> not posting it again")
            bump(ctx, "skip_on_channel")
            continue
        if failures >= 3:
            print("[telegram] stopping after 3 failures")
            break
        now_l = datetime.now(tz)
        if ctx["base_tg"] + ctx["tg_added"] >= s["max_alerts_per_day"]:
            d["cand"]["deferred"] = True
            bump(ctx, "deferred")
            print(f"[defer] {d['asin']} (telegram): daily cap -> "
                  f"posts in the first run under the cap")
            continue
        caption = build_caption(
            d["title"], d["price"], d["list_price"], d["discount"], d["s_deal"],
            tags_for(d["source"], s), d["info"], d["cat"], promo=d.get("promo"),
            cheap=d.get("cheap_only", False), bundle=BUNDLES.get(d["asin"]),
            offer_line=LEAD_OFFER_LINES.get(d["asin"]) if s.get("offer_reading") else None,
        )
        # A collection bundle goes to the owner as a draft before it is published
        # (owner, Dec 10 2026): the first one is reviewed, then the switch is turned
        # off. The post is not marked as seen, so it comes back on the next run.
        coll = (BUNDLES.get(d["asin"]) or {}).get("collection_url")
        if coll and s.get("collection_draft_pending", True):
            try:
                COLLECTION_DRAFT.write_text(json.dumps({
                    "collection_url": coll, "key": d["asin"], "caption": caption,
                    "buttons": bundle_buttons(d["asin"], s) or [],
                    "items": [{"asin": i["asin"], "price": i["price"],
                               "title": i["title"]} for i in BUNDLES[d["asin"]]["items"]],
                }, ensure_ascii=False, indent=1), encoding="utf-8")
                print(f"[collection] draft written for {d['asin']} -> collection_draft.json")
            except Exception as e:
                print(f"[collection] could not write the draft ({e})")
            continue
        # Pre-publish check (owner, Dec 10 2026): every number and name the caption
        # prints must be read from the product page in this same run. A value that
        # cannot be read, or that differs from the page, stops the post here and is
        # reported: nothing goes out on a guess.
        if s.get("precheck", True):
            try:
                res = precheck.check(d, caption, s,
                                     html=(ctx.get("prod_cache") or {}).get(d["asin"]))
            except PageBlocked as e:
                remember_product_block(d["asin"], e, ctx)
                bump(ctx, "blocked_pages")
                res = {"ok": False, "problems": [f"التشيك نفسه وقع ({str(e)[:120]})"],
                       "facts": None, "diffs": []}
            except Exception as e:
                res = {"ok": False, "problems": [f"التشيك نفسه وقع ({str(e)[:120]})"],
                       "facts": None, "diffs": []}
            if res["ok"]:
                ctx.setdefault("precheck_facts", {})[d["asin"]] = res["facts"]
            if not res["ok"]:
                print(f"[block] {d['asin']}: " + " | ".join(res["problems"]))
                bump(ctx, "blocked_precheck")
                ctx.setdefault("blocked", []).append(
                    {"asin": d["asin"], "title": d["title"], "problems": res["problems"]})
                alert_owner("⛔️ بوست وقف قبل النشر (" + d["asin"] + ")\n"
                            + "\n".join("• " + x for x in res["problems"][:6]), not DRY_RUN)
                continue
        # dry-run: no image download/upload at all. Everything else gets the same
        # branded card, including lead items with no discount (the card shows a
        # DEAL badge instead of a percentage), so every post looks the same.
        card = None if DRY_RUN else make_card_bytes(
            d["image"], d.get("discount") or 0, d["price"], d.get("list_price"),
            d["s_deal"], cheap=bool(d.get("cheap_only")), bundle=BUNDLES.get(d["asin"])
        )
        mode = send_deal(caption, d["image"], card, d["link"], s.get("channel_handle", ""),
                         buttons=bundle_buttons(d["asin"], s))
        print(f"[post][telegram] {d['asin']} mode={mode} | {d['title'][:60]}")
        if DRY_RUN:   # simulated: remember only in the dry-run log, never in seen.json
            d["cand"]["deferred"] = False
            ctx["posted_new"]["telegram"][d["asin"]] = weekly._iso(now_l)
            ctx["tg_added"] += 1
            ctx["tg_published"].append(d)
            continue
        if mode in ("failed", "none"):
            failures += 1   # not remembered, will retry next run
            continue
        d["cand"]["deferred"] = False   # posted: no longer waiting on anything
        now = time.time()
        seen["asins"][d["asin"]] = {"price": d["price"], "t": now}
        bundle = BUNDLES.get(d["asin"]) or {}
        # The queue record is keyed by the ASIN set the source post named, which is
        # wider than the set that survived the per-item checks. Without this the
        # record still looks unposted, the re-queue rule rebuilds it next run, and a
        # fuller bundle goes out a second time (posts 2014/2015 and 2020/2023).
        src_key = bundle.get("source_key")
        if src_key and src_key != d["asin"]:
            seen["asins"][src_key] = {"price": d["price"], "t": now}
        for it in bundle.get("items", []):
            # the bundle carried this variant: a single post of the same ASIN
            # inside the 24 h window must not go out again, in this run or later
            posted_bundle_items.add(it["asin"])
            prev_it = seen["asins"].get(it["asin"])
            if not prev_it or prev_it["t"] < now:
                seen["asins"][it["asin"]] = {"price": it["price"], "t": now}
        seen["fps"][d["fp"]] = now
        save_seen(seen)     # remember immediately, even if the run dies later
        source_post = (seen.get("leads", {}).get("asins", {}).get(d["asin"], {}).get("source_post")
                       if ctx.get("leads_only") else None)
        if source_post:
            bump(ctx, f"lead_published.{source_post.split('/')[0]}")
            print(f"[leads] {source_post}: published #{LAST_SENT.get('message_id')}")
        if s.get("review_log", True):
            try:
                review_record(d, caption, {**s, "_review_source_post": source_post}, ctx.get("precheck_facts", {}).get(d["asin"]))
            except Exception as e:
                print(f"[review] {d['asin']}: could not write the review record ({e})")
        ctx["tg_added"] += 1
        ctx["tg_published"].append(d)
        lo, hi = s["delay_between_posts"]
        wait = random.uniform(lo, hi)
        print(f"   waiting {wait:.0f}s before the next one")
        time.sleep(wait)


FB_PAGE_MIN_GAP_MINUTES = 110      # one page post at most every 110 minutes
FB_PAGE_WINDOW = (9, 21)            # Cairo hours: first allowed 09:00, last allowed before 21:00


def fb_page_slot_open(posted_fb, now_l, gap_range=None):
    """Page cadence gate (owner's rule, Dec 8 2026): the Facebook page gets a post
    only if the previous page post is at least 110 minutes old, and only between
    09:00 and 21:00 Cairo. Telegram is unaffected: in split mode a deal skipped
    here stays pending for a later run, like the quiet-hours / daily-cap skip."""
    if not (FB_PAGE_WINDOW[0] <= now_l.hour < FB_PAGE_WINDOW[1]):
        return False
    if not posted_fb:
        return True
    try:
        last = max(datetime.fromisoformat(v) for v in posted_fb.values())
    except (TypeError, ValueError):
        return True
    if last.tzinfo is None:
        last = last.replace(tzinfo=timezone.utc)
    return (now_l - last.astimezone(now_l.tzinfo)) >= timedelta(minutes=fb_gap_minutes(last, gap_range))


def fb_gap_minutes(last, gap_range=None):
    """The wait after a page post is not a fixed number: it is drawn between the two limits
    (owner, Dec 17 2026: no fixed rhythm, so the page never looks like a bot or spam).
    The draw is derived from the last post's own time, so every run agrees on it and it
    does not need to be stored."""
    lo, hi = (gap_range or (FB_PAGE_MIN_GAP_MINUTES, FB_PAGE_MIN_GAP_MINUTES))
    lo, hi = float(lo), max(float(lo), float(hi))
    return random.Random(int(last.timestamp())).uniform(lo, hi)


def publish_facebook(deals, ctx):
    s, tz = ctx["s"], ctx["tz"]
    if not deals:
        return
    creds, fb_dry, today = ctx["fb_creds"], ctx["fb_dry"], ctx["today"]
    meta = ctx["st0"].get("facebook", {})

    # token health: once per day, before the first post of the day
    # only a GOOD result is remembered for the day: a bad one is re-checked every
    # run, so fixing the token takes effect immediately instead of tomorrow
    chk = meta.get("token_check") or {}
    if chk.get("date") == today and chk.get("valid") is True:
        valid = True
    else:
        res = fbp.validate_facebook_token(creds, s, fb_dry, print)
        valid = res["valid"]
        if not fb_dry and valid:   # a simulated or failed check is never cached
            ctx["fb_meta"]["token_check"] = {"date": today, "valid": True, "error_code": None}
        if res.get("reason"):
            print(f"[facebook] token check: {res['reason']}")
        if res.get("missing_scopes"):
            print(f"[facebook] WARNING token lacks scopes: {res['missing_scopes']}")

    def stop_for_bad_token():
        print("[facebook] token invalid/expired -> Facebook posting stopped (Telegram unaffected)")
        if not fb_dry:   # forget any cached "good" verdict
            ctx["fb_meta"]["token_check"] = {"date": today, "valid": None, "error_code": 190}
        if meta.get("alert_date") != today:
            alert_owner("⚠️ توكن صفحة الفيسبوك محتاج يتجدد - نشر الفيسبوك واقف والتليجرام شغال عادي.",
                        not fb_dry)
            ctx["fb_meta"]["alert_date"] = today

    if not valid:
        stop_for_bad_token()
        return

    disclosure = disclosure_text(s)
    for d in deals:
        # the blocklist holds products Amazon once refused to show the bot; a direct-mode
        # post never opens Amazon, so that history says nothing about it
        if d.get("fb_text") is None and permanently_blocked(d["asin"], ctx):
            bump(ctx, "skip_permanent_block")
            continue
        now_l = datetime.now(tz)
        posted_fb = dict(ctx["st0"].get("posted", {}).get("facebook", {}) or {})
        posted_fb.update(ctx.get("posted_new", {}).get("facebook", {}) or {})
        slot_open = fb_page_slot_open(posted_fb, now_l, s.get("fb_gap_minutes"))
        if (
            ctx["base_fb"] + ctx["fb_added"] >= s["fb_max_per_day"]
            or not slot_open
        ):
            if s.get("split_mode") == "mirror":
                bump(ctx, "fb_skipped_cap")
                why = "cadence gate" if not slot_open else "daily cap"
                print(f"[skip] {d['asin']} (facebook): {why} (mirror mode)")
                continue
            d["cand"]["deferred"] = True
            bump(ctx, "deferred")
            print(f"[defer] {d['asin']} (facebook): daily cap -> "
                  f"posts in the first run under the cap")
            continue
        if s.get("split_mode") == "mirror" and repost_blocked(
                ((ctx["seen"].get("asins") or {}).get(d["asin"]) or {}).get("price"),
                _iso_epoch(ctx["st0"]["posted"].get("facebook", {}).get(d["asin"])),
                d["price"], s):
            bump(ctx, "fb_already_posted")
            print(f"[skip] {d['asin']} (facebook): already posted there recently")
            continue
        card = None
        handle = (s.get("channel_handle") or "").lstrip("@")
        channel_link = f"https://t.me/{handle}" if handle and s.get("facebook_promote_channel", True) else None
        if d.get("fb_text") is not None:
            # direct mode: the post is already written (same words and card as Telegram)
            text, card = d["fb_text"], (None if fb_dry else d.get("fb_card"))
        elif s.get("facebook_mirror_telegram", True):
            # identical to the Telegram post (same caption lines, prices included,
            # same branded card); only HTML is stripped and the buy link is a line
            caption = build_caption(
                d["title"], d["price"], d["list_price"], d["discount"], d["s_deal"],
                tags_for(d["source"], s), d["info"], d["cat"], buy_link=d["link"],
                promo=d.get("promo"), channel_link=channel_link,
                cheap=d.get("cheap_only", False), bundle=BUNDLES.get(d["asin"]),
            )
            text = fbf.mirror_telegram_post(caption, affiliate_on(s), disclosure)
            if not fb_dry and not d.get("promo_only"):   # dry-run: no image download at all
                card = make_card_bytes(d["image"], d["discount"], d["price"],
                                       d["list_price"], d["s_deal"])
        else:
            text = fbf.format_facebook_post(d, s, affiliate_on(s), disclosure)
        mode = fbp.post_deal_to_facebook(d, text, s, creds, None, fb_dry, print, image_bytes=card)
        print(f"[post][facebook] {d['asin']} mode={mode} | {d['title'][:60]}")
        if mode == "token_error":
            stop_for_bad_token()
            return
        # ONE attempt per deal: even a failed/unclear post is remembered so it is
        # never retried (a retry could double-post). Never moved to Telegram.
        # (a simulated post is remembered only in the dry-run state file, so it can
        # never block a real Telegram/Facebook post when another platform is live)
        if not fb_dry or ctx["record_sim"]:
            ctx["posted_new"]["facebook"][d["asin"]] = weekly._iso(now_l)
            if mode != "failed":
                ctx["fb_added"] += 1
        if mode != "failed":
            d["cand"]["deferred"] = False   # posted: no longer waiting on anything
        if not fb_dry:
            lo, hi = s["fb_delay_between_posts"]
            time.sleep(random.uniform(lo, hi))


def main():
    config = json.loads(CONFIG_FILE.read_text(encoding="utf-8"))
    leads_only = "--leads-only" in sys.argv
    if leads_only:      # fast run: lead channels only, no Amazon search pages
        config["sources"] = []
        print("[leads] leads-only run: Amazon search sources disabled")
    # Two workflows share one config: the env lets each run pick its own mode.
    # LEAD_CHANNELS="" turns leads off for the Amazon scan run; LEAD_CHANNELS="A,B"
    # overrides the list; LEAD_MIRROR_ALL=true mirrors every lead post.
    cfg_settings = config.setdefault("settings", {})
    if "LEAD_CHANNELS" in os.environ:
        cfg_settings["lead_channels"] = [c.strip() for c in os.environ["LEAD_CHANNELS"].split(",") if c.strip()]
        print(f"[leads] channels from env: {cfg_settings['lead_channels'] or 'none'}")
    if "LEAD_DIRECT" in os.environ:
        cfg_settings["lead_direct"] = os.environ["LEAD_DIRECT"].strip().lower() in ("1", "true", "yes", "on")
        print(f"[leads] direct mode from env: {cfg_settings['lead_direct']}")
    if "LEAD_MIRROR_ALL" in os.environ:
        cfg_settings["lead_mirror_all"] = os.environ["LEAD_MIRROR_ALL"].strip().lower() in ("1", "true", "yes", "on")
        print(f"[leads] mirror_all from env: {cfg_settings['lead_mirror_all']}")
    s = {
        "min_discount": 30,
        "suspicious_discount": 90,
        "min_list_price": 1000,
        "pages_per_source": 3,
        "telegram_per_run": 10,     # per run: 10 for Telegram + 10 for Facebook,
        "fb_per_run": 10,           # never the same ASIN on both
        "only_sold_by_amazon": False,        # True = Amazon as seller only
        "require_shipped_by_amazon": True,   # never post items not shipped by Amazon
        "max_product_checks": 80,            # cap product-page lookups per run
        "recheck_seller_days": 7,            # re-verify fulfillment after this long out of the search results
        "unknown_strikes_skip": 3,           # stop re-fetching an ASIN whose seller stays unreadable
        "max_consecutive_empty_pages": 4,    # stop the run if Amazon keeps returning empty pages
        "delay_between_posts": [30, 40],
        "fb_delay_between_posts": [5, 10],
        "dry_run": True,            # GLOBAL LOCK: nothing is published until false
        "weekly_live": False,       # weekly digest/pin/poll; also needs dry_run=false
        "growth_mode": True,        # links WITHOUT the affiliate tag (tag stays in config)
        "facebook_show_prices": False,   # only used when facebook_mirror_telegram is false
        "lead_channels": [],               # public Telegram channels to take product codes from (empty = off)
        "lead_posts_per_run": 20,          # newest posts read per channel per run
        "lead_min_discount": 1,            # minimum discount for deals that come from lead channels (the 30% min_discount applies to Amazon scanning only)
        "lead_max_checks": 8,              # product pages opened for leads per run
        "offer_reading": False,            # read the offer a post states and confirm it on the page
        "collection_items": 5,             # products taken from a search/catalogue link
        "collection_shape": "hold",        # hold | bundle | separate | single_only (owner decides)
        "standby_channels": [],            # read only when an active channel stalls (owner, Dec 12 2026)
        "standby_enabled": False,          # one flag turns the standby rotation off
        "standby_max": 2,                  # standbys that may stand in at once
        "standby_stall_hours": 24,         # an active channel with no new product this long is stalled
        "precheck": True,                  # compare every printed fact with the page before posting
        "review_log": True,                # keep a review record per published post
        "split_mode": "split",             # split = deals divided between platforms; mirror = Facebook repeats Telegram's posts (up to fb_per_run per run)
        "promo_deals": "log",              # off | log (detect + log only) | on (publish them)
        "promo_min_effective_discount": 25,  # buy1get1=50, buy2get1=33, buy1+50%off 2nd=25
        "facebook_mirror_telegram": True,    # Facebook post = the Telegram post (prices included)
        "facebook_promote_channel": True,    # Facebook posts also carry the Telegram channel link
        "fb_graph_version": "v27.0",
        "fb_max_per_day": 10,
        "timezone": "Africa/Cairo",
        "max_alerts_per_day": 10,   # daily cap on individual Telegram posts
        "quiet_hours": None,        # {"start": "00:00", "end": "09:00"} = no posting
        "repost_after_days": 1,    # floor: same ASIN inside 24 h never comes back
        "repost_hard_days": 2,     # ceiling: after 48 h it comes back at any price
        "repost_min_drop": 0.10,   # 24-48 h: only a drop this big earns the repost
        **config.get("settings", {}),
    }
    global DRY_RUN
    DRY_RUN = bool(s["dry_run"])
    categories = config.get("categories") or [cats.default_category([])]
    cats.validate(categories)
    config["categories"] = categories
    tz = weekly.tz_of(s["timezone"])

    fb_creds = fbp.creds_from_env()
    fb_dry = DRY_RUN or fbp.fb_dry_run() or not fbp.creds_complete(fb_creds, need_app=True)
    if not DRY_RUN and not fbp.fb_dry_run() and fb_dry:
        print("[facebook] FB_DRY_RUN=false but FB_* secrets are incomplete -> staying in dry-run")
    tg_live = (not DRY_RUN) and bool(TOKEN) and bool(CHANNEL_ID or CHAT_ID)
    weekly_live = (not DRY_RUN) and bool(s["weekly_live"]) and bool(TOKEN) and bool(CHANNEL_ID)
    any_live = tg_live or weekly_live or not fb_dry
    _env_state = os.environ.get("STATE_FILE")   # lets a second workflow keep its own state
    state_file = Path(_env_state) if _env_state else botstate.state_path(BASE, any_live)
    print(f"scanner version: {SCRIPT_VERSION}")
    print(
        f"mode: dry_run={DRY_RUN} telegram_live={tg_live} facebook_live={not fb_dry} "
        f"weekly_live={weekly_live} growth_mode={s['growth_mode']} state={state_file.name}"
    )
    print(
        f"limits: per_run telegram={s['telegram_per_run']} facebook={s['fb_per_run']} | "
        f"daily telegram={s['max_alerts_per_day']} facebook={s['fb_max_per_day']} | "
        f"quiet={s['quiet_hours']} tz={s['timezone']} | min_discount={s['min_discount']}"
    )
    print(
        f"handle={s.get('channel_handle') or '(none)'} logo={'yes' if LOGO_FILE.exists() else 'MISSING'} "
        f"channel={'set' if CHANNEL_ID else 'NOT SET'} links={'affiliate-tagged' if affiliate_on(s) else 'plain (no tag)'}"
    )
    seller_cache = {}
    live_cache = {}
    title_cache = {}
    checks = 0
    seen = load_seen()
    st0 = botstate.load(state_file)
    # Each workflow owns its state file. Read the other file's exclusions but
    # never write the other workflow's state (avoids competing Git writes).
    blocked_products = dict(st0["blocked"])
    for peer in (BASE / botstate.PROD_FILE, BASE / "bot_state.leads.json"):
        if peer.resolve() != state_file.resolve() and peer.exists():
            for asin, entry in botstate.load(peer)["blocked"].items():
                blocked_products.setdefault(asin, entry)
    cands = {a: dict(c) for a, c in st0["candidates"].items() if a not in blocked_products}
    today = datetime.now(tz).date().isoformat()
    ctx = {
        "s": s, "tz": tz, "seen": seen, "st0": st0, "today": today,
        "blocked_products": blocked_products, "blocked_state_file": state_file,
        "candidate_records": cands,
        "fb_creds": fb_creds, "fb_dry": fb_dry,
        "base_tg": weekly.daily_count(st0, today),
        "base_fb": weekly.daily_count(st0, today, "facebook"),
        "record_sim": not any_live,
        "tg_added": 0, "fb_added": 0, "tg_published": [], "leads_only": leads_only,
        "posted_new": {"telegram": {}, "facebook": {}}, "fb_meta": {},
    }
    print(f"loaded memory: {len(seen['asins'])} products already posted")

    mirror = s["split_mode"] == "mirror"
    per_run_total = s["telegram_per_run"] if mirror else s["telegram_per_run"] + s["fb_per_run"]
    pending = []     # deals collected this run (up to 20), published after the scan
    scanned, failures, pages_tried = 0, 0, 0
    empty_run, stop_all, stop_checks = 0, False, False
    promo_logged = set()
    # Quiet hours (02:00-07:00 Cairo in config): nothing posts. The direct
    # lead run still runs so quiet-hour deals are marked read and discarded,
    # never queued for the morning; the Amazon scan path stays idle.
    quiet_now = weekly.in_quiet_hours(datetime.now(tz), s.get("quiet_hours"))
    if quiet_now:
        print("[idle] quiet hours -> no posting; lead deals discarded, not queued")
    # Both platforms closed (daily caps reached): scanning would only produce
    # deals that are deferred anyway.
    tg_closed = ctx["base_tg"] >= s["max_alerts_per_day"]
    fb_closed = ctx["base_fb"] >= s["fb_max_per_day"]
    if tg_closed and (fb_closed or mirror):   # mirror: Facebook only follows Telegram
        stop_all = True
        why = "daily caps reached"
        print(f"[idle] {why} on both platforms -> no Amazon requests this run")
    prod_cache = {}
    ctx["prod_cache"] = prod_cache
    lead_cards = []
    if s.get("lead_channels") and (not stop_all or quiet_now):
        try:
            if s.get("lead_direct"):
                # owner, Dec 14 2026: every new post of the lead channels goes out with
                # our tag and our template, and no Amazon page is opened (no blocks)
                direct.run(sys.modules[__name__], s, seen, ctx)
            else:
                lead_cards = build_lead_cards(s, seen, ctx, prod_cache)
        except Exception:
            print("[leads] ERROR (normal scanning continues):\n" + traceback.format_exc())
    for source in (["leads:"] if lead_cards else []) + list(config["sources"]):
        if len(pending) >= per_run_total or stop_all or quiet_now:
            break
        is_lead = source == "leads:"
        for page in range(1, 2 if is_lead else s["pages_per_source"] + 1):
            if len(pending) >= per_run_total:
                break
            url = source if is_lead else paged(source, page)
            pages_tried += 0 if is_lead else 1
            try:
                html = "" if is_lead else fetch_page(url)
            except Exception as e:
                print(f"[x] {url}: {e}")
                failures += 1
                if blocked_error(e):    # a block page counts like an empty page
                    empty_run += 1
                    if empty_run >= s["max_consecutive_empty_pages"]:
                        print(f"[stop] {empty_run} blocked pages in a row -> stopping this run")
                        stop_all = True
                        break
                time.sleep(random.uniform(4, 8))
                continue
            cards = lead_cards if is_lead else parse_cards(html)
            if not cards:
                # HTTP was fine but there are no products: usually an Amazon block /
                # robot-check / consent page, not real results. Count it as a failure.
                empty_run += 1
                failures += 1
                print(
                    f"[warn] {url} -> 0 items (page title: {page_hint(html)!r}, "
                    f"{len(html)} bytes) - probably a block page, not real results"
                )
                if empty_run >= s["max_consecutive_empty_pages"]:
                    print(
                        f"[stop] {empty_run} empty pages in a row -> stopping this run "
                        f"so we do not hammer Amazon. Try again later."
                    )
                    stop_all = True
                    break
                time.sleep(random.uniform(4, 8))
                continue
            empty_run = 0
            with_list = [(p, l) for _, _, p, l, _ in cards if l and l > p]
            best = max((round((1 - p / l) * 100) for p, l in with_list), default=0)
            print(
                f"[ok] {url} -> {len(cards)} items, "
                f"{len(with_list)} with discount, best {best}%"
            )
            promo_map = promos.card_promos(html) if s["promo_deals"] != "off" else {}
            for pa, pr in promo_map.items():
                if pa not in promo_logged:
                    promo_logged.add(pa)
                    bump(ctx, "promo_seen")
                    print(f"[promo] {pa}: {pr['kind']} effective={pr['effective']:g}% "
                          f"| text={pr['text']!r} | mode={s['promo_deals']}")
            for asin, title, price, list_price, image in cards:
                if permanently_blocked(asin, ctx):
                    bump(ctx, "skip_permanent_block")
                    continue
                scanned += 1
                promo = promo_map.get(asin) if s["promo_deals"] == "on" else None
                if promo and promo["effective"] < s["promo_min_effective_discount"]:
                    promo = None
                s_min = {**s, "min_discount": s["lead_min_discount"]} if is_lead else s   # 30% rule is for Amazon scanning only
                discount = is_deal(price, list_price, s_min)
                promo_only = False
                # a lead-channel product under lead_cheap_max_price is posted even
                # with no discount (owner's rule: cheap loot always goes out)
                cheap_only = bool(
                    is_lead and discount is None and price
                    and price <= s.get("lead_cheap_max_price", 0)
                )
                if cheap_only:
                    discount = 0
                # lead_mirror_all: every lead-channel product goes out, discount or not.
                # The discount shown is the real one when the page has a list price.
                mirror_only = bool(is_lead and discount is None and s.get("lead_mirror_all"))
                if mirror_only:
                    discount = round((1 - price / list_price) * 100) if list_price and list_price > price else 0
                if discount is None:
                    if promo is None:
                        continue
                    promo_only, discount = True, promo["effective"]   # a bundle deal, no list price
                cand = weekly.touch(
                    cands, asin, title, cats.classify(title, categories)["name"], datetime.now(tz)
                )
                if cand.get("deferred"):
                    # a daily-cap deferral is temporary, not a life sentence:
                    # once under the cap the deal is collected normally and the
                    # caps are re-checked at publish time.
                    if ctx["base_tg"] + ctx["tg_added"] >= s["max_alerts_per_day"]:
                        bump(ctx, "skip_deferred_waiting")
                        continue
                    cand["deferred"] = False
                # One duplicate rule only (owner, Dec 9 2026): the same ASIN seen in
                # the last 24 hours is skipped, whichever channel it came from, unless
                # its price fell at least repost_min_drop (10%) below the last post.
                # Nothing else in the dedupe may drop a post.
                if already_posted(asin, price, seen, st0["posted"], s):
                    continue
                if asin in BUNDLES:
                    overlap = bundle_items_posted_recently(BUNDLES[asin], seen)
                    if overlap:
                        # one of this bundle's items went out on its own minutes ago:
                        # hold the bundle whole instead of dropping that item, and let
                        # the next run post it once the hold window has passed
                        cand["deferred"] = True
                        bump(ctx, "defer_bundle_overlap")
                        print(f"[defer] {asin}: bundle holds {', '.join(overlap)}, posted on "
                              f"its own in the last {BUNDLE_OVERLAP_HOLD_HOURS} h -> the "
                              f"bundle waits and goes out whole")
                        continue
                if len(pending) >= per_run_total or any(p["asin"] == asin for p in pending):
                    continue
                info = None
                s_deal = s
                if asin in BUNDLES:
                    # every member was checked on its own product page while the
                    # bundle card was built, so nothing is left to fetch here
                    seller_cache[asin] = BUNDLES[asin]["seller"]
                if s["only_sold_by_amazon"] or s["require_shipped_by_amazon"]:
                    if asin in LEAD_FALLBACK:
                        seller_cache[asin] = LEAD_FALLBACK[asin]
                    if asin not in seller_cache and asin in prod_cache:
                        # the leads path already fetched this page in THIS run: the
                        # seller and shipper lines on it are the truth, not a verdict
                        # cached days ago (owner, Dec 10 2026 - the toffee post 2094
                        # printed a 6-day-old seller while the page said otherwise).
                        # A page that cannot be read falls back to the stored verdict.
                        try:
                            fresh = fulfillment_info(prod_cache[asin])
                            seller_cache[asin] = fresh
                            if fresh.get("shipped_by_amazon") is not None and asin in cands:
                                weekly.mark_verified(
                                    cands[asin], fresh,
                                    page_title(prod_cache[asin]) or title,
                                    cats.classify(page_title(prod_cache[asin]) or title,
                                                  categories)["name"],
                                )
                                cands[asin]["verified_at"] = datetime.now(
                                    timezone.utc).isoformat(timespec="seconds")
                        except Exception as e:
                            print(f"[seller] {asin}: fresh page unreadable ({e}) -> stored verdict")
                    if asin not in seller_cache:
                        # reuse the verdict stored in bot_state: only NEW items cost
                        # a product-page fetch (was: every item, every run -> block)
                        cached_info = cached_fulfillment(cands.get(asin), s)
                        if cached_info is not None:
                            seller_cache[asin] = cached_info
                    if asin not in seller_cache:
                        u = seen["unknown"].get(asin)
                        if (
                            u and u.get("n", 0) >= s["unknown_strikes_skip"]
                            and is_recent(u.get("t", 0), 7)
                        ):
                            bump(ctx, "skip_seller_unknown_persistent")
                            continue  # unreadable page 3+ times: stop hammering it
                        if stop_checks:
                            bump(ctx, "skip_checks_stopped")
                            continue  # Amazon is blocking pages: do not make it worse
                        if checks >= s["max_product_checks"]:
                            bump(ctx, "skip_check_budget")
                            continue  # check budget spent; try again next run
                        checks += 1
                        try:
                            time.sleep(random.uniform(3, 6))
                            prod_html = product_page_for_run(asin, prod_cache)
                            seller_cache[asin] = fulfillment_info(prod_html)
                            live_cache[asin] = page_price(prod_html)
                            full = page_title(prod_html)
                            if full:
                                title_cache[asin] = full
                            if seller_cache[asin]["shipped_by_amazon"] is not None:
                                seen["unknown"].pop(asin, None)
                                # persist the verdict (yes AND no) so later runs
                                # reuse it instead of fetching the page again
                                weekly.mark_verified(
                                    cands[asin], seller_cache[asin], full,
                                    cats.classify(full or title, categories)["name"],
                                )
                                cands[asin]["verified_at"] = datetime.now(timezone.utc).isoformat(timespec="seconds")
                        except PageBlocked as e:
                            remember_product_block(asin, e, ctx)
                            stop_checks = True
                            bump(ctx, "blocked_pages")
                            print(f"[stop] {asin}: product page blocked ({e}) - "
                                  f"no more seller checks this run")
                            seller_cache[asin] = None
                        except Exception as e:
                            print(f"[x] seller check {asin}: {e}")
                            if "CAPTCHA" in str(e):
                                stop_checks = True
                                bump(ctx, "blocked_pages")
                            seller_cache[asin] = None
                    info = seller_cache.get(asin)
                    if not info:
                        bump(ctx, "skip_seller_fetch_failed")
                        print(f"[skip] {asin}: seller/shipping unknown")
                        continue
                    if s["only_sold_by_amazon"] and info["amazon_sold"] is not True:
                        bump(ctx, "skip_not_sold_by_amazon")
                        print(f"[skip] {asin}: not sold by Amazon")
                        continue
                    if s["require_shipped_by_amazon"] and info["shipped_by_amazon"] is not True:
                        if info["shipped_by_amazon"] is None:
                            u = seen["unknown"].setdefault(asin, {"n": 0, "t": 0})
                            u["n"] += 1
                            u["t"] = time.time()
                            bump(ctx, "skip_seller_unknown")
                        else:
                            bump(ctx, "skip_third_party_shipping")
                        print(f"[skip] {asin}: not shipped by Amazon (or unknown) | "
                              f"{info.get('evidence') or 'cached verdict from an earlier run'}")
                        continue
                    title = title_cache.get(asin, title)
                    # the product page price is the truth; the search page can be stale
                    live = live_cache.get(asin)
                    if live and abs(live - price) / price > 0.03:
                        print(f"[price] {asin}: page {live:g} != search {price:g} -> using page price")
                        price = live
                        if not promo_only and not cheap_only and not mirror_only:
                            discount = is_deal(price, list_price, s_min)
                            if discount is None:
                                print(f"[skip] {asin}: no longer a deal at the page price")
                                continue
                    if info["amazon_sold"] is not True:
                        # third-party list prices are set by the seller and often
                        # inflated: never label them "possible price error"
                        s_deal = {**s, "suspicious_discount": 1000}
                cat = cats.classify(title, categories)
                if info is not None and asin not in LEAD_FALLBACK:   # passed the seller/shipping checks
                    weekly.mark_verified(cand, info, title_cache.get(asin), cat["name"])
                # a bundle is identified by its ASIN set: two different bundles of
                # the same brand at the same headline price are two posts, not one
                fp = asin if asin in BUNDLES else fingerprint(title, price)
                if fp in seen["fps"] and is_recent(seen["fps"][fp], s["repost_after_days"]):
                    print(f"[dup] {asin}: same product/variant already posted -> skipped")
                    continue
                pending.append({
                    "asin": asin, "title": title, "price": price, "list_price": list_price,
                    "discount": discount, "image": image, "link": product_link(asin, s),
                    "cat": cat, "info": info, "source": source, "fp": fp,
                    "s_deal": s_deal, "cand": cand,
                    "promo": promo, "promo_only": promo_only, "cheap_only": cheap_only,
                    "mirror_only": mirror_only,
                })
            time.sleep(random.uniform(4, 9))

    eligible = []
    for d in pending:
        if permanently_blocked(d["asin"], ctx):
            bump(ctx, "skip_permanent_block")
        else:
            eligible.append(d)
    pending = eligible

    # ---- split (no overlap), then one publisher per platform: a failure in one
    # never stops the other, and a failed deal is never moved to the other platform
    if mirror:
        tg_list, seen_a = [], set()
        for d in sorted(pending, key=lambda d: (-d.get("discount", 0), d["asin"])):
            if d["asin"] not in seen_a:
                seen_a.add(d["asin"])
                tg_list.append(d)
        tg_list = tg_list[: s["telegram_per_run"]]
        print(f"[split] mirror mode: {len(tg_list)} deals -> Telegram, and up to "
              f"{s['fb_per_run']} of the same ones (best discount first) -> Facebook")
        if leads_only:
            # lead-channel run: Telegram only (Facebook is dry-run in the leads workflow)
            try:
                publish_telegram(tg_list, ctx)
            except Exception:
                print("[telegram] ERROR (facebook unaffected):\n" + traceback.format_exc())
            try:    # Facebook gets up to fb_per_run of what Telegram really published in this run
                publish_facebook(list(ctx["tg_published"])[: s["fb_per_run"]], ctx)
            except Exception:
                print("[facebook] ERROR (telegram unaffected):\n" + traceback.format_exc())
        else:
            # owner's rule, Dec 9 2026: the bot's own Amazon.eg scan goes to the Facebook
            # page only. The Telegram channel carries lead-channel posts only.
            print("[split] Amazon scan run: Telegram skipped (channel = lead channels only), "
                  "candidates go to Facebook")
            try:    # the cadence gate and the daily cap inside publish_facebook pick what is posted
                publish_facebook(tg_list, ctx)
            except Exception:
                print("[facebook] ERROR:\n" + traceback.format_exc())
    else:
        tg_list, fb_list = splitter.split_deals(
            pending, s["telegram_per_run"], s["fb_per_run"]
        )
        print(f"[split] collected {len(pending)} deals -> Telegram {len(tg_list)} / Facebook {len(fb_list)}")
        for name, fn, lst in (("telegram", publish_telegram, tg_list), ("facebook", publish_facebook, fb_list)):
            try:
                fn(lst, ctx)
            except Exception:
                print(f"[{name}] ERROR (other platform unaffected):\n" + traceback.format_exc())

    if not DRY_RUN:
        record_run_stats(seen, ctx.get("stats"), today, tz)
        if "lead_rotation" in ctx:
            book = seen["leads"]
            entry = {"at": book["last_run"]["at"], **ctx["lead_rotation"],
                     "published": ctx["tg_added"], "blocks": ctx.get("stats", {}).get("blocked_pages", 0)}
            book["last_run"]["rotation"] = entry
            history = book.setdefault("rotation_history", [])
            history.append(entry)
            del history[:-120]
            print("[rotation] " + json.dumps(entry, ensure_ascii=False))
    if not DRY_RUN:     # dry-run never rewrites seen.json
        save_seen(seen)
    try:   # collected candidates + counters (separate file; seen.json untouched)
        weekly.flush_scan_state(
            state_file, cands, today, ctx["tg_added"], datetime.now(tz),
            extra={"posted": ctx["posted_new"], "fb_added": ctx["fb_added"],
                   "facebook_meta": ctx["fb_meta"], "blocked": ctx.get("new_blocked_products", {}),
                   "all_blocked": ctx["blocked_products"]},
        )
        client = weekly.make_client(weekly_live, TOKEN, print)
        status = "skipped (leads-only run)" if leads_only else weekly.run_weekly(
            config, {**s, "channel_id": CHANNEL_ID}, state_file=state_file,
            live=weekly_live, client=client, link_fn=lambda a: product_link(a, s),
            handle=s.get("channel_handle", ""), log=print,
        )
        print(f"[weekly] status: {status}")
    except Exception:  # the weekly job must never break the scan
        print("[weekly] ERROR (scan unaffected):\n" + traceback.format_exc())
    print(
        f"Scanned {scanned} items, collected {len(pending)}, "
        f"telegram {ctx['tg_added']}, facebook {ctx['fb_added']}, {failures} failed pages"
    )
    # one-line diagnosis: a silent run now says WHY (seller checks, blocks,
    # defers, caps) instead of leaving you to guess from 2000 skip lines
    stats = ctx.get("stats", {})
    if stats:
        print("run summary: " + ", ".join(f"{k}={v}" for k, v in sorted(stats.items())))
    if stats.get("blocked_pages"):
        alert_owner(
            "⚠️ أمازون بدأ يحظر صفحات المنتجات (captcha) - البوت وقف فحص البائعين "
            "لباقي التشغيلة. لو تكرر ده، قلل عدد التشغيلات في اليوم.",
            tg_live or not fb_dry,
        )
    if (
        not DRY_RUN and not pending
        and (stats.get("skip_seller_unknown") or stats.get("blocked_pages")
             or stats.get("skip_check_budget"))
    ):
        alert_owner(
            "⚠️ التشغيلة دي من غير أي عرض جديد، والسبب فحص البائع/الشحن مش فلتر "
            "الخصومات - راجع سطر run summary في اللوج.",
            tg_live or not fb_dry,
        )
    if pages_tried and failures == pages_tried:
        # Every page failed. That is almost always Amazon blocking the runner's
        # IP, not a bug in the code. Exiting 0 keeps the run green so a red run
        # still means a real error; the warning below carries the diagnosis into
        # the run summary, and the next scheduled scan tries again.
        print(
            f"::warning::Amazon blocked every search page this run "
            f"({failures}/{pages_tried}); nothing was scanned. This is not a code "
            f"error - the next scheduled scan will try again."
        )


if __name__ == "__main__":
    main()
