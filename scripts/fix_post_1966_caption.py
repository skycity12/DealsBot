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


def main():
    html = scanner.fetch_page(f"{scanner.DOMAIN}/dp/{ASIN}?th=1&psc=1")
    price = scanner.page_price(html)
    print(f"[fix] {ASIN} live price: {price}")
    if not price or round(price) != EXPECT_PRICE:
        print(f"[fix] ABORT: price is {price}, caption says {EXPECT_PRICE}. Nothing changed.")
        sys.exit(1)

    r = requests.post(
        f"https://api.telegram.org/bot{TOKEN}/editMessageCaption",
        json={"chat_id": CHAT, "message_id": MSG, "caption": CAPTION, "parse_mode": "HTML"},
        timeout=60,
    )
    print("editMessageCaption:", r.status_code, r.text[:400])
    if not r.ok:
        sys.exit(1)


if __name__ == "__main__":
    main()
