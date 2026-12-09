"""One-off: swap the card image on the rice bundle post (message 1966).

The caption and the per-product buttons on the live post are already right; the
card still carries the old numbers (Imtenan tile 92, SAVE UP TO 20). This rebuilds
the card through the fixed bundle path, with each member priced on its own product
page at its own variant, and replaces only the media. Caption and buttons are
re-sent unchanged.

Run through .github/workflows/fix_post.yml. Safe to run twice: same card, same post.

It refuses to touch the post when the fresh prices would disagree with the caption
that is already live, because that would swap one mismatch for another.
"""
import json
import os
import sys
import urllib.parse
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE))

import requests  # noqa: E402

import scanner  # noqa: E402

TOKEN = os.environ["TELEGRAM_BOT_TOKEN"]
CHAT = os.environ.get("TELEGRAM_CHANNEL_ID") or os.environ["TELEGRAM_CHAT_ID"]
MSG = 1966
KEY = "B08WJJK24H+B08WJL5379+B0B5RVQM6G"
TAG = "offershunte0f-21"

# what the live caption says, and what the new card must therefore show
EXPECT_PRICES = [67, 75, 93]
EXPECT_SAVE = 31

CAPTION = """🎁 <b>عرض باقة</b>

🛍 <b>باندل 3 أنواع</b>

✅ يبدأ من: <b>67 جنيه</b>
📉 وفّر لحد <b>31 جنيه</b>

• أرز بسمتي فاخر من نهرين 500 جم: <b>67 جنيه</b> (كان 87)
• امتنان ارز بني 750 جم كيس: <b>75 جنيه</b> (كان 106)
• أرز بسمتى ذهبى 1 ك: <b>93 جنيه</b>
🏪 البائع: أمازون ✅ · 📦 الشحن من أمازون

#عروض_أمازون

⏱️ السعر وقت النشر وممكن يتغير في أي لحظة

📢 اشترك في «صيّاد العروض» عشان توصلك أقوى العروض أول بأول"""

PRODUCTS = [
    ("🛒 أرز بسمتي فاخر من نهرين 500 جم · 67 جنيه", "B08WJJK24H"),
    ("🛒 امتنان ارز بني 750 جم كيس · 75 جنيه", "B08WJL5379"),
    ("🛒 أرز بسمتى ذهبى 1 ك · 93 جنيه", "B0B5RVQM6G"),
]


def buttons():
    share = (
        "https://t.me/share/url?url=https://t.me/Offerhunter2026&text="
        + urllib.parse.quote("أقوى عروض أمازون مصر 🔥")
    )
    rows = [[{"text": label, "url": f"https://www.amazon.eg/dp/{asin}?tag={TAG}"}]
            for label, asin in PRODUCTS]
    rows.append([{"text": "📤 شارك القناة مع صحابك", "url": share}])
    return {"inline_keyboard": rows}


def main():
    s = json.loads((BASE / "scanner_config.json").read_text(encoding="utf-8")).get("settings", {})
    print(f"[fix] building the bundle from {KEY}")

    scanner.build_bundle(KEY, s)
    bundle = scanner.BUNDLES.get("+".join(sorted(KEY.split("+"))))
    if not bundle:
        print("[fix] ABORT: the bundle did not build (no usable members)")
        sys.exit(1)

    items = bundle["items"]
    prices = [round(it["price"]) for it in items]
    save = round(bundle.get("save") or 0)
    print(f"[fix] fresh prices {prices} save {save} | "
          + " / ".join(f"{it['asin']} {it['price']:g} (list {it['list_price'] or 0:g})"
                       for it in items))
    if len(items) != 3 or prices != EXPECT_PRICES or save != EXPECT_SAVE:
        print(f"[fix] ABORT: card would disagree with the live caption "
              f"(want {EXPECT_PRICES} save {EXPECT_SAVE}). Nothing changed.")
        sys.exit(1)

    card = scanner.make_bundle_card(bundle, items[0]["price"], s.get("channel_handle", ""), s)
    print(f"[fix] card rendered: {len(card) // 1024} KB")

    media = {"type": "photo", "media": "attach://card.jpg",
             "caption": CAPTION, "parse_mode": "HTML"}
    data = {
        "chat_id": CHAT,
        "message_id": str(MSG),
        "media": json.dumps(media, ensure_ascii=False),
        "reply_markup": json.dumps(buttons(), ensure_ascii=False),
    }
    files = {"card.jpg": ("card.jpg", card, "image/jpeg")}
    r = requests.post(f"https://api.telegram.org/bot{TOKEN}/editMessageMedia",
                      data=data, files=files, timeout=90)
    print("editMessageMedia:", r.status_code, r.text[:400])
    if not r.ok:
        sys.exit(1)


if __name__ == "__main__":
    main()
