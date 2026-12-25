"""Owner's Amazon Associates tag (Dec 25 2026): every buy link the bot
publishes carries offershunte0f-21, never the source channel's tag.

Note the tag spelling: after "offershunte" it is digit zero then f.
"""
import json
from pathlib import Path

import direct
import scanner

TAG = "offershunte0f-21"
SETTINGS = {"affiliate_tag": TAG, "growth_mode": False}
FOREIGN = ("https://www.amazon.eg/dp/B09RB9C46B?th=1&psc=1&linkCode=sl2"
           "&tag=haneenmohamed-21&linkId=8ddc9e6940ddcefd46597520d146bc0b"
           "&ref_=as_li_ss_tl&ascsubtag=srctok-734e081fbb71d907")


def test_config_carries_the_owners_tag_and_affiliate_is_on():
    cfg = json.loads((Path(__file__).resolve().parent.parent
                      / "scanner_config.json").read_text(encoding="utf-8"))
    s = cfg["settings"]
    assert s["affiliate_tag"] == TAG
    assert not s.get("growth_mode")
    assert scanner.affiliate_on(s)


def test_foreign_tag_and_tracking_params_are_replaced():
    link = scanner.product_link("B09RB9C46B", SETTINGS, url=FOREIGN)
    assert link == ("https://www.amazon.eg/dp/B09RB9C46B"
                    "?th=1&psc=1&tag=" + TAG)
    for gone in ("haneenmohamed", "linkId", "linkCode", "ascsubtag", "ref_"):
        assert gone not in link


def test_link_without_tag_gets_the_owners_tag():
    assert scanner.product_link("B09RB9C46B", SETTINGS) == \
        "https://www.amazon.eg/dp/B09RB9C46B?tag=" + TAG
    deal, _ = direct.classify_post(
        ["https://www.amazon.eg/gp/product/B09RB9C46B"], SETTINGS)
    assert deal["kind"] == "single"
    assert direct._product_link(scanner, "B09RB9C46B", SETTINGS,
                                deal["url"]).endswith("tag=" + TAG)


def test_short_link_resolved_to_asin_publishes_with_owners_tag():
    # link.amazon/... is followed across redirect hosts only (the Amazon page
    # is never requested); once the ASIN is known the published link is rebuilt
    # from it, so the short link owner's tag cannot survive.
    deal, _ = direct.classify_post(
        ["https://link.amazon/B08h8LQZl"], SETTINGS,
        resolver=lambda u: ("B09RB9C46B", None))
    assert deal["kind"] == "single"
    link = direct._product_link(scanner, "B09RB9C46B", SETTINGS, deal["url"])
    assert link == "https://www.amazon.eg/dp/B09RB9C46B?tag=" + TAG
    assert "link.amazon" not in link


def test_collection_link_swaps_tag_and_drops_tracking():
    src = ("https://www.amazon.eg/s?k=B0AAAAAAAA%7CB0BBBBBBBB"
           "&tag=hot_offer-21&linkId=abc&ascsubtag=srctok&ref_=as_li_ss_tl")
    deal, _ = direct.classify_post([src], SETTINGS)
    assert deal["kind"] == "grouped"
    assert deal["link"].endswith("tag=" + TAG)
    for gone in ("hot_offer", "linkId", "ascsubtag", "ref_"):
        assert gone not in deal["link"]


def test_non_amazon_link_is_not_republished_or_retagged():
    deals, reasons = direct.classify_posts(
        ["https://example.com/dp/B09RB9C46B?tag=someone-21"], SETTINGS)
    assert deals == [] and "not_amazon" in reasons
