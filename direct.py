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


def read_title(lines):
    """The first line of the post that reads like a product name."""
    for raw in lines or []:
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
        return line[:200]
    return ""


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


IMAGE_HOSTS = (
    # Owner, Dec 15 2026: the old affiliate image widget
    # (ws-eu/ws-na.amazon-adsystem.com/widgets/q?...) is gone: both names are now
    # CNAMEs to ws-eu.assoc-amazon.com, which has no A record at all, so every
    # request failed at DNS and every card fell back to the channel logo. These
    # two image URLs answer by ASIN alone: no Amazon page read, no robot check.
    "https://images-eu.ssl-images-amazon.com/images/P/{asin}.01.LZZZZZZZ.jpg",
    "https://m.media-amazon.com/images/P/{asin}.01.LZZZZZZZ.jpg",
)
IMAGE_MIN_SIDE = 150        # anything smaller is a placeholder, not a picture
PAGE_IMAGE_CACHE = {}       # asin -> the product page's picture URL ("" when it has none)


def _usable(img):
    """A real picture, not a 1x1 tracking gif or an "image not available" placeholder."""
    return img is not None and min(img.size) >= IMAGE_MIN_SIDE


def amazon_image(sc, asin, s, ctx=None):
    """The product picture for an ASIN.

    Free image URLs first (no Amazon page). Only when neither has a real picture
    does this read the product page once for its og:image, so a card still shows
    the product instead of our logo. The page read is cached per ASIN and never
    retried, and a failing image never stops a post. Another channel's picture
    (with its own logo on it) is still never used.
    """
    for tpl in IMAGE_HOSTS:
        url = tpl.format(asin=asin)
        try:
            img = sc.download_image(url)
        except Exception as e:                      # a failing image must never stop a post
            print(f"[direct] image {url.split('/')[2]}: {e}")
            img = None
        if _usable(img):
            return img
    cached = PAGE_IMAGE_CACHE.get(asin)
    if cached is None:
        cached = ""
        try:
            if ctx is not None:
                sc.page_pace(ctx, s)
            html = sc.fetch_page(f"{sc.DOMAIN}/dp/{asin}", retries=1)
            cached = sc.page_image(html) or ""
            print(f"[direct] image {asin}: no free picture -> product page og:image "
                  f"{'found' if cached else 'missing'}")
        except Exception as e:                      # blocked page, network, 404: keep going
            print(f"[direct] image {asin}: product page failed ({str(e)[:90]})")
        PAGE_IMAGE_CACHE[asin] = cached
    if cached:
        try:
            img = sc.download_image(cached)
        except Exception as e:
            print(f"[direct] image {cached.split('/')[2]}: {e}")
            img = None
        if _usable(img):
            return img
    return None


def _card(sc, img, disc, price, list_price, s):
    """Card with Amazon's picture, or with our logo when there is none."""
    try:
        return sc.make_card(img, disc, price, list_price, s.get("channel_handle", ""), s)
    except Exception as e:
        print(f"[direct] card failed: {e}")
        return None


def caption_for(sc, s, title, price, list_price):
    t = html_escape(sc.fit_title(title), quote=False)
    if price is None:
        head, price_lines = "💰 <b>عرض النهاردة</b>", []
    elif list_price:
        discount = (1 - price / list_price) * 100
        head = sc.headline(discount, s) if discount >= 10 else "💰 <b>عرض حلو</b>"
        price_lines = [
            f"❌ كان: <s>{sc._money(list_price)} جنيه</s>",
            f"✅ بقى: <b>{sc._money(price)} جنيه</b>",
            f"📉 خصم <b>{discount:.0f}%</b>",
        ]
    else:
        head, price_lines = "💰 <b>عرض النهاردة</b>", [f"✅ السعر: <b>{sc._money(price)} جنيه</b>"]
    lines = [head, "", f"🛍 <b>{t}</b>", "", *price_lines, "",
             "⏱️ السعر زي ما نزل في القناة وممكن يتغير في أي لحظة"]
    disc = sc.disclosure_text(s)
    if sc.affiliate_on(s) and disc:
        lines += ["", html_escape(disc, quote=False)]
    if s.get("channel_footer"):
        lines += ["", html_escape(s["channel_footer"], quote=False)]
    return "\n".join(lines)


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
            caption = caption_for(sc, s, title, price, list_price)
            card = None
            text_only = pid.split("/")[0].lower() in {
                str(c).lstrip("@").lower() for c in (s.get("direct_text_only_channels") or [])}
            if price is not None and not sc.DRY_RUN and not text_only:
                disc = ((1 - price / list_price) * 100) if list_price else 0
                img = amazon_image(sc, asin, s, ctx)
                sc.bump(ctx, "direct_image_ok" if img is not None else "direct_image_none")
                # no Amazon picture: the card carries our logo, never the source's photo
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
            lo, hi = s.get("direct_delay_between_posts") or s.get("delay_between_posts", [15, 15])
            sleep(random.uniform(lo, hi))
    print(f"[direct] published {published} posts this run")
    return published
