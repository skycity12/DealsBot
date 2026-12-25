"""Owner's own short buy links (Dec 25 2026).

Published links look short and carry no visible affiliate tag, e.g.
    https://deals.<owner>.workers.dev/B09RB9C46B
The owner's Cloudflare Worker (shortener/worker.js) 302-redirects that to
    https://www.amazon.eg/dp/B09RB9C46B?tag=offershunte0f-21
so the commission still lands on the owner. Stateless: the ASIN is the path,
variant params (th/psc/language/currency) ride along as a query, and grouped
(collection/search) destinations are base64url-encoded under /g/.

Shortening is OFF unless settings carry a valid https "shortener_base"
(the deployed Worker URL). Empty/invalid base, or affiliate off
(growth_mode / no tag), means callers keep publishing the full tagged
amazon.eg link exactly as before — the safe fallback.
"""
import base64
import re
from urllib.parse import urlencode, urlparse

ASIN_RE = re.compile(r"^[A-Z0-9]{10}$")
# Same allowlist scanner.product_link keeps from a source URL.
VARIANT_PARAMS = ("th", "psc", "language", "currency")


def shortener_base(s):
    """Normalized Worker base URL from settings, or "" when shortening is off."""
    base = str((s or {}).get("shortener_base") or "").strip().rstrip("/")
    if not base:
        return ""
    u = urlparse(base)
    if u.scheme != "https" or not u.netloc or u.query or u.fragment:
        return ""
    return base


def shortening_on(s):
    """Short links only when a Worker is configured AND affiliate is on:
    the Worker always appends the owner's tag, so shortening during
    growth_mode would silently re-enable the tag."""
    return bool(shortener_base(s)) and bool((s or {}).get("affiliate_tag")) \
        and not (s or {}).get("growth_mode")


def product_short_link(asin, s, kept_pairs=()):
    """Short link for one ASIN, or None when shortening is off / ASIN invalid.
    kept_pairs are the already-allowlisted variant params (th/psc/...)."""
    if not shortening_on(s) or not ASIN_RE.match(str(asin or "")):
        return None
    link = f"{shortener_base(s)}/{asin}"
    pairs = [(k, v) for k, v in kept_pairs if k in VARIANT_PARAMS and v]
    return f"{link}?{urlencode(pairs)}" if pairs else link


def grouped_short_link(full_url, s):
    """Short link for a grouped destination, or None when shortening is off.

    full_url must already be the cleaned amazon.eg destination (source tag
    and tracking stripped, owner's tag appended by the caller). Only the
    path+query are encoded; the Worker re-validates the host, strips any
    tag/tracking again and forces the owner's tag, so a tampered /g/ link
    can never become an open redirect or carry someone else's tag.
    """
    if not shortening_on(s):
        return None
    u = urlparse(str(full_url or ""))
    if u.scheme != "https" or u.netloc not in ("www.amazon.eg", "amazon.eg"):
        return None
    dest = u.path + (f"?{u.query}" if u.query else "")
    code = base64.urlsafe_b64encode(dest.encode()).decode().rstrip("=")
    return f"{shortener_base(s)}/g/{code}"
