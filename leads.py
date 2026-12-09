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

REDIRECT_HOSTS = {"3rrood.com", "www.3rrood.com", "amzn.eu", "amzn.to", "a.co", "amzn.com", "link.amazon", "amzlinks.in", "www.amzlinks.in", "tinyurl.com", "www.tinyurl.com", "amzon.my", "www.amzon.my"}
AMAZON_HOSTS = {"amazon.eg", "www.amazon.eg"}
ASIN_RE = re.compile(r"/(?:dp|gp/product|gp/aw/d)/([A-Z0-9]{10})(?:[/?#]|$)")
URL_RE = re.compile(r"https?://[^\s\"'<>]+")
UA = {"User-Agent": "Mozilla/5.0 (compatible; DealsBot-leads/1.0)"}


def asin_from(url):
    m = ASIN_RE.search(urlparse(url).path)
    return m.group(1) if m else None


def _asins_in_query(url):
    """ASINs named by an amazon.eg search link (k=A|B|C), in order, no duplicates."""
    raw = (parse_qs(urlparse(url).query).get("k") or [""])[0]
    out = []
    for tok in re.split(r"[|,\s]+", raw):
        if re.fullmatch(r"[A-Z0-9]{10}", tok) and tok not in out:
            out.append(tok)
    return out


def _final_url(url, get=None, max_hops=5):
    """Follow the redirect chain to the page it lands on (no ASIN logic)."""
    get = get or (lambda u: requests.get(u, headers=UA, timeout=15, allow_redirects=False))
    for _ in range(max_hops):
        host = urlparse(url).netloc.lower()
        if host in AMAZON_HOSTS:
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
        url = urljoin(url, loc)
    return None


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
            u = (u or "").strip()
            p = urlparse(u)
            if (u.startswith("http") and p.netloc.lower() != "t.me" and u not in urls
                    and (p.path.strip("/") or p.query)):          # a bare homepage is no product
                urls.append(u)
        # links in the text AND the inline buttons under the post (deal channels put the product there)
        for a in msg.select(".tgme_widget_message_text a[href], .tgme_widget_message_inline_keyboard a[href], "
                            ".tgme_widget_message_inline_button[href]"):
            add(a.get("href"))
        for u in URL_RE.findall(body.get_text(" ")):
            add(u.rstrip(".,)"))
        if urls:
            posts.append((pid, urls, body.get_text(" ", strip=True)))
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
    for _ in range(max_hops):
        host = urlparse(url).netloc.lower()
        if host in AMAZON_HOSTS:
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
            url = urljoin(url, loc)
            continue
        # no HTTP redirect: some shorteners redirect with a meta refresh / script
        links = _links_in(r.text)
        for u in links:
            if urlparse(u).netloc.lower() in AMAZON_HOSTS and asin_from(u):
                return asin_from(u)
        for u in links:      # a shortener of Amazon's own inside the page
            if urlparse(u).netloc.lower() in REDIRECT_HOSTS and urlparse(u).netloc.lower() != host:
                url = u
                break
        else:
            hosts = sorted({urlparse(u).netloc.lower() for u in links})[:5]
            note(f"page has no amazon link (body {len(r.text or '')} bytes, hosts in page: {hosts})")
            return None
    note("too many hops")
    return None
