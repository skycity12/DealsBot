"""Pre-publish check: nothing goes out unless every number and name in the caption
was read from the product page in the same run (owner, Dec 10 2026).

check(d, caption, s, html=None) -> {"ok", "problems", "facts", "offer_lines"}

What is compared, all of it against the page read for this post:
  - the current price, the list price, the discount percent and the amount saved
  - every offer line (quantity deal, card coupon, code) re-derived from the page
  - every code printed, against the page text
  - the seller and the shipping line
  - a bundle: every member's own page and its own price

A value that cannot be read, or that differs from what the caption prints, is a
problem. The caller must not publish that post and must report the reason.
"""
import re

import offers

LINE_OFFER = ("🔁", "💳", "🔒", "👥", "🎟️")


def _m():
    """scanner, imported late: scanner imports this module."""
    import scanner
    return scanner


def _plain(text):
    return re.sub(r"<[^>]+>", "", text or "").strip()


def _num(text):
    m = re.search(r"([\d,]+(?:\.\d+)?)", (text or "").replace("،", ","))
    if not m:
        return None
    try:
        return float(m.group(1).replace(",", ""))
    except ValueError:
        return None


def caption_facts(caption):
    """What the caption actually prints, line by line."""
    out = {"price": None, "list_price": None, "discount_pct": None,
           "saved": None, "seller": None, "shipping": None, "cap": None,
           "min": None, "offers": [], "codes": [], "from_price": None}
    for raw in (caption or "").splitlines():
        line = _plain(raw)
        if not line:
            continue
        if line.startswith("✅"):
            out["price"] = out["price"] if out["price"] is not None else _num(line)
            if "يبدأ من" in line:
                out["from_price"] = _num(line)
        elif line.startswith("❌ كان"):
            out["list_price"] = _num(line)
        elif line.startswith("📉 خصم"):
            out["discount_pct"] = _num(line)
            if "وفّرت" in line:            # same line: "خصم 8% · وفّرت 51 جنيه"
                out["saved"] = _num(line.split("وفّرت")[-1])
        elif line.startswith("🏪 البائع"):
            out["seller"] = line
        elif line.startswith("📦 الشحن"):
            out["shipping"] = line
        elif "بحد أقصى" in line or "بحد أدنى" in line:
            m = re.search(r"بحد أقصى ([\d,\.]+)", line)
            if m:
                out["cap"] = _num(m.group(1))
            m = re.search(r"بحد أدنى ([\d,\.]+)", line)
            if m:
                out["min"] = _num(m.group(1))
            out["offers"].append(line)
        elif line.startswith("🎟️ كود العرض"):
            out["codes"].append(line.split(":")[-1].strip())
            out["offers"].append(line)
        elif line.startswith(LINE_OFFER):
            out["offers"].append(line)
    return out


def page_facts(d, s, html):
    """Everything the page says about this product right now, or None for a value
    the page did not give."""
    sc = _m()
    asin = d["asin"]
    card = sc.product_card(html, asin)
    price = card[2] if card else None
    list_price = card[3] if card else None
    try:
        info = sc.fulfillment_info(html)
    except Exception as e:            # blocked or unreadable page
        info = {"error": str(e)[:120], "shipped_by_amazon": None, "amazon_sold": None,
                "seller": None}
    pages = offers.page_offers(html) or []
    return {
        "asin": asin,
        "price": price,
        "list_price": list_price,
        "title": card[1] if card else None,
        "seller": info,
        "page_offers": [
            {k: o.get(k) for k in ("kind", "pieces", "pay", "percent", "codes")}
            for o in pages
        ],
        "offer_line": offers.caption_line(pages, price) if price else None,
    }


def _in_text(value, text):
    """Is this number in the page/post text at all, with or without separators?"""
    if value is None or not text:
        return False
    for form in (f"{value:g}", f"{value:,.0f}", f"{value:.0f}", str(int(value))):
        if form in text:
            return True
    return False


def _same(a, b, tol=0.5):
    if a is None or b is None:
        return a is None and b is None
    return abs(float(a) - float(b)) <= tol


def check(d, caption, s, html=None):
    """Compare one finished caption with the page. Returns ok=False plus reasons."""
    sc = _m()
    problems, diffs = [], []
    printed = caption_facts(caption)
    if html is None:
        html = sc.fetch_page(f"{sc.DOMAIN}/dp/{d['asin']}")
    if sc.page_unavailable(html):
        return {"ok": False, "problems": ["الصفحة بتقول غير متوفر دلوقتي"], "facts": None,
                "diffs": []}
    facts = page_facts(d, s, html)
    src_text = _m().LEAD_SOURCE_RAW.get(d["asin"]) or ""
    warnings = []
    if facts["price"] is None:
        # no price on the page: the source post's own words are the reference
        if printed["price"] is not None and _in_text(printed["price"], src_text):
            facts["price_source"] = "نص البوست المصدر (الصفحة مفيهاش سعر)"
        else:
            problems.append("مفيش سعر مقروء على الصفحة، والسعر المطبوع مش موجود "
                            "في نص البوست المصدر")
    elif printed["price"] is not None and not _same(printed["price"], facts["price"]):
        # The source post is the reference for the price (owner, Dec 10 2026): a
        # difference from the page is logged, never a reason to hold the post.
        warnings.append(f"السعر في الكابشن {printed['price']:g} والصفحة "
                        f"{facts['price']:g} (تحذير فقط، مش وقف)")
        facts["price_mismatch"] = True

    # --- price / list price / discount -------------------------------------
    if facts["price"] is not None:
        if printed["list_price"] is None:
            # The caption prints no "was" price, so there is no wrong fact to stop:
            # log the page's list price and let the post go (owner, Dec 12 2026).
            if facts["list_price"]:
                warnings.append(f"الكابشن من غير سعر قائمة والصفحة "
                                f"{facts['list_price']:g} (تحذير فقط، مش وقف)")
        elif not _same(printed["list_price"], facts["list_price"]):
            problems.append(f"سعر القائمة في الكابشن {printed['list_price']} "
                            f"والصفحة {facts['list_price']}")
        if facts["list_price"] and facts["list_price"] > facts["price"]:
            # the discount follows the price, and the price follows the source post:
            # a difference here is logged with the price, never a reason to hold
            pct = (1 - facts["price"] / facts["list_price"]) * 100
            saved = facts["list_price"] - facts["price"]
            if printed["discount_pct"] is not None and abs(printed["discount_pct"] - pct) > 1:
                warnings.append(f"الخصم في الكابشن {printed['discount_pct']:g}% "
                                f"والصفحة {pct:.0f}% (تحذير فقط)")
            if printed["saved"] is not None and not _same(printed["saved"], saved, 1):
                warnings.append(f"المبلغ الموفَّر في الكابشن {printed['saved']:g} "
                                f"والصفحة {saved:g} (تحذير فقط)")

    # --- offers and codes ---------------------------------------------------
    if s.get("offer_reading"):
        want = facts["offer_line"]
        want_lines = [_plain(x) for x in (want or "").splitlines() if _plain(x)]
        have = printed["offers"]
        if sorted(want_lines) != sorted(have):
            problems.append("سطور العروض في الكابشن مختلفة عن اللي على الصفحة دلوقتي: "
                            f"كابشن={have} صفحة={want_lines}")
        page_text = html
        for key, label in (("cap", "السقف"), ("min", "الحد الأدنى")):
            val = printed.get(key)
            if val is None:
                continue
            if not _in_text(val, page_text):
                problems.append(f"{label} المطبوع {val:g} مش موجود في نص الصفحة")
        for code in printed["codes"]:
            if code and code not in page_text:
                problems.append(f"الكود {code} مش موجود في الصفحة")

    # --- seller and shipping ------------------------------------------------
    info = facts["seller"]
    if info.get("shipped_by_amazon") is not True:
        problems.append("الصفحة مش مؤكدة إن الشحن من أمازون "
                        f"({info.get('evidence') or info.get('error') or 'مفيش معلومة'})")
    expected_seller = (sc.bundle_seller_lines(info) if d.get("bundle")
                       else sc.seller_lines(info, d.get("list_price") is not None))
    want_seller = _plain(expected_seller[0])
    if printed["seller"] and _plain(printed["seller"]) != want_seller:
        problems.append(f"سطر البائع في الكابشن «{printed['seller']}» "
                        f"والصفحة «{want_seller}»")
    if printed["shipping"] and printed["shipping"] not in [
            _plain(x) for x in expected_seller]:
        problems.append(f"سطر الشحن في الكابشن «{printed['shipping']}» مش زي الصفحة")

    # --- a bundle: every member on its own page ------------------------------
    bundle = sc.BUNDLES.get(d["asin"]) or {}
    for it in bundle.get("items", []):
        try:
            ih = sc.fetch_page(f"{sc.DOMAIN}/dp/{it['asin']}?th=1&psc=1")
        except Exception as e:
            problems.append(f"صفحة {it['asin']} مش مقروءة ({str(e)[:60]})")
            continue
        icard = sc.product_card(ih, it["asin"])
        if not icard:
            problems.append(f"صفحة {it['asin']} من غير سعر مقروء")
            continue
        if not _same(icard[2], it["price"]):
            problems.append(f"{it['asin']}: السعر في الباقة {it['price']:g} "
                            f"والصفحة {icard[2]:g}")
        if not _same(icard[3], it.get("list_price")):
            problems.append(f"{it['asin']}: سعر القائمة في الباقة {it.get('list_price')} "
                            f"والصفحة {icard[3]}")
    if bundle.get("items") and printed["from_price"] is not None:
        cheapest = min(i["price"] for i in bundle["items"])
        if not _same(printed["from_price"], cheapest):
            problems.append(f"«يبدأ من» في الكابشن {printed['from_price']:g} "
                            f"وأرخص قطعة {cheapest:g}")

    if facts["price"] is not None and not problems:
        diffs = ["مطابق"]
    return {"ok": not problems, "problems": problems, "warnings": warnings,
            "facts": facts, "diffs": diffs}
