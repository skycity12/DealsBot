"""Lead channels: ASINs only, redirects by hand, Amazon never fetched by the resolver."""
import sys
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
import leads  # noqa: E402
import scanner  # noqa: E402
from test_main_integration import MainBase  # noqa: E402

CHANNEL = '''
<div class="tgme_widget_message" data-post="deals_me/101"><div class="tgme_widget_message_text">
عرض <a href="https://3rrood.com/AAA">link</a> <a href="https://t.me/deals_me">ch</a></div></div>
<div class="tgme_widget_message" data-post="deals_me/102"><div class="tgme_widget_message_text">
سحب https://3rrood.com/Competition</div></div>
<div class="tgme_widget_message" data-post="deals_me/103"><div class="tgme_widget_message_text">no links</div></div>
'''


class R:
    def __init__(self, code=200, loc=None, text=""):
        self.status_code, self.headers, self.text = code, ({"Location": loc} if loc else {}), text


class TestLeads(unittest.TestCase):
    def test_parse_channel_takes_links_only(self):
        posts = leads.parse_channel(CHANNEL)
        self.assertEqual([p for p, _ in posts], ["deals_me/101", "deals_me/102"])
        self.assertEqual(posts[0][1], ["https://3rrood.com/AAA"])      # t.me link dropped

    def test_resolve_chain_to_amazon_eg_without_fetching_amazon(self):
        asked = []
        chain = {"https://3rrood.com/AAA": R(302, "https://amzn.eu/d/xyz"),
                 "https://amzn.eu/d/xyz": R(301, "https://www.amazon.eg/-/en/dp/B0ABCDEFGH?tag=their-21")}

        def get(u):
            asked.append(u)
            return chain[u]
        self.assertEqual(leads.resolve_asin("https://3rrood.com/AAA", get=get), "B0ABCDEFGH")
        self.assertTrue(all("amazon.eg" not in u for u in asked))

    def test_direct_amazon_link_keeps_only_the_asin_not_their_tag(self):
        u = "https://www.amazon.eg/-/ar/dp/B0CSK1RCM7/?smid=A1ZVRGNO5AYLOV&language=ar_AE&_encoding=UTF8&tag=a0a336-21"
        self.assertEqual(leads.resolve_asin(u, get=lambda x: 1 / 0), "B0CSK1RCM7")
        self.assertNotIn("a0a336", scanner.product_link("B0CSK1RCM7", {"affiliate_tag": "offershunte0f-21", "growth_mode": False}))

    def test_other_stores_and_unknown_hosts_are_ignored(self):
        get = lambda u: R(302, "https://www.noon.com/egypt-en/p/1")        # noqa: E731
        self.assertIsNone(leads.resolve_asin("https://3rrood.com/x", get=get))
        self.assertIsNone(leads.resolve_asin("https://evil.example/x", get=lambda u: 1 / 0))

    def test_meta_refresh_fallback_and_hop_limit(self):
        page = R(200, text='<meta http-equiv="refresh" content="0;url=https://www.amazon.eg/dp/B0ZZZZZZZZ">')
        self.assertEqual(leads.resolve_asin("https://3rrood.com/y", get=lambda u: page), "B0ZZZZZZZZ")
        loop = lambda u: R(302, "https://3rrood.com/y")                     # noqa: E731
        self.assertIsNone(leads.resolve_asin("https://3rrood.com/y", get=loop))

    def test_product_card_reads_prices_and_image(self):
        html = ('<span id="productTitle">Pyrex Set</span>'
                '<span class="priceToPay"><span class="a-offscreen">EGP 700</span></span>'
                '<span class="basisPrice"><span class="a-offscreen">EGP 1,000</span></span>'
                '<img id="landingImage" src="http://i/x.jpg">')
        self.assertEqual(scanner.product_card(html, "B0AAAAAAAA"), ("B0AAAAAAAA", "Pyrex Set", 700.0, 1000.0, "http://i/x.jpg"))
        self.assertIsNone(scanner.product_card("<p>blocked</p>", "B0AAAAAAAA"))


class TestLeadsInMain(MainBase):
    def test_lead_deal_is_published_through_normal_pipeline(self):
        prod = ('<span id="productTitle">Lead Pot</span>'
                '<span class="priceToPay"><span class="a-offscreen">EGP 700</span></span>'
                '<span class="basisPrice"><span class="a-offscreen">EGP 1,200</span></span>'
                '<img id="landingImage" src="http://i/x.jpg">'
                '<a id="sellerProfileTriggerId">Shop</a>'
                '<div id="fulfillerInfoFeature_feature_div">Ships from Amazon</div>')

        def fetch(url, retries=4):
            if "B0LEAD00001" in url:
                return prod
            return "" if "page=" in url else scanner_empty

        scanner_empty = "<html></html>"
        page = type("P", (), {"status_code": 200, "text": CHANNEL.replace("AAA", "AAA")})()
        nets = [mock.patch.object(leads, "resolve_asin", side_effect=lambda u, **k: "B0LEAD00001" if "AAA" in u else None),
                mock.patch.object(scanner.requests, "get", return_value=page),
                mock.patch.object(scanner, "make_card_bytes", return_value=None),
                mock.patch.object(scanner, "send_deal", return_value="photo")]
        self.cfg["sources"] = []
        self.run_main({"lead_channels": ["deals_me"], "dry_run": False}, fetch=fetch, net=nets)
        self.assertIn("[leads] deals_me: 2 posts read, 2 new", self.out)
        self.assertIn("B0LEAD00001", self.out)


if __name__ == "__main__":
    unittest.main()


class TestLeadDiscountRule(MainBase):
    def test_lead_with_small_discount_posts_but_amazon_scan_still_needs_30(self):
        prod = ('<span id="productTitle">Small Deal Pot</span>'
                '<span class="priceToPay"><span class="a-offscreen">EGP 900</span></span>'
                '<span class="basisPrice"><span class="a-offscreen">EGP 1,000</span></span>'
                '<img id="landingImage" src="http://i/x.jpg">'
                '<a id="sellerProfileTriggerId">Shop</a>'
                '<div id="fulfillerInfoFeature_feature_div">Ships from Amazon</div>')
        fetch = lambda url, retries=4: prod if "B0LEAD00001" in url else "<html></html>"   # noqa: E731
        page = type("P", (), {"status_code": 200, "text": CHANNEL})()
        nets = [mock.patch.object(leads, "resolve_asin", side_effect=lambda u, **k: "B0LEAD00001" if "AAA" in u else None),
                mock.patch.object(scanner.requests, "get", return_value=page),
                mock.patch.object(scanner, "make_card_bytes", return_value=None),
                mock.patch.object(scanner, "send_deal", return_value="photo")]
        self.cfg["sources"] = []
        self.run_main({"lead_channels": ["deals_me"], "dry_run": False}, fetch=fetch, net=nets)
        self.assertIn("[post][telegram] B0LEAD00001", self.out)     # 10% off, posted

    def test_amazon_scan_still_needs_30(self):
        self.run_main({"min_discount": 30})
        self.assertNotIn("B0LEAD", self.out)
        self.assertEqual(scanner.is_deal(900, 1000, {"min_list_price": 0, "min_discount": 30}), None)


class TestResolverDiagnostics(unittest.TestCase):
    def test_escaped_json_redirect_and_trace(self):
        page = R(200, text='<script>location="https:\\/\\/www.amazon.eg\\/dp\\/B0ESCAPED1?tag=x"</script>')
        tr = []
        self.assertEqual(leads.resolve_asin("https://3rrood.com/z", get=lambda u: page, trace=tr), "B0ESCAPED1")
        self.assertIn("HTTP 200", tr[0])

    def test_page_with_shortener_inside_is_followed_and_failure_is_explained(self):
        pages = {"https://3rrood.com/z": R(200, text='go: https://amzn.eu/d/abc'),
                 "https://amzn.eu/d/abc": R(302, "https://www.amazon.eg/dp/B0INSIDE01")}
        self.assertEqual(leads.resolve_asin("https://3rrood.com/z", get=pages.__getitem__), "B0INSIDE01")
        tr = []
        self.assertIsNone(leads.resolve_asin("https://3rrood.com/q", get=lambda u: R(403, text="blocked"), trace=tr))
        self.assertTrue(any("403" in x for x in tr) and any("no amazon link" in x for x in tr))


class TestLinkAmazon(unittest.TestCase):
    def test_link_amazon_short_link_is_followed(self):
        pages = {"https://link.amazon/B0eAm7PJu": R(301, "https://www.amazon.eg/dp/B0LINKAMZ1?th=1")}
        self.assertEqual(leads.resolve_asin("https://link.amazon/B0eAm7PJu", get=pages.__getitem__), "B0LINKAMZ1")


class TestButtonsAndHomepages(unittest.TestCase):
    def test_inline_button_links_are_read_and_bare_homepages_ignored(self):
        html = ('<div class="tgme_widget_message" data-post="c/1"><div class="tgme_widget_message_text">'
                'deal <a href="http://Amazon.eg/">Amazon.eg</a></div>'
                '<div class="tgme_widget_message_inline_keyboard"><a class="tgme_widget_message_inline_button" '
                'href="https://amzn.to/abc">Buy</a></div></div>')
        self.assertEqual(leads.parse_channel(html), [("c/1", ["https://amzn.to/abc"])])


class TestAmzlinks(unittest.TestCase):
    def test_link_amazon_via_amzlinks_reaches_the_asin(self):
        pages = {"https://link.amazon/B06aUrYdd": R(302, "https://amzlinks.in/x1"),
                 "https://amzlinks.in/x1": R(302, "https://www.amazon.eg/dp/B0AMZLINK1?tag=t")}
        tr = []
        self.assertEqual(leads.resolve_asin("https://link.amazon/B06aUrYdd", get=pages.__getitem__, trace=tr), "B0AMZLINK1")
