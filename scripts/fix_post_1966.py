"""One-off: rewrite the rice bundle post (message 1966) to the bundle shape.

Owner asked for the live post to be corrected: the bundle caption and one URL
button per product with our tag. The card image is left as it is.

Run through .github/workflows/fix_post.yml, which supplies TELEGRAM_BOT_TOKEN and
TELEGRAM_CHANNEL_ID. Safe to run twice: editing the same message twice is the same
result.
"""
import json
import os
import sys
import urllib.error
import urllib.parse
import urllib.request

TOKEN = os.environ["TELEGRAM_BOT_TOKEN"]
CHAT = os.environ.get("TELEGRAM_CHANNEL_ID") or os.environ["TELEGRAM_CHAT_ID"]
MSG = 1966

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

TAG = "offershunte0f-21"
PRODUCTS = [
    ("🛒 أرز بسمتي فاخر من نهرين 500 جم · 67 جنيه", "B08WJJK24H"),
    ("🛒 امتنان ارز بني 750 جم كيس · 75 جنيه", "B08WJL5379"),
    ("🛒 أرز بسمتى ذهبى 1 ك · 93 جنيه", "B0B5RVQM6G"),
]


def call(method, payload):
    url = f"https://api.telegram.org/bot{TOKEN}/{method}"
    req = urllib.request.Request(
        url, data=json.dumps(payload).encode(),
        headers={"Content-Type": "application/json"},
    )
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            body = json.loads(r.read().decode())
    except urllib.error.HTTPError as e:
        print(f"{method}: HTTP {e.code} {e.read().decode()[:500]}")
        sys.exit(1)
    print(f"{method}: {'ok' if body.get('ok') else body}")
    return body


share = (
    "https://t.me/share/url?url=https://t.me/Offerhunter2026&text="
    + urllib.parse.quote("أقوى عروض أمازون مصر 🔥")
)
rows = [[{"text": label, "url": f"https://www.amazon.eg/dp/{asin}?tag={TAG}"}]
        for label, asin in PRODUCTS]
rows.append([{"text": "📤 شارك القناة مع صحابك", "url": share}])

print("chat:", CHAT, "| message:", MSG)
call("editMessageCaption", {"chat_id": CHAT, "message_id": MSG,
                            "caption": CAPTION, "parse_mode": "HTML"})
call("editMessageReplyMarkup", {"chat_id": CHAT, "message_id": MSG,
                                "reply_markup": {"inline_keyboard": rows}})
