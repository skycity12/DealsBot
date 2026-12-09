"""One-off (owner, Dec 9 2026).

Two jobs in one run:
  * delete posts 2014 and 2020, the 3-item bundle builds a later run superseded
    with the complete 4-item bundle (2015 and 2023 stay);
  * on post 2021, replace the offer line with the condition the page actually
    states, an NBE Visa Signature card promotion that needs sign-in, and put the
    post's buttons back because a caption edit drops them.
"""
import json
import os

import requests

API = f"https://api.telegram.org/bot{os.environ['TELEGRAM_BOT_TOKEN']}"
CHAT = os.environ["TELEGRAM_CHANNEL_ID"]

DELETE = [2014, 2020]
POSTS = json.loads(r"""[
 {
  "id": 2021,
  "caption": "<b>🏷️</b> <b>سعر لقطة</b>\n\n<b>🛍</b> <b>شوكولاتة دارك 55% فرعوني من ايفري مومنتس، عبوة 72 × 75 جم</b>\n\n<b>✅</b> السعر: <b>51 جنيه</b>\n<b>💳</b> خصم 20% بكارت NBE Visa Signature — لازم تسجل دخول\n<b>🏪</b> البائع: أمازون <b>✅</b> · <b>📦</b> الشحن من أمازون\n\n#عروض_أمازون\n\n<b>⏱️</b> السعر وقت النشر وممكن يتغير في أي لحظة\n\n<b>📢</b> اشترك في «صيّاد العروض» عشان توصلك أقوى العروض أول بأول\n\n#متنوع",
  "buttons": [
   {
    "text": "🛒 اشتري الآن",
    "url": "https://www.amazon.eg/dp/B0FVXQX7LZ?tag=offershunte0f-21"
   },
   {
    "text": "📤 شارك القناة مع صحابك",
    "url": "https://t.me/share/url?url=https://t.me/OffersHunter2026&text=%D8%A3%D9%82%D9%88%D9%89%20%D8%B9%D8%B1%D9%88%D8%B6%20%D8%A3%D9%85%D8%A7%D8%B2%D9%88%D9%86%20%D9%85%D8%B5%D8%B1%20%F0%9F%94%A5"
   }
  ]
 }
]""")

for pid in DELETE:
    r = requests.post(f"{API}/deleteMessage", timeout=30,
                      data={"chat_id": CHAT, "message_id": pid})
    b = r.json()
    print(f"[delete] {pid}: {r.status_code} ok={b.get('ok')} {str(b.get('description'))[:120]}")

for p in POSTS:
    r = requests.post(f"{API}/editMessageCaption", timeout=30, data={
        "chat_id": CHAT, "message_id": p["id"], "caption": p["caption"], "parse_mode": "HTML"})
    b = r.json()
    print(f"[caption] {p['id']}: {r.status_code} ok={b.get('ok')} {str(b.get('description'))[:120]}")
    if p.get("buttons"):
        kb = {"inline_keyboard": [[{"text": x["text"], "url": x["url"]} for x in p["buttons"]]]}
        r2 = requests.post(f"{API}/editMessageReplyMarkup", timeout=30, data={
            "chat_id": CHAT, "message_id": p["id"],
            "reply_markup": json.dumps(kb, ensure_ascii=False)})
        b2 = r2.json()
        print(f"[buttons] {p['id']}: {r2.status_code} ok={b2.get('ok')} {str(b2.get('description'))[:120]}")
