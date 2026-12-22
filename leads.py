"""Lead channels: read the PUBLIC web preview of a Telegram channel, take only the
Amazon product codes (ASINs) out of its links, and hand them to the normal pipeline.

Nothing from the channel's text or pictures is reused. The deal itself (title,
price, discount, shipping) is read from the Amazon page by the bot, then posted in
our own words, card and affiliate link. Short links are followed one hop at a time
and ONLY across a fixed list of redirect hosts; Amazon pages are never fetched here.
"""
import re
from urllib.parse import parse_qs, unquote, urljoin, urlparse

import requests
from bs4 import BeautifulSoup

REDIRECT_HOSTS = {"3rrood.com", "www.3rrood.com", "amzn.eu", "www.amzn.eu",
                  "amzn.to", "www.amzn.to", "a.co", "www.a.co", "amzn.com",
                  "www.amzn.com", "amzn.asia", "www.amzn.asia", "link.amazon",
                  "www.link.amazon", "amzlinks.in", "www.amzlinks.in",
                  "tinyurl.com", "www.tinyurl.com", "amzon.my", "www.amzon.my"}
AMAZON_HOSTS = {"amazon.eg", "www.amazon.eg"}
ASIN_RE = re.compile(
    r"/(?:dp|gp/product(?:/glance)?|gp/aw/d|gp/offer-listing|"
    r"exec/obidos/ASIN|product)/([A-Za-z0-9]{10})(?:[/?#]|$)", re.I)
# scheme-ful links, plus the scheme-less forms channels paste as plain text
# ("www.amazon.eg/dp/...", "amzn.to/...", "a.co/...", "link.amazon/...")
_BARE_HOSTS = (r"(?:www\.)?(?:amazon\.eg|amzn\.to|amzn\.eu|amzn\.com|amzn\.asia|"
               r"a\.co|link\.amazon|3rrood\.com|amzlinks\.in|amzon\.my|tinyurl\.com)")
URL_RE = re.compile(r"https?://[^\s\"'<>]+|www\.[^\s\"'<>]+|" + _BARE_HOSTS + r"/[^\s\"'<>]+",
                    re.I)
UA = {"User-Agent": "Mozilla/5.0 (compatible; DealsBot-leads/1.0)"}


def normalize_url(url):
    """Give a scheme-less link its scheme ("www.amazon.eg/dp/X", "amzn.to/X",
    "//amzn.to/X" -> https://...). Anything else is returned stripped, unchanged;
    classification still happens by exact hostname in url_kind."""
    u = (url or "").strip().strip("<>\"'")
    if u.startswith("//"):
        return "https:" + u
    if re.match(r"(?:www\.|" + _BARE_HOSTS + r"/)", u, re.I):
        return "https://" + u
    return u


def asin_from(url):
    """ASIN from a product route (/dp/, /gp/product/, /gp/aw/d/,
    /gp/offer-listing/, /exec/obidos/ASIN/, /product/) or an asin=/ASIN=
    query parameter. Normalized to upper case; no page is opened."""
    parsed = urlparse(normalize_url(url))
    m = ASIN_RE.search(parsed.path)
    if m:
        return m.group(1).upper()
    query = parse_qs(parsed.query)
    for name in ("asin", "ASIN", "creativeASIN"):
        for tok in query.get(name) or []:
            if re.fullmatch(r"[A-Za-z0-9]{10}", tok.strip()):
                return tok.strip().upper()
    return None


def _asins_in_query(url):
    """ASINs named by an amazon.eg search link (k=A|B|C), in order, no duplicates."""
    raw = (parse_qs(urlparse(normalize_url(url)).query).get("k") or [""])[0]
    out = []
    for tok in re.split(r"[|,\s]+", raw):
        if re.fullmatch(r"[A-Z0-9]{10}", tok) and tok not in out:
            out.append(tok)
    return out


def _final_url(url, get=None, max_hops=5):
    """Follow the redirect chain to the page it lands on (no ASIN logic)."""
    get = get or (lambda u: requests.get(u, headers=UA, timeout=15, allow_redirects=False))
    url = normalize_url(url)
    for _ in range(max_hops):
        host = (urlparse(url).hostname or "").lower()
        if host in AMAZON_HOSTS or host.endswith(".amazon.eg"):
            return url
        if host not in REDIRECT_HOSTS:
            return None
        try:
            r = get(url)
        except requests.RequestException:
            return None
        loc = r.headers.get("location") or ""
        if not loc:
            return None
        url = urljoin(url, normalize_url(loc))
    return None


def final_url(url, get=None, max_hops=5):
    """The amazon.eg destination a short link lands on, learned from redirect headers
    only; the Amazon page itself is never requested."""
    return _final_url(url, get=get, max_hops=max_hops)


def asins_in_query(url):
    """ASINs named by a search link's k= list, in order, no duplicates."""
    return _asins_in_query(url)


def resolve_asin_set(url, get=None, trace=None):
    """Every ASIN a source link names: [asin] for a product link, the k=A|B|C list
    for an Amazon search link (a bundle post), [] when the link names no product."""
    one = resolve_asin(url, get=get, trace=trace)
    if one:
        return [one]
    final = _final_url(url, get=get)
    direct = asin_from(final) if final else None
    if direct:
        return [direct]
    found = _asins_in_query(final) if final else []
    if found and trace is not None:
        trace.append(f"search page names {len(found)} ASINs")
    return found


CATEGORY_WORDS = ("الأكثر مبيعا", "الأكثر مبيعاً", "الاكثر مبيعا", "الاكثر مبيع",
                  "الأكثر مبيع", "خصومات", "عروض", "تسوق",
                  "اشتري الآن", "اشترى الآن", "تصفح", "كل العروض", "باقى", "باقي",
                  "التصنيفات", "قسم")
PRICE_RE = re.compile(r"(?:\d[\d,\.]*\s*(?:جنيه|ج\.م|ج))|(?:بسعر\s*\d)|"
                      r"(?:بدلا من\s*\d)|(?:بدلاً من\s*\d)|(?:بـ?\s*\d)")
def url_kind(url):
    """Classify by exact hostname, never by a substring of a link's domain.
    Scheme-less forms ("www.amazon.eg/...", "amzn.to/...") are normalized first."""
    try:
        loc = urlparse(normalize_url(url))
        if loc.scheme not in {"http", "https"} or loc.username or loc.password:
            return None
        if loc.port not in (None, 80, 443):
            return None
        host = (loc.hostname or "").lower()
        if host in AMAZON_HOSTS or host.endswith(".amazon.eg"):
            return "amazon"
        if host in REDIRECT_HOSTS:
            return "short"
    except ValueError:
        return None
    return None


def resolve_product(url, get=None, max_hops=5):
    """Resolve only HTTP redirects on approved hosts; never request the Amazon page.

    A search query containing an ASIN is not a product page. The caller counts
    rejected destinations and unresolved redirects separately.
    """
    get = get or (lambda u: requests.get(u, headers=UA, timeout=15, allow_redirects=False))
    url = normalize_url(url)
    short = url_kind(url) == "short"
    for _ in range(max_hops + 1):
        kind = url_kind(url)
        if kind == "amazon":
            # Match product routes (optionally localized), not a /dp/ fragment
            # embedded deeper in a search, storefront or category URL.
            path = urlparse(url).path
            path = re.sub(r"^/-/[a-z]{2}(?:-[a-z]{2})?/", "/", path)
            nonproduct = re.match(r"^/(?:s|b|stores|gp/search|promotion|deals)(?:/|$)", path)
            if not nonproduct and re.match(
                    r"^/(?:[^/]+/)?(?:dp|gp/product(?:/glance)?|gp/aw/d|"
                    r"gp/offer-listing|exec/obidos/ASIN|product)(?:/|$)", path, re.I):
                asin = asin_from(url)
                if asin:
                    return asin, None
            return None, "skip_category"
        if kind != "short" or _ == max_hops:
            break
        try:
            r = get(url)
        except requests.RequestException:
            break
        location = r.headers.get("Location")
        if r.status_code not in (301, 302, 303, 307, 308) or not location:
            break
        url = urljoin(url, normalize_url(location))
    return None, "skip_short_domain" if short else "skip_category"


def _link_context(lines, url):
    """The words just before a link: the same line up to the link, else the line above."""
    for i, line in enumerate(lines):
        if url in line:
            before = line.split(url)[0].strip()
            if before:
                return before
            prev = lines[i - 1].strip() if i else ""
            # a previous line that carries its own link says nothing about this one
            return "" if "http" in prev else prev
    return ""


def pick_product_links(lines, urls, limit=2):
    """Which links of a post are products (owner, Dec 12 2026).

    A link is a product when the words before it name a product and a price, or when
    it is the first Amazon link of the post. A link whose words are a category or a
    round-up ("الأكثر مبيعا", "خصومات", "عروض", "تسوق", "اشتري الآن", "تصفح",
    "كل العروض"), or a link that is not Amazon, is skipped as a category link. A link
    with no clear words is skipped as ambiguous: the page is never opened to find out.

    -> (product_urls, skipped_category, skipped_ambiguous)
    """
    lines = lines if isinstance(lines, (list, tuple)) else str(lines or "").split("\n")
    picked, skipped_cat, skipped_amb = [], 0, 0
    seen_amazon = False
    for url in urls or []:
        if url_kind(url) is None:
            skipped_cat += 1          # not an Amazon link: never opened
            continue
        first_amazon = not seen_amazon
        seen_amazon = True
        ctx = _link_context(lines, url)
        low = ctx.replace("\u200f", "").replace("\u200e", "")
        if any(w in low for w in CATEGORY_WORDS):
            skipped_cat += 1
        elif PRICE_RE.search(low) or first_amazon:
            if len(picked) < limit:
                picked.append(url)
            else:
                skipped_cat += 1
        else:
            skipped_amb += 1
    return picked, skipped_cat, skipped_amb


def parse_channel(html, limit=30):
    """-> [(post_id, [urls], post_text)] for the newest `limit` posts of a t.me/s/<channel> page."""
    soup = BeautifulSoup(html, "html.parser")
    posts = []
    for msg in soup.select(".tgme_widget_message"):
        pid = msg.get("data-post")
        body = msg.select_one(".tgme_widget_message_text")
        if not pid or body is None:
            continue
        urls = []

        def add(u):
            u = normalize_url((u or "").strip().rstrip(".,)"))
            p = urlparse(u)
            if (u.startswith("http") and (p.hostname or "").lower() != "t.me" and u not in urls
                    and (p.path.strip("/") or p.query)):          # a bare homepage is no product
                urls.append(u)
        # links in the text AND the inline buttons under the post (deal channels put the product there)
        for a in msg.select(".tgme_widget_message_text a[href], .tgme_widget_message_inline_keyboard a[href], "
                            ".tgme_widget_message_inline_button[href]"):
            add(a.get("href"))
        for u in URL_RE.findall(body.get_text(" ")):
            add(u.rstrip(".,)"))
        if urls:
            posts.append((pid, urls, body.get_text(" ", strip=True),
                          body.get_text("\n", strip=True)))
    return posts[-limit:]


def _links_in(body):
    """URLs inside a page body, also when escaped (https:\\/\\/...) or percent-encoded."""
    body = (body or "")[:300000].replace("\\/", "/").replace("&amp;", "&")
    found = URL_RE.findall(body) + URL_RE.findall(unquote(body))
    return [u.rstrip(".,);\\") for u in found]


def resolve_asin(url, get=None, max_hops=5, trace=None):
    """Follow redirects by hand. Returns an ASIN when the chain reaches amazon.eg, else None.
    The amazon.eg page itself is never requested. `trace` collects what each hop answered,
    so the log can explain a failure."""
    get = get or (lambda u: requests.get(u, headers=UA, timeout=15, allow_redirects=False))
    note = trace.append if trace is not None else (lambda _: None)
    url = normalize_url(url)
    for _ in range(max_hops):
        host = (urlparse(url).hostname or "").lower()
        if host in AMAZON_HOSTS or host.endswith(".amazon.eg"):
            return asin_from(url)
        if host not in REDIRECT_HOSTS:
            note(f"left to {host or url[:40]}")
            return None
        try:
            r = get(url)
        except requests.RequestException as e:
            note(f"{host}: request failed ({type(e).__name__})")
            return None
        loc = r.headers.get("Location")
        note(f"{host}: HTTP {r.status_code}" + (f" -> {urlparse(loc).netloc or loc[:30]}" if loc else ""))
        if r.status_code in (301, 302, 303, 307, 308) and loc:
            url = urljoin(url, normalize_url(loc))
            continue
        # no HTTP redirect: some shorteners redirect with a meta refresh / script
        links = [normalize_url(u) for u in _links_in(r.text)]
        for u in links:
            if url_kind(u) == "amazon" and asin_from(u):
                return asin_from(u)
        for u in links:      # a shortener of Amazon's own inside the page
            if url_kind(u) == "short" and (urlparse(u).hostname or "").lower() != host:
                url = u
                break
        else:
            hosts = sorted({(urlparse(u).hostname or "").lower() for u in links})[:5]
            note(f"page has no amazon link (body {len(r.text or '')} bytes, hosts in page: {hosts})")
            return None
    note("too many hops")
    return None
