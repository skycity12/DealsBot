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
# the ceiling and the floor a coupon states, in either language: "max EGP 400",
# "بحد أقصى 400 جنيه", "بحد أدنى 750" (owner, Dec 10 2026)
_CAP_RE = re.compile(r"(?:max(?:imum)?|بحد\s*اقصي|بحد\s*اقصى|حتي|بحد\s*أقصى)\D{0,12}(\d[\d,]{1,6})")
_MIN_RE = re.compile(r"(?:min(?:imum)?(?:\s*spend)?|بحد\s*ادني|بحد\s*أدنى|اقل\s*قيمه|أقل\s*قيمة)\D{0,12}(\d[\d,]{1,6})")

# A promotion code as the page writes it: "رمز العرض الترويجي: 923F4BE9",
# "أدخل الرمز NBEDEC500", "الرمز الترويجي AAIB25", "promo code ABC123".
# The buyer cannot use the offer without it, so it goes in the caption (owner,
# Dec 10 2026).
_CODE_RE = re.compile(
    r"(?:رمز\s+العرض(?:\s+الترويجي)?|الرمز\s+الترويجي|الرمز|أدخل\s+الرمز|"
    r"promo\s*code|code)\s*[:：]?\s*([A-Z0-9][A-Z0-9\-]{3,19})")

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
    # "25% discount on AAIB card": the bank's own letters sit in front of "card"
    m = re.search(r"([A-Z][A-Za-z&.\-]{1,12})\s+(?:credit\s+|debit\s+|prepaid\s+)?cards?\b", t)
    if m:
        return m.group(1).strip()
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


# Quantity deals that name no percentage at all: "Get 2 for the price of 1",
# "3 for 2", "قطعتين بسعر قطعة", "واحدة مجانًا" (owner, Dec 10 2026). The page's
# own words carry the numbers; the caption turns them into what one piece costs.
_QTY_DIGITS = str.maketrans("٠١٢٣٤٥٦٧٨٩", "0123456789")
_QTY_WORDS = {"قطعه": 1, "قطعة": 1, "واحده": 1, "واحدة": 1, "قطعتين": 2, "قطعتان": 2,
              "اتنين": 2, "اثنين": 2, "تلاته": 3, "ثلاثه": 3, "تلاتة": 3, "ثلاثة": 3,
              "اربعه": 4, "أربعة": 4, "اربع": 4}


def _qty_num(token):
    """A quantity written as a digit, an Arabic-Indic digit or an Arabic word."""
    t = (token or "").strip().translate(_QTY_DIGITS)
    if t.isdigit():
        return int(t)
    return _QTY_WORDS.get(t.translate(str.maketrans({"ة": "ه"}))) or _QTY_WORDS.get(t)


def _qty_offer(text):
    """(pieces, pay) for a quantity deal, or None. pay = how many of them you pay for.

    "Get 2 for the price of 1" -> (2, 1); "3 for 2" -> (3, 2); "buy 1 get 1 free"
    -> (2, 1); "قطعتين بسعر قطعة" -> (2, 1). Nothing is inferred from a phrase that
    does not state both numbers.
    """
    t = _norm(text).translate(_QTY_DIGITS)
    if not t:
        return None
    m = re.search(r"(\d{1,2})\s*for\s*(?:the\s*price\s*of\s*)?(\d{1,2})\b", t)
    if m:
        pieces, pay = int(m.group(1)), int(m.group(2))
        if 1 < pieces <= 6 and 1 <= pay < pieces:
            return pieces, pay
    m = re.search(r"buy\s*(\d{1,2})[^.\n]{0,25}?get\s*(\d{1,2})\s*(?:more\s*)?free", t)
    if m:
        buy, free = int(m.group(1)), int(m.group(2))
        if 1 <= buy <= 5 and 1 <= free <= 5:
            return buy + free, buy
    m = re.search(r"(\d{1,2}|قطعتين|قطعتان|اتنين|اثنين|تلاته|ثلاثه|تلاتة|ثلاثة|قطعه|قطعة)"
                  r"\s*(?:بسعر|ب\s*سعر)\s*"
                  r"(\d{1,2}|قطعه|قطعة|واحده|واحدة|اتنين|تلاته|ثلاثه)", t)
    if m:
        pieces, pay = _qty_num(m.group(1)), _qty_num(m.group(2))
        if pieces and pay and 1 < pieces <= 6 and 1 <= pay < pieces:
            return pieces, pay
    m = re.search(r"(?:واحده|واحدة|قطعه|قطعة)\s*(?:اضافيه|اضافية)?\s*(?:مجان(?:ا|ه)?|ببلاش)", t)
    if m:
        return 2, 1                      # one free with one bought
    return None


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


def _cap_min(text):
    """The ceiling and the floor the page states for a coupon, or None each."""
    low = _norm(text)
    cap = _CAP_RE.search(low)
    low2 = _MIN_RE.search(low)
    return (_num(cap.group(1)) if cap else None,
            _num(low2.group(1)) if low2 else None)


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

    kind is qty / multi / coupon / card / window; for a quantity deal pieces and
    pay are the numbers the post itself states ("٢ بسعر ١" -> pieces 2, pay 1).
    claim is the price the post mentions, kept only so the log can compare it with
    the page. It is never printed.
    """
    t = _norm(text)
    if not t:
        return None
    kind, pieces, pay = None, None, None
    q = _qty_offer(text)      # "٢ بسعر ١", "2 for 1", "قطعتين بسعر قطعة"
    if q:
        kind, (pieces, pay) = "qty", q
    elif any(h in t for h in _MULTI):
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
    return {"kind": kind, "pieces": pieces, "pay": pay,
            "claim": _num(m.group(1)) if m else None,
            "quote": re.sub(r"\s+", " ", (text or "").strip())[:120]}


def _offer_texts(html):
    """The page's own offer sentences: promotion blocks, the savings badge, and any
    sentence naming a quantity deal, wherever the page keeps it."""
    soup = BeautifulSoup(html, "html.parser")
    texts = []
    for sel in _PROMO_SELECTORS:
        for node in soup.select(sel):
            txt = node.get_text(" ", strip=True)
            if txt:
                texts.append(txt)
    for sel in ("#corePriceDisplay_desktop_feature_div", "#corePrice_feature_div",
                "#buybox", "#rightCol", "#centerCol", "#ppd"):
        for node in soup.select(sel):
            txt = node.get_text(" ", strip=True)
            if txt and _qty_offer(txt):
                texts.append(txt)
    # Saving badges ("وفر 40%" + "على 2 سلعة ..."): the label and the sentence it
    # belongs to are siblings inside one wrapper, so the wrapper's text is the
    # offer as the page writes it (owner, Dec 10 2026, post 2107).
    for node in soup.select("label[id^='greenBadge']"):
        parent = node.parent
        txt = parent.get_text(" ", strip=True) if parent is not None else ""
        if txt:
            texts.append(txt)
    if not texts:      # no known block: look for the sentences that name an offer
        for node in soup.find_all(
                string=re.compile(r"buy\s*\d|شراء\s*\d|قطعتين|قطعتان|for the price of", re.I))[:5]:
            texts.append(str(node).strip())
    return texts


def page_offers(html):
    """Every offer the Amazon page itself shows, in the page's own words.

    A percentage promotion and a quantity deal are separate offers and both can be
    on the page at once (the toffee page carried a 2-for-1 and an NBE card coupon),
    so this returns a list: [{kind, pieces, pay, percent, quote, condition, code}].
    """
    if not html:
        return []
    out, seen = [], set()
    for txt in _offer_texts(html):
        low = _norm(txt)
        here = []                       # (position in low, offer) for code matching
        qty = _qty_offer(txt)
        if qty and ("qty", qty) not in seen:
            seen.add(("qty", qty))
            o = {"kind": "qty", "pieces": qty[0], "pay": qty[1], "percent": None,
                 "quote": txt[:160], "condition": _condition(txt)}
            out.append(o)
            m = re.search(r"(\d{1,2})\s*(?:for|بسعر|ب\s*سعر)|احصل على|get\s*\d", low)
            here.append((m.start() if m else 0, o))
            qty = None
        if qty is None:
            pct = _PCT_RE.search(low)
            if not pct:
                _attach_codes(here)
                continue
            percent = _num(pct.group(1))
            if percent is None or percent <= 0 or percent >= 100:
                _attach_codes(here)
                continue
            # The count has to sit in the same clause as the percentage: a "2" picked
            # up from elsewhere on the page ("700+ سلعة") is not this offer's quantity.
            near = low[max(0, pct.start() - 80):pct.end() + 80]
            pieces = None
            if "قطعتين" in near or "قطعتان" in near or "اتنين" in near:
                pieces = 2
            else:
                m = re.search(r"(?:buy|شراء|تشتر[يى])\D{0,10}(\d{1,2})", near)
                if m:
                    pieces = int(m.group(1))
            if pieces is None:
                # "وفر 40% على 2 سلعة", "save 40% on 2 items": the page names the count
                # after the saving, not after a "buy" verb (post 2107, Dec 10 2026)
                m = re.search(r"(?:علي|on)\s*(\d{1,2})\s*(?:سلعه|سلع|قطعه|قطع|منتج|منتجات|items?|pieces?)", near)
                if m:
                    pieces = int(m.group(1))
            if pieces is not None and not 2 <= pieces <= 6:
                pieces = None      # not a quantity deal anyone writes: a stray number
            # a percentage that comes with a piece count is a quantity deal: the line
            # has to say what one piece costs, not only that a coupon exists
            kind = "multi" if pieces else (
                "coupon" if any(h in low for h in ("كوبون", "coupon", "voucher")) else "multi")
            key = (kind, percent, pieces)
            if key in seen:
                _attach_codes(here)
                continue
            seen.add(key)
            # the ceiling belongs to the offer whose percentage sits next to it: a
            # page that lists three coupons in one block would otherwise give every
            # coupon the first one's cap
            cap, floor = _cap_min(near)
            o = {"kind": kind, "pieces": pieces, "percent": percent, "quote": txt[:160],
                 "condition": _condition(txt), "cap": cap, "min": floor}
            out.append(o)
            here.append((pct.start(), o))
        _attach_codes(here)
    return out


def _attach_codes(here):
    """Give every code in one block to the offer whose own words sit nearest to it.

    "وفر 40% على 2 سلعة ... رمز العرض 923F4BE9" is the 40% offer's code, not the
    card coupon's that happens to share the same block. Every code is kept: a page
    can state several (owner, Dec 10 2026), and an offer can carry more than one.
    """
    if not here:
        return
    offers_here = [o for _, o in here]
    quote = offers_here[0].get("quote") or ""
    low = _norm(quote)
    for m in _CODE_RE.finditer(quote):
        code = m.group(1)
        pos = low.find(code.lower())
        if pos < 0:
            pos = m.start()
        target = min(here, key=lambda h: abs(h[0] - pos))[1]
        codes = target.setdefault("codes", [])
        if code not in codes:
            codes.append(code)
    return offers_here


def _limits(offer):
    """«(بحد أقصى ٤٠٠ جنيه · بحد أدنى ٧٥٠ جنيه)», only for the numbers the page gave."""
    bits = []
    if offer.get("cap"):
        bits.append(f"بحد أقصى {offer['cap']:,.0f} جنيه")
    if offer.get("min"):
        bits.append(f"بحد أدنى {offer['min']:,.0f} جنيه")
    return (" (" + " · ".join(bits) + ")") if bits else ""


def _line_for(offer, price):
    """The caption line for one page-confirmed offer, or None when it earns none."""
    if not offer or not price:
        return None
    if offer.get("kind") == "qty" and offer.get("pieces") and offer.get("pay"):
        # what the buyer actually pays for the set, and what one piece then costs
        pieces, pay = offer["pieces"], offer["pay"]
        total = price * pay
        per = total / pieces
        per_txt = f"{per:,.2f}".rstrip("0").rstrip(".")
        ar = {2: "٢", 3: "٣", 4: "٤"}
        if pieces == 2:
            deal = "قطعتين بسعر قطعة" if pay == 1 else f"قطعتين بسعر {ar.get(pay, pay)}"
        elif pay == pieces - 1:          # "٣ بسعر ٢", "٤ بسعر ٣"
            deal = f"{ar.get(pieces, pieces)} بسعر {ar.get(pay, pay)}"
        else:
            deal = f"{pieces} قطع بسعر {pay}"
        take = {2: "اتنين", 3: "تلاتة", 4: "أربعة"}.get(pieces, f"{pieces}")
        return (f"🔁 {deal}: ادفع <b>{total:,.0f} جنيه</b> وتاخد {take} "
                f"(القطعة <b>{per_txt} جنيه</b>)")
    percent = offer.get("percent")
    if not percent:
        return None
    cond = offer.get("condition") or _condition(offer.get("quote") or "")
    if offer.get("kind") == "multi" and offer.get("pieces"):
        n = offer["pieces"]
        if n != 2:
            return None      # never "اشتري ٥": one simple deal, two for less
        unit = price * (1 - percent / 100.0)
        total = unit * n
        unit_txt = f"{unit:,.2f}".rstrip("0").rstrip(".")
        total_txt = f"{total:,.2f}".rstrip("0").rstrip(".")
        words = {2: "قطعتين", 3: "٣ قطع", 4: "٤ قطع"}.get(n, f"{n} قطع")
        tail = ""
        if cond and cond.get("kind") == "card" and cond.get("name"):
            tail = f" · بكارت {cond['name']}"
        return (f"🔁 عند شراء {words}: القطعة تطلع <b>{unit_txt} جنيه</b> "
                f"(خصم {percent:.0f}% على الكمية · الاتنين <b>{total_txt} جنيه</b>){tail}")
    limits = _limits(offer)      # the cap and the floor the page itself states
    if cond and cond.get("kind") == "card":
        name = cond.get("name") or ""
        line = (f"💳 خصم {percent:.0f}% بكارت {name}" if name
                else f"💳 خصم {percent:.0f}% بكارت بنكي")
        line += limits
        if cond.get("signin"):
            line += " — لازم تسجل دخول"
        return line
    if cond and cond.get("kind") == "signin":
        return f"🔒 خصم {percent:.0f}%{limits} — لازم تسجل دخول"
    if cond and cond.get("kind") == "group":
        name = cond.get("name") or ""
        return (f"👥 خصم {percent:.0f}% {name}".strip() if name
                else f"👥 خصم {percent:.0f}% لمجموعة معينة")
    if offer.get("kind") == "coupon":
        # a coupon with no card, bank, group or sign-in named: anyone can apply it
        return f"🎟️ كوبون خصم {percent:.0f}%{limits} — فعّله قبل الدفع"
    return None


def caption_line(page, price, source=None):
    """Every caption line for the page-confirmed offers, joined by a newline.

    `page` is one offer dict or a list of them; None when nothing qualifies. Every
    number comes from the page: the single price it showed, times the offer its own
    block states. A page whose text names no condition gets no line for it, and a
    quantity deal always prints what the set costs and what one piece then costs,
    so the caption never shows a price higher than what the buyer pays
    (owner, Dec 10 2026).
    """
    if not price:
        return None
    found = page if isinstance(page, list) else ([page] if page else [])
    # One quantity line only, and only the simplest deal: two for less (owner,
    # Dec 10 2026). A page that also states "5 قطع" or a tiered deal gets no line
    # for it: the post shows the deal a buyer actually takes, not a ladder.
    # One quantity line only. A two-for-less deal always wins, from the page or
    # from the post; with none of those, a single 3-for-2 / 4-for-3 is shown the
    # same way (owner, Dec 10 2026). Two different ladders means no line at all.
    two = [o for o in found if o.get("pieces") == 2]
    src = source if isinstance(source, dict) and source.get("kind") == "qty" \
        and source.get("pay") else None
    if not two and src and src.get("pieces") == 2:
        two = [{"kind": "qty", "pieces": 2, "pay": src["pay"]}]
    if not two:
        small = [o for o in found
                 if o.get("kind") == "qty" and o.get("pieces") in (3, 4)]
        if len(small) == 1:
            two = small
        elif not small and src and src.get("pieces") in (3, 4):
            two = [{"kind": "qty", "pieces": src["pieces"], "pay": src["pay"]}]
    ordered = ([two[0]] if two else []) + [o for o in found if not o.get("pieces")]
    lines, seen_codes = [], set()
    for o in ordered:    # one line per distinct offer: the page often states the same
        ln = _line_for(o, price)   # coupon twice (a badge and the promo block), and a
        if ln and ln not in lines:  # caption that repeats a line reads like a glitch
            lines.append(ln)
            for code in o.get("codes") or []:   # every code, under its own offer
                if code not in seen_codes:      # the buyer needs it at checkout
                    seen_codes.add(code)
                    lines.append(f"🎟️ كود العرض: {code}")
    return "\n".join(lines) if lines else None
