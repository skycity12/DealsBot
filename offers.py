"""The offer a lead post states, and whether the Amazon page confirms it.

A lead post often carries more than a product: a two-piece price, a coupon, a
card discount, a limited window. The post is evidence of what the offer IS; the
page is evidence of what it COSTS today and whether it applies. Nothing goes
into a caption that the page did not confirm, and the price printed is always
the page's own (owner, Dec 9 2026).

The caption line carries the condition the page states, in the owner's words
(Dec 9 2026): a card, a bank, a customer group or a sign-in is named as the page
names it, "كوبون" is used only for a plain coupon anyone can apply, and a page
whose text does not say who qualifies gets no line at all.
"""
import re

from bs4 import BeautifulSoup

_MULTI = ("قطعتين", "قطعتان", "اتنين", "شراء 2", "تشتري 2", "لما تشتري",
          "buy 2", "buy two", "2 pieces", "2-pack", "2 pack")
_COUPON = ("كوبون", "كود خصم", "coupon", "promo code", "voucher")
_CARD = ("بطاقه", "بنك", "تقسيط", "installment", "bank offer")
_WINDOW = ("لفتره محدوده", "لحد", "ينتهي", "limited time", "today only", "اليوم فقط")

# What a promotion can require of the buyer. A line is only written for an offer
# whose condition the page itself names, or for a plain coupon with no condition.
_SIGNIN_WORDS = ("تسجيل الدخول", "تسجيل دخول", "سجل الدخول", "سجل دخول",
                 "تسجل دخول", "لازم تسجل", "sign in", "signin", "log in", "login")
_CARD_WORDS = ("بطاقه", "بطاقة", "كارت", "credit card", "debit card", "card",
               "visa", "فيزا", "mastercard", "ماستركارد", "meeza", "ميزه", "ميزة",
               "amex", "american express")
_BANK_WORDS = ("بنك", "bank", "مصرف", "nbe", "cib", "hsbc", "qnb", "alexbank",
               "banque misr", "banque")
_GROUP_WORDS = ("اول عمليه شراء", "اول عمليه", "اول طلب", "عملاء جدد", "عميل جديد",
                "اشتراك", "first order", "first purchase", "new customer",
                "members only", "prime")

_PRICE_RE = re.compile(r"(\d[\d.,]{1,7})\s*(?:جنيه|ج\.م|ج\b|egp|le\b)")
_PRICE_AFTER_WORD = re.compile(r"(?:بسعر|سعر|بـ|ب)\s*(\d[\d.,]{1,7})")
_PCT_RE = re.compile(r"(\d{1,2}(?:[.,]\d)?)\s*%")

# A card name as the page writes it: the brand, plus the bank letters in front
# of it ("NBE Visa Signature", "CIB Visa", "Mastercard").
_BRANDS = (("visa signature", "Visa Signature"), ("american express", "American Express"),
           ("mastercard", "Mastercard"), ("\u0645\u0627\u0633\u062a\u0631\u0643\u0627\u0631\u062f", "\u0645\u0627\u0633\u062a\u0631\u0643\u0627\u0631\u062f"),
           ("visa", "Visa"), ("\u0641\u064a\u0632\u0627", "\u0641\u064a\u0632\u0627"), ("meeza", "Meeza"), ("\u0645\u064a\u0632\u0629", "\u0645\u064a\u0632\u0629"),
           ("amex", "Amex"))
_STOP_WORDS = {"off", "with", "on", "using", "via", "for", "the", "a", "and", "of",
               "\u062e\u0635\u0645", "\u0628", "\u0639\u0644\u0649", "\u0644\u0639\u0645\u0644\u0627\u0621", "\u0643\u0648\u0628\u0648\u0646", "coupon"}
_BANK_NAME_RE = re.compile(r"(\u0628\u0646\u0643\s+[\u0600-\u06FF]+(?:\s+[\u0600-\u06FF]+)?)")
_GROUP_PHRASE_RE = re.compile(r"((?:\u0644\u0623\u0648\u0644|\u0644\u0627\u0648\u0644|\u0644\u0639\u0645\u0644\u0627\u0621)\s+[\u0600-\u06FF\s]{3,30})")


def _card_name(text):
    """The card or bank the page names, in the page's own words."""
    t = text or ""
    low = t.lower()
    for key, label in _BRANDS:
        i = low.find(key)
        if i < 0:
            continue
        words = [w for w in re.split(r"\s+", t[:i].strip()) if w]
        issuer = ""
        for w in reversed(words[-2:]):
            clean = w.strip("()\u060c,.:;")
            wl = clean.lower()
            if not clean or wl in _STOP_WORDS or wl.endswith("%") or clean.isdigit():
                break
            if re.fullmatch(r"[A-Za-z][A-Za-z&.\-]{1,15}", clean) and clean.isupper():
                issuer = clean + " " + issuer
            else:
                break
        return (issuer + label).strip()
    m = _BANK_NAME_RE.search(t)
    if m:
        return re.sub(r"\s+", " ", m.group(1)).strip()
    return ""


def _group_name(text):
    """The customer group the page names, in Arabic, as short as the page allows."""
    low = _norm(text)
    m = _GROUP_PHRASE_RE.search(text or "")
    if m:
        return re.sub(r"\s+", " ", m.group(1)).strip()
    if "first order" in low or "first purchase" in low:
        return "\u0644\u0623\u0648\u0644 \u0639\u0645\u0644\u064a\u0629 \u0634\u0631\u0627\u0621"
    if "new customer" in low:
        return "\u0644\u0639\u0645\u0644\u0627\u0621 \u062c\u062f\u062f"
    if "prime" in low:
        return "\u0644\u0623\u0639\u0636\u0627\u0621 \u0628\u0631\u0627\u064a\u0645"
    return ""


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


def _condition(text):
    """Who qualifies, as the page states it: {kind, name} or None.

    kind is card / signin / group. A card or bank is named exactly as the page
    names it, because the caption repeats the condition and nothing more.
    """
    low = _norm(text)
    signin = any(w in low for w in _SIGNIN_WORDS)
    card = any(w in low for w in _CARD_WORDS) or any(w in low for w in _BANK_WORDS)
    group = any(w in low for w in _GROUP_WORDS)
    if card:
        return {"kind": "card", "name": _card_name(text), "signin": signin}
    if signin:
        return {"kind": "signin", "name": "", "signin": True}
    if group:
        return {"kind": "group", "name": _group_name(text), "signin": False}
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
        return {"kind": kind, "pieces": pieces, "percent": percent, "quote": txt[:160],
                "condition": _condition(txt)}
    return None


def caption_line(page, price, source=None):
    """The caption line for a page-confirmed offer, or None when nothing qualifies.

    The condition the page states and the price it produces sit in the same line,
    and every number comes from the page: the single price it showed, times the
    discount its own promotion block states. A page that names no condition, and
    shows no plain coupon, gets no line.
    """
    if not page or not price:
        return None
    percent = page.get("percent")
    if not percent:
        return None
    cond = page.get("condition") or _condition(page.get("quote") or "")
    if page.get("kind") == "multi" and page.get("pieces"):
        n = page["pieces"]
        unit = price * (1 - percent / 100.0)
        total = unit * n
        words = "قطعتين" if n == 2 else f"{n} قطع"
        tail = ""
        if cond and cond.get("kind") == "card" and cond.get("name"):
            tail = f" · بكارت {cond['name']}"
        return (f"🔁 عند شراء {words}: القطعة تطلع <b>{unit:,.0f} جنيه</b> "
                f"(خصم {percent:.0f}% على الكمية · الاتنين <b>{total:,.0f} جنيه</b>){tail}")
    if cond and cond.get("kind") == "card":
        name = cond.get("name") or ""
        line = (f"💳 خصم {percent:.0f}% بكارت {name}" if name
                else f"💳 خصم {percent:.0f}% بكارت بنكي")
        if cond.get("signin"):
            line += " — لازم تسجل دخول"
        return line
    if cond and cond.get("kind") == "signin":
        return f"🔒 خصم {percent:.0f}% — لازم تسجل دخول"
    if cond and cond.get("kind") == "group":
        name = cond.get("name") or ""
        return (f"👥 خصم {percent:.0f}% {name}".strip() if name
                else f"👥 خصم {percent:.0f}% لمجموعة معينة")
    if page.get("kind") == "coupon":
        # a coupon with no card, bank, group or sign-in named: anyone can apply it
        return f"🎟️ كوبون خصم {percent:.0f}% — فعّله قبل الدفع"
    return None
