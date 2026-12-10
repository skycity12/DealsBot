"""Collection pages: an Amazon link that lands on a search or catalogue page
instead of one product (owner, Dec 10 2026).

A source post can point at "تشكيلة" — a keyword search, a brand store or a deal
promotion — with no ASIN anywhere. The bot takes the first few products of that
page and treats them like any other product: their own page, their own price,
their own seller, the same caption rules.

is_collection_url(url)      -> True for a search/catalogue/promotion page
items_from_html(html, n)    -> [{asin, title, price, list_price, image, url}] (first n)
"""
import re
from urllib.parse import urlparse

from bs4 import BeautifulSoup

COLLECTION_PATHS = re.compile(r"^/(s|b|stores|gp/search|promotion|deals)(/|$)")
PRICE_RE = re.compile(r"([\d٠-٩][\d.,٠-٩]*)")


def is_collection_url(url):
    """A search or catalogue page, not a product page."""
    if not url:
        return False
    path = urlparse(url).path or "/"
    return bool(COLLECTION_PATHS.match(path))


def _price(text):
    if not text:
        return None
    t = text.translate(str.maketrans("٠١٢٣٤٥٦٧٨٩", "0123456789"))
    m = PRICE_RE.search(t)
    if not m:
        return None
    try:
        return float(m.group(1).replace(",", "").replace("،", ""))
    except ValueError:
        return None


def items_from_html(html, limit=5):
    """The first `limit` products of a collection page, in the page's own order.

    Only cards that carry an ASIN and a readable price count: the rest of a search
    page is ads, banners and "see more" tiles, and a product with no price cannot
    go through the pre-publish check anyway.
    """
    if not html:
        return []
    soup = BeautifulSoup(html, "html.parser")
    out, seen = [], set()
    for card in soup.select("div[data-asin]"):
        asin = (card.get("data-asin") or "").strip()
        if not asin or asin in seen:
            continue
        price_el = card.select_one(
            'span.a-price:not([data-a-strike="true"]) span.a-offscreen'
        )
        price = _price(price_el.get_text() if price_el else "")
        if not price:
            continue
        list_el = card.select_one('span.a-price[data-a-strike="true"] span.a-offscreen')
        list_price = _price(list_el.get_text()) if list_el else None
        title_el = card.select_one("h2")
        img_el = card.select_one("img.s-image") or card.select_one("img")
        candidates = []
        if title_el:
            candidates.append(title_el.get_text(" ", strip=True))
            candidates.append((title_el.get("aria-label") or "").strip())
        if img_el:
            candidates.append((img_el.get("alt") or "").strip())
        title = max(candidates, key=len, default="") or asin
        out.append({"asin": asin, "title": title.strip()[:200], "price": price,
                    "list_price": list_price,
                    "image": img_el.get("src") if img_el else None,
                    "url": f"https://www.amazon.eg/dp/{asin}"})
        seen.add(asin)
        if len(out) >= limit:
            break
    return out
