"""The offer a lead post states, and whether the Amazon page confirms it.

A lead post often carries more than a product: a two-piece price, a coupon, a
card discount, a limited window. The post is evidence of what the offer IS; the
page is evidence of what it COSTS today and whether it applies. Nothing goes
into a caption that the page did not confirm, and the price printed is always
the page's own (owner, Dec 9 2026).
"""
import re

from bs4 import BeautifulSoup

_MULTI = ("قطعتين", "قطعتان", "اتنين", "شراء 2", "تشتري 2", "لما تشتري",
          "buy 2", "buy two", "2 pieces", "2-pack", "2 pack")
_COUPON = ("كوبون", "كود خصم", "coupon", "promo code", "voucher")
_CARD = ("بطاقه", "بنك", "تقسيط", "installment", "bank offer")
_WINDOW = ("لفتره محدوده", "لحد", "ينتهي", "limited time", "today only", "اليوم فقط")

_PRICE_RE = re.compile(r"(\d[\d.,]{1,7})\s*(?:جنيه|ج\.م|ج\b|egp|le\b)")
_PRICE_AFTER_WORD = re.compile(r"(?:بسعر|سعر|بـ|ب)\s*(\d[\d.,]{1,7})")
_PCT_RE = re.compile(r"(\d{1,2}(?:[.,]\d)?)\s*%")

# Amazon's own promotion blocks. Anything found in them is the page speaking.
_PROMO_SELECTORS = (
    "#promoPriceBlockMessage_feature_div",
    "#applicable_promotion_list_sec",
    "#promoPriceBlockMessage",
    ".promoPriceBlockMessage",
    "#couponBadge",
    "#promoPriceBlockMessage_coupon",
    "#vpcButton",
)


def _norm(text):
    t = (text or "").lower()
    for a, b in (("أ", "ا"), ("إ", "ا"), ("آ", "ا"), ("ى", "ي"), ("ة", "ه")):
        t = t.replace(a, b)
    t = t.replace("\u0640", "")            # tatweel
    return re.sub(r"\s+", " ", t)


def _num(s):
    try:
        return float(str(s).replace(",", "").replace("،", ""))
    except (TypeError, ValueError):
        return None


def source_offer(text):
    """What the post itself says the offer is: {kind, pieces, claim, quote} or None.

    kind is multi / coupon / card / window; claim is the price the post mentions,
    kept only so the log can compare it with the page. It is never printed.
    """
    t = _norm(text)
    if not t:
        return None
    kind, pieces = None, None
    if any(h in t for h in _MULTI):
        kind, pieces = "multi", 2
    elif any(h in t for h in _COUPON):
        kind = "coupon"
    elif any(h in t for h in _CARD):
        kind = "card"
    elif any(h in t for h in _WINDOW):
        kind = "window"
    if not kind:
        return None
    m = _PRICE_RE.search(t) or _PRICE_AFTER_WORD.search(t)
    return {"kind": kind, "pieces": pieces,
            "claim": _num(m.group(1)) if m else None,
            "quote": re.sub(r"\s+", " ", (text or "").strip())[:120]}


def page_offer(html):
    """The offer the Amazon page itself shows: {kind, pieces, percent, quote} or None."""
    if not html:
        return None
    soup = BeautifulSoup(html, "html.parser")
    texts = []
    for sel in _PROMO_SELECTORS:
        for node in soup.select(sel):
            txt = node.get_text(" ", strip=True)
            if txt:
                texts.append(txt)
    if not texts:      # no known block: look for a sentence that names a quantity and a %
        for node in soup.find_all(string=re.compile(r"buy\s*\d|شراء\s*\d|قطعتين|قطعتان", re.I))[:5]:
            texts.append(str(node).strip())
    for txt in texts:
        low = _norm(txt)
        pct = _PCT_RE.search(low)
        if not pct:
            continue
        percent = _num(pct.group(1))
        if percent is None or percent <= 0 or percent >= 100:
            continue
        pieces = None
        if "قطعتين" in low or "قطعتان" in low or "اتنين" in low:
            pieces = 2
        else:
            m = re.search(r"(?:buy|شراء|تشتر[يى])\D{0,10}(\d{1,2})", low)
            if m:
                pieces = int(m.group(1))
        kind = "coupon" if any(h in low for h in ("كوبون", "coupon", "voucher")) else "multi"
        return {"kind": kind, "pieces": pieces, "percent": percent, "quote": txt[:160]}
    return None


def caption_line(page, price, source=None):
    """The caption line for a page-confirmed offer, or None when the page confirms nothing.

    The condition and the price it produces sit in the same line, and every
    number comes from the page: the single price it showed, times the discount
    its own promotion block states.
    """
    if not page or not price:
        return None
    percent = page.get("percent")
    if not percent:
        return None
    if page.get("kind") == "multi" and page.get("pieces"):
        n = page["pieces"]
        unit = price * (1 - percent / 100.0)
        total = unit * n
        words = "قطعتين" if n == 2 else f"{n} قطع"
        return (f"🔁 عند شراء {words}: القطعة تطلع <b>{unit:,.0f} جنيه</b> "
                f"(خصم {percent:.0f}% على الكمية · الاتنين <b>{total:,.0f} جنيه</b>)")
    if page.get("kind") == "coupon":
        return f"🎟️ كوبون على الصفحة: خصم {percent:.0f}% — فعّله قبل الدفع"
    return None
