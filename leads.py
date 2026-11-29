"""Lead channels: read the PUBLIC web preview of a Telegram channel, take only the
Amazon product codes (ASINs) out of its links, and hand them to the normal pipeline.

Nothing from the channel's text or pictures is reused. The deal itself (title,
price, discount, shipping) is read from the Amazon page by the bot, then posted in
our own words, card and affiliate link. Short links are followed one hop at a time
and ONLY across a fixed list of redirect hosts; Amazon pages are never fetched here.
"""
import re
from urllib.parse import urljoin, urlparse

import requests
from bs4 import BeautifulSoup

REDIRECT_HOSTS = {"3rrood.com", "www.3rrood.com", "amzn.eu", "amzn.to", "a.co", "amzn.com"}
AMAZON_HOSTS = {"amazon.eg", "www.amazon.eg"}
ASIN_RE = re.compile(r"/(?:dp|gp/product|gp/aw/d)/([A-Z0-9]{10})(?:[/?#]|$)")
URL_RE = re.compile(r"https?://[^\s\"'<>]+")
UA = {"User-Agent": "Mozilla/5.0 (compatible; DealsBot-leads/1.0)"}


def asin_from(url):
    m = ASIN_RE.search(urlparse(url).path)
    return m.group(1) if m else None


def parse_channel(html, limit=30):
    """-> [(post_id, [urls])] for the newest `limit` posts of a t.me/s/<channel> page."""
    soup = BeautifulSoup(html, "html.parser")
    posts = []
    for msg in soup.select(".tgme_widget_message"):
        pid = msg.get("data-post")
        body = msg.select_one(".tgme_widget_message_text")
        if not pid or body is None:
            continue
        urls = []
        for a in body.select("a[href]"):
            u = a["href"].strip()
            if u.startswith("http") and urlparse(u).netloc.lower() != "t.me" and u not in urls:
                urls.append(u)
        for u in URL_RE.findall(body.get_text(" ")):
            u = u.rstrip(".,)")
            if urlparse(u).netloc.lower() != "t.me" and u not in urls:
                urls.append(u)
        if urls:
            posts.append((pid, urls))
    return posts[-limit:]


def resolve_asin(url, get=None, max_hops=5):
    """Follow redirects by hand. Returns an ASIN when the chain reaches amazon.eg, else None.
    The amazon.eg page itself is never requested."""
    get = get or (lambda u: requests.get(u, headers=UA, timeout=15, allow_redirects=False))
    for _ in range(max_hops):
        host = urlparse(url).netloc.lower()
        if host in AMAZON_HOSTS:
            return asin_from(url)
        if host not in REDIRECT_HOSTS:
            return None
        try:
            r = get(url)
        except requests.RequestException:
            return None
        loc = r.headers.get("Location")
        if r.status_code in (301, 302, 303, 307, 308) and loc:
            url = urljoin(url, loc)
            continue
        # no HTTP redirect: some shorteners redirect with a meta refresh / script
        for u in URL_RE.findall((r.text or "")[:200000]):
            if urlparse(u).netloc.lower() in AMAZON_HOSTS and asin_from(u):
                return asin_from(u)
        return None
    return None
