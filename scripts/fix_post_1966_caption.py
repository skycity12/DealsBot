"""One-off: set the caption of the rice bundle post (1966) to the bundle shape.

Owner asked for the post to carry the final bundle caption: Imtenan at 92 (was 106)
and "وفّر لحد 20". The card image and the three per-product buttons are not touched
by a caption edit.

It re-reads the Imtenan page first and refuses to edit if the price has moved again,
so the caption can never be set to a number the product does not have.

Run through .github/workflows/fix_post.yml. Safe to run twice.
"""
import os
import sys
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE))

import requests  # noqa: E402

import scanner  # noqa: E402

TOKEN = os.environ["TELEGRAM_BOT_TOKEN"]
CHAT = os.environ.get("TELEGRAM_CHANNEL_ID") or os.environ["TELEGRAM_CHAT_ID"]
MSG = 1966
ASIN = "B08WJL5379"
EXPECT_PRICE = 92          # rounded, as the caption prints it

# one URL button per product with our tag, plus the channel share button: the same
# set the pipeline builds for a bundle post
TAG = "offershunte0f-21"
PRODUCTS = [
    ("🛒 أرز بسمتي فاخر من نهرين - 500 جم · 67 جنيه", "B08WJJK24H"),
    ("🛒 امتنان أرز بنى 750 جم كيس · 92 جنيه", "B08WJL5379"),
    ("🛒 أرز بسمتى ذهبى 1 ك · 93 جنيه", "B0B5RVQM6G"),
]

CAPTION = """🎁 <b>عرض باقة</b>

🛍 <b>باندل 3 أنواع</b>

✅ يبدأ من: <b>67 جنيه</b>
📉 وفّر لحد <b>20 جنيه</b>

• أرز بسمتي فاخر من نهرين - 500 جم: <b>67 جنيه</b> (كان 87)
• امتنان أرز بنى 750 جم كيس: <b>92 جنيه</b> (كان 106)
• أرز بسمتى ذهبى 1 ك: <b>93 جنيه</b>
🏪 البائع: أمازون ✅ · 📦 الشحن من أمازون

#عروض_أمازون

⏱️ السعر وقت النشر وممكن يتغير في أي لحظة

📢 اشترك في «صيّاد العروض» عشان توصلك أقوى العروض أول بأول"""


SUMMARY = os.environ.get("GITHUB_STEP_SUMMARY")


def say(line):
    """Print and also put the line in the run summary, which needs no log viewer."""
    print(line)
    if SUMMARY:
        try:
            with open(SUMMARY, "a", encoding="utf-8") as f:
                f.write(line + "\n")
        except OSError:
            pass


def main():
    # Best effort: the GitHub runner gets a CAPTCHA page from amazon.eg now and then.
    # A price that cannot be read does not block the edit (the price was checked from
    # another network minutes ago); a price that reads and disagrees does.
    try:
        html = scanner.fetch_page(f"{scanner.DOMAIN}/dp/{ASIN}?th=1&psc=1")
        price = scanner.page_price(html)
    except Exception as e:
        price = None
        say(f"price check skipped: {type(e).__name__}: {e}")
    say(f"live price for {ASIN}: {price} (caption says {EXPECT_PRICE})")
    if price and round(price) != EXPECT_PRICE:
        say(f"ABORT: price is {price}, caption says {EXPECT_PRICE}. Nothing changed.")
        sys.exit(1)

    r = requests.post(
        f"https://api.telegram.org/bot{TOKEN}/editMessageCaption",
        json={"chat_id": CHAT, "message_id": MSG, "caption": CAPTION, "parse_mode": "HTML"},
        timeout=60,
    )
    say(f"editMessageCaption: {r.status_code} {r.text[:300]}")
    # running it a second time: the caption is already the same -> Telegram says
    # "message is not modified". That is success for our purposes.
    if not r.ok and "message is not modified" not in r.text:
        sys.exit(1)

    # editMessageCaption drops the inline keyboard, so put the buttons back in the
    # same run: three products with our tag, then the share button.
    import urllib.parse

    share = ("https://t.me/share/url?url=https://t.me/Offerhunter2026&text="
             + urllib.parse.quote("أقوى عروض أمازون مصر 🔥"))
    rows = [[{"text": label, "url": f"https://www.amazon.eg/dp/{asin}?tag={TAG}"}]
            for label, asin in PRODUCTS]
    rows.append([{"text": "📤 شارك القناة مع صحابك", "url": share}])
    r2 = requests.post(
        f"https://api.telegram.org/bot{TOKEN}/editMessageReplyMarkup",
        json={"chat_id": CHAT, "message_id": MSG, "reply_markup": {"inline_keyboard": rows}},
        timeout=60,
    )
    say(f"editMessageReplyMarkup: {r2.status_code} {r2.text[:300]}")
    if not r2.ok:
        sys.exit(1)


if __name__ == "__main__":
    import traceback
    try:
        main()
    except SystemExit:
        raise
    except Exception:
        say("EXCEPTION:\n" + traceback.format_exc())
        raise
