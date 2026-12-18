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
)
LIST_RES = (
    re.compile(r"(?:بدلا من|بدلاً من|بدل|كان|السعر قبل|السعر الاصلي|السعر الأصلي)\s*[:：]?\s*" + NUM, re.I),
)
EMOJI_RE = re.compile(
    "[\U0001F000-\U0001FAFF☀-➿⬀-⯿️‍‎‏←-⇿"
    "■-◿•✅❌]+")
URL_RE = re.compile(r"https?://\S+|t\.me/\S+|@\w+", re.I)
SKIP_LINE_RE = re.compile(
    r"^(?:السعر|بسعر|سعر|بدلا|بدلاً|كان|خصم|وفر|وفّر|اشتري|اشترى|لينك|رابط|للشراء|الرابط|"
    r"شحن|البائع|الكود|كوبون|اشترك|تابع|انضم|قناة)", re.I)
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


def read_prices(text):
    """(price, list_price) from the post's own words. A price the text does not state
    is None, never a guess; a "was" price below the price is dropped."""
    t = _norm(text)
    price = None
    for rx in PRICE_RES:
        m = rx.search(t)
        if m:
            price = _num(m.group(1))
            if price and price > 0:
                break
            price = None
    if price is None:
        return None, None
    list_price = None
    for rx in LIST_RES:
        m = rx.search(t)
        if m:
            list_price = _num(m.group(1))
            break
    if list_price is not None and list_price <= price:
        list_price = None
    return price, list_price


BRAND_RE = re.compile(
    r"\b(?:offers?|deals?|buy|shop)\s*(?:now\s*)?links?\b|\blinks?\s*(?:here|below)\b|رابط العرض|لينك العرض|"
    r"@\w+|t\.me/\S+|(?:اشترك|اشتركوا|تابعنا|تابعونا|انضم|انضموا|شارك|شاركوا)\b[^|\n]*|"
    r"(?:قناة|قناه|جروب|جروبنا|قناتنا)\s+\S+(?:\s+\S+)?\s*(?:للعروض|للخصومات)?|"
    r"(?:عرض|عروض|تخفيض|خصم|كوبون)\s+(?:اليوم|النهاردة|حصري|حصرى|خرافي|مجنون)\b|"
    r"(?:لفترة محدودة|لفترة محدوده|الحق(?:وا)?|سارع(?:وا)?|كمية محدودة|كميه محدوده)",
    re.I)


def clean_title(t):
    """Drop the source channel's own branding and calls to action from a product name, so
    the post reads in our voice. Falls back to the original when nothing is left."""
    c = re.sub(r"^\s*(?:عرض|عروض|خصم)\s+(?:على|علي|ع)\s+", "", t or "")
    c = BRAND_RE.sub(" ", c)
    c = re.sub(r"[!!؟?]{2,}", "", c)
    c = re.sub(r"\s+", " ", c).strip(" -–|:*•·‏‎,،.")
    return c if len(c) >= 6 else (t or "")


TAGLINE_RE = re.compile(
    r"(?:سعر|بسعر|اسعار|أسعار)\s*(?:ممتاز|خرافي|مجنون|رائع|حلو|لقطة|تحفة)|نصف\s*السعر|"
    r"(?:اقل|أقل)\s*سعر|(?:عرض|عروض|تخفيض|تخفيضات|خصم|خصومات|لقطة|لقطه|فرصة|هبوط|انخفاض|كسر)\b|"
    r"(?:الحق|سارع|متفوتش|لا\s*يفوتك|لا\s*تفوت)|\b(?:deal|sale|offer|hot|wow)\b", re.I)


CTA_LINE_RE = re.compile(r"اطلب|من\s*هنا|للشراء|اضغط|اشتري\s*الان|اشتري\s*الآن|رابط|لينك|order|click|buy", re.I)


def _plain(text):
    """Remove the kashida (stretched letters) some channels use in headlines."""
    return (text or "").replace("\u0640", "")


def read_title(lines):
    """The first line of the post that reads like a product name."""
    tagline_ok = None
    for raw in lines or []:
        raw = _plain(raw)
        line = URL_RE.sub(" ", raw or "")
        line = EMOJI_RE.sub(" ", line)
        line = re.sub(r"#\S+", " ", line)
        line = re.sub(r"\s+", " ", line).strip(" -–|:*•·‏‎")
        cut = TITLE_CUT_RE.search(_norm(line))     # the name stops where the price phrase starts
        if cut and cut.start() >= 6:
            line = line[:cut.start()].strip(" -–|:*•·\u200f\u200e")
        if len(line) < 6 or BAD_TITLE_RE.match(line) or SKIP_LINE_RE.match(line):
            continue
        # a line made only of a price phrase is not a name
        if re.fullmatch(r"[\d\s.,]*(?:جنيه|ج\.م|EGP)?", _norm(line)):
            continue
        n = _norm(line)
        if CTA_LINE_RE.search(n) and len(line) < 40:
            continue                                      # "اطلب من هنا" is a button label
        # a short line with no number and no Latin brand/model is a slogan, not a product name
        slogan = len(line.split()) <= 4 and not re.search(r"[0-9A-Za-z]", n) and any(
            re.search(r"[0-9A-Za-z]", _norm(o)) and not re.search(CUR, _norm(o)) and not CTA_LINE_RE.search(_norm(o))
            for o in (lines or [])[:6] if _plain(o) != raw)     # a better-looking name exists below
        if (TAGLINE_RE.search(n) and len(line) < 60) or slogan:
            if tagline_ok is None:
                tagline_ok = clean_title(line)[:200]      # a headline, not the product name
            continue
        return clean_title(line)[:200]
    return tagline_ok or ""


# Lines of the source post that are not part of the description: calls to follow the
# source channel, link labels, and claims about seller, shipping or coupons that we have
# not checked ourselves.
SPEC_DROP_RE = re.compile(
    r"اشترك|اشتركوا|تابع|انضم|شارك(?:وا)?\s+القناة|قناتنا|جروب|"
    r"لينك|رابط|للشراء|اطلب|احجز|الحق|سارع|"
    r"شحن|توصيل|بائع|البائع|يباع|مبيعات|مخزون|كوبون|كود\s*خصم|"
    r"\b(?:offers?\s*link|links?|buy|shop|order|click|telegram|channel|join|subscribe|follow|"
    r"amzn|coupon|promo\s*code)\b", re.I)
SPEC_MAX_LINE, SPEC_MAX_CHARS = 170, 560


def read_specs(lines, title, price=None, list_price=None):
    """The description of the source post, in its own order and wording: the headline above
    it (when it says more than the product name) and every description line after it.
    Links, @channels, calls to follow the source channel and claims about seller, shipping
    or coupons are left out, and so are lines that only repeat the price we already show."""
    shown = {x for x in (price, list_price) if x}
    out, total, name = [], 0, _norm(title or "")
    for raw in lines or []:
        line = URL_RE.sub(" ", _plain(raw) or "")
        line = re.sub(r"#\S+", " ", line)
        line = re.sub(r"\s+", " ", line).strip(" -–|:*·\u200f\u200e")
        if len(line) < 3 or BAD_TITLE_RE.match(EMOJI_RE.sub("", line)):
            continue
        n = _norm(line)
        if name and (n == name or EMOJI_RE.sub("", n).strip() == name):
            continue                                      # the product name itself
        if SPEC_DROP_RE.search(line):
            continue
        if shown and re.search(CUR, n) and any(
                v in {_num(m) for m in re.findall(NUM, n) if _num(m) is not None} for v in shown):
            continue                                      # a price we print ourselves
        if len(line) > SPEC_MAX_LINE:
            line = line[:SPEC_MAX_LINE].rsplit(" ", 1)[0] + "…"
        if line in out:
            continue
        if total + len(line) > SPEC_MAX_CHARS:
            break                                         # keep the start, never cut mid-list
        out.append(line); total += len(line)
    return out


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


def caption_for(sc, s, title, price, list_price, specs=None):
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
        head, price_lines = _pick(HEADS_PLAIN, title), [f"✅ السعر: <b>{sc._money(price)} جنيه</b>"]
    lines = [head, "", f"🛍 <b>{t}</b>", "", *price_lines]
    if specs:
        lines += [""] + [f"{html_escape(x, quote=False)}" for x in specs]
    lines += ["", _pick(NOTES, title)]
    disc = sc.disclosure_text(s)
    if sc.affiliate_on(s) and disc:
        lines += ["", html_escape(disc, quote=False)]
    if s.get("channel_footer"):
        lines += ["", html_escape(s["channel_footer"], quote=False)]
    text = "\n".join(lines)
    if specs and len(text) > 980:                     # Telegram caps a photo caption at 1024
        return caption_for(sc, s, title, price, list_price, specs[:-1] if len(specs) > 1 else None)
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
            if p["time"] and now - p["time"] > max_age:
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
            price, list_price = read_prices(p["text"])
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
                                  read_specs(p["lines"], title, price, list_price) if s.get("direct_specs", True) else None)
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
