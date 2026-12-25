"""Owner's own link shortener (Dec 25 2026): published buy links short with
no visible tag, Worker redirects to Amazon with offershunte0f-21.

Off by default (shortener_base empty) = full tagged links, unchanged.
"""
import base64
import json
import shutil
import subprocess
from pathlib import Path

import pytest

import direct
import scanner
import shortlink

TAG = "offershunte0f-21"
BASE = "https://deals.600markazy.workers.dev"
ON = {"affiliate_tag": TAG, "growth_mode": False, "shortener_base": BASE}
OFF = {"affiliate_tag": TAG, "growth_mode": False, "shortener_base": ""}
FOREIGN = ("https://www.amazon.eg/dp/B09RB9C46B?th=1&psc=1&linkCode=sl2"
           "&tag=haneenmohamed-21&linkId=abc&ascsubtag=srctok")


def test_config_shortener_off_by_default():
    cfg = json.loads((Path(__file__).resolve().parent.parent
                      / "scanner_config.json").read_text(encoding="utf-8"))
    assert cfg["settings"]["shortener_base"] == ""
    assert not shortlink.shortening_on(cfg["settings"])


def test_fallback_when_base_empty_is_full_tagged_link():
    assert scanner.product_link("B09RB9C46B", OFF, url=FOREIGN) == \
        "https://www.amazon.eg/dp/B09RB9C46B?th=1&psc=1&tag=" + TAG
    deal, _ = direct.classify_post(
        ["https://www.amazon.eg/s?k=B0AAAAAAAA%7CB0BBBBBBBB&tag=hot_offer-21"],
        OFF)
    assert deal["link"].startswith("https://www.amazon.eg/s?")
    assert deal["link"].endswith("tag=" + TAG)


def test_product_short_link_has_no_visible_tag():
    link = scanner.product_link("B09RB9C46B", ON, url=FOREIGN)
    assert link == BASE + "/B09RB9C46B?th=1&psc=1"
    for gone in (TAG, "haneenmohamed", "linkId", "ascsubtag", "amazon"):
        assert gone not in link
    assert scanner.product_link("B09RB9C46B", ON) == BASE + "/B09RB9C46B"


def test_grouped_short_link_and_stable_dedup_key():
    src = ("https://www.amazon.eg/s?k=B0AAAAAAAA%7CB0BBBBBBBB"
           "&tag=hot_offer-21&linkId=abc")
    deal_on, _ = direct.classify_post([src], ON)
    deal_off, _ = direct.classify_post([src], OFF)
    assert deal_on["kind"] == "grouped"
    assert deal_on["link"].startswith(BASE + "/g/")
    assert TAG not in deal_on["link"] and "hot_offer" not in deal_on["link"]
    # enabling the shortener must not change dedup identity (no repost)
    assert deal_on["key"] == deal_off["key"]
    # the encoded destination is the cleaned amazon.eg path+query
    code = deal_on["link"].split("/g/")[1]
    dest = base64.urlsafe_b64decode(code + "=" * (-len(code) % 4)).decode()
    assert dest.startswith("/s?k=")
    assert "hot_offer" not in dest and "linkId" not in dest


def test_bundle_short_link():
    link = scanner.product_link("B0AAAAAAAA+B0BBBBBBBB", ON)
    assert link.startswith(BASE + "/g/") and TAG not in link


def test_growth_mode_and_invalid_base_never_shorten():
    growth = dict(ON, growth_mode=True)
    assert scanner.product_link("B09RB9C46B", growth) == \
        "https://www.amazon.eg/dp/B09RB9C46B"
    for bad in ("http://deals.example.com", "not a url", BASE + "?x=1"):
        s = dict(ON, shortener_base=bad)
        assert scanner.product_link("B09RB9C46B", s).endswith("tag=" + TAG)


@pytest.mark.skipif(not shutil.which("node"), reason="node not available")
def test_worker_redirect_logic():
    worker = Path(__file__).resolve().parent.parent / "shortener" / "worker.js"
    grouped = base64.urlsafe_b64encode(
        b"/s?k=B0AAAAAAAA%7CB0BBBBBBBB&tag=hot_offer-21&linkId=abc"
    ).decode().rstrip("=")
    evil = base64.urlsafe_b64encode(
        b"//evil.example/phish").decode().rstrip("=")
    script = f"""
import {{ destinationFor }} from {json.dumps(worker.as_uri())};
const cases = [
  "https://deals.example/B09RB9C46B",
  "https://deals.example/B09RB9C46B?th=1&psc=1&tag=someone-21",
  "https://deals.example/g/{grouped}",
  "https://deals.example/g/{evil}",
  "https://deals.example/",
  "https://deals.example/not-an-asin",
];
console.log(JSON.stringify(cases.map(destinationFor)));
"""
    out = subprocess.run(["node", "--input-type=module", "-e", script],
                         capture_output=True, text=True, timeout=30)
    assert out.returncode == 0, out.stderr
    got = json.loads(out.stdout)
    assert got[0] == "https://www.amazon.eg/dp/B09RB9C46B?tag=" + TAG
    assert got[1] == ("https://www.amazon.eg/dp/B09RB9C46B"
                      "?th=1&psc=1&tag=" + TAG)
    assert got[2].startswith("https://www.amazon.eg/s?k=")
    assert got[2].endswith("tag=" + TAG)
    assert "hot_offer" not in got[2] and "linkId" not in got[2]
    assert got[3] is None          # no open redirect
    assert got[4] is None and got[5] is None
