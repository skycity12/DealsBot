"""One-off (owner request, Dec 9 2026): rewrite four channel posts, restore their buttons.

Three posts get the category their product actually belongs to; the laptop post
gets the title that no longer breaks mid-word plus its category. Telegram drops
the inline keyboard on a caption edit, so each post gets its buttons put back in
the same run.
"""
import json
import os

import requests

API = f"https://api.telegram.org/bot{os.environ['TELEGRAM_BOT_TOKEN']}"
CHAT = os.environ["TELEGRAM_CHANNEL_ID"]

POSTS = json.loads(r"""[
 {
  "id": 1998,
  "caption": "<b>💰</b> <b>عرض النهاردة</b>\n\n<b>🛍</b> <b>هاند بلندر بلاك ستون HB-2300، قدرة 1500 وات، 220 فولت، ضمان سنتين</b>\n\n<b>✅</b> السعر: <b>1,972 جنيه</b>\n<b>🏪</b> البائع: <b>Black Stone Eg</b> (مش أمازون)\n<b>📦</b> الشحن من أمازون\n\n#عروض_أمازون\n\n<b>⏱️</b> السعر وقت النشر وممكن يتغير في أي لحظة\n\n<b>📢</b> اشترك في «صيّاد العروض» عشان توصلك أقوى العروض أول بأول\n\n#أجهزة_منزلية",
  "buttons": [
   {
    "text": "🛒 اشتري الآن",
    "url": "https://www.amazon.eg/dp/B0HR64NVHH?tag=offershunte0f-21"
   },
   {
    "text": "📤 شارك القناة مع صحابك",
    "url": "https://t.me/share/url?url=https://t.me/OffersHunter2026&text=%D8%A3%D9%82%D9%88%D9%89%20%D8%B9%D8%B1%D9%88%D8%B6%20%D8%A3%D9%85%D8%A7%D8%B2%D9%88%D9%86%20%D9%85%D8%B5%D8%B1%20%F0%9F%94%A5"
   }
  ]
 },
 {
  "id": 2004,
  "caption": "<b>💰</b> <b>عرض حلو</b>\n\n<b>🛍</b> <b>حفاضات أطفال من فاين بيبي، 80 قطعة، مقاس 4 (7-14 كجم)</b>\n\n<b>❌</b> كان: <s>561 جنيه</s>\n<b>✅</b> بقى: <b>450 جنيه</b>\n<b>📉</b> خصم <b>20%</b>  ·  <b>💸</b> وفّرت <b>111 جنيه</b>\n<b>🏪</b> البائع: أمازون <b>✅</b> · <b>📦</b> الشحن من أمازون\n\n#عروض_أمازون\n\n<b>⏱️</b> السعر وقت النشر وممكن يتغير في أي لحظة\n\n<b>📢</b> اشترك في «صيّاد العروض» عشان توصلك أقوى العروض أول بأول\n\n#مستلزمات_اطفال",
  "buttons": [
   {
    "text": "🛒 اشتري الآن",
    "url": "https://www.amazon.eg/dp/B0BH54DRZP?tag=offershunte0f-21"
   },
   {
    "text": "📤 شارك القناة مع صحابك",
    "url": "https://t.me/share/url?url=https://t.me/OffersHunter2026&text=%D8%A3%D9%82%D9%88%D9%89%20%D8%B9%D8%B1%D9%88%D8%B6%20%D8%A3%D9%85%D8%A7%D8%B2%D9%88%D9%86%20%D9%85%D8%B5%D8%B1%20%F0%9F%94%A5"
   }
  ]
 },
 {
  "id": 2007,
  "caption": "<b>💰</b> <b>عرض حلو</b>\n\n<b>🛍</b> <b>مبشرة ومصفاة سلطة 3 في 1 متعددة الوظائف من الستانلس ستيل من ويرباور</b>\n\n<b>❌</b> كان: <s>310 جنيه</s>\n<b>✅</b> بقى: <b>199 جنيه</b>\n<b>📉</b> خصم <b>36%</b>  ·  <b>💸</b> وفّرت <b>111 جنيه</b>\n<b>🏪</b> البائع: <b>Lamar Electric</b> (مش أمازون)\n<b>📦</b> الشحن من أمازون\n<b>⚠️</b> تنبيه: ده مش أمازون اللي بايع القطعة، والسعر القديم من عند البائع وممكن يكون مبالغ فيه\n\n#عروض_أمازون\n\n<b>⏱️</b> السعر وقت النشر وممكن يتغير في أي لحظة\n\n<b>📢</b> اشترك في «صيّاد العروض» عشان توصلك أقوى العروض أول بأول\n\n#أجهزة_منزلية",
  "buttons": [
   {
    "text": "🛒 اشتري الآن",
    "url": "https://www.amazon.eg/dp/B08DJ183VH?tag=offershunte0f-21"
   },
   {
    "text": "📤 شارك القناة مع صحابك",
    "url": "https://t.me/share/url?url=https://t.me/OffersHunter2026&text=%D8%A3%D9%82%D9%88%D9%89%20%D8%B9%D8%B1%D9%88%D8%B6%20%D8%A3%D9%85%D8%A7%D8%B2%D9%88%D9%86%20%D9%85%D8%B5%D8%B1%20%F0%9F%94%A5"
   }
  ]
 },
 {
  "id": 2013,
  "caption": "<b>💰</b> <b>عرض النهاردة</b>\n\n<b>🛍</b> <b>اسس روج ستريكس G16 [G614PH-RV161W] AMD رايزن 9 8940HX /16GB DDR5 /1TB SSD /RTX 5050 8GB DDR7 16 انش/FHD+ ... + [شنطة ظهر روج ]</b>\n\n<b>✅</b> السعر: <b>82,999 جنيه</b>\n<b>🏪</b> البائع: أمازون <b>✅</b> · <b>📦</b> الشحن من أمازون\n\n#عروض_أمازون\n\n<b>⏱️</b> السعر وقت النشر وممكن يتغير في أي لحظة\n\n<b>📢</b> اشترك في «صيّاد العروض» عشان توصلك أقوى العروض أول بأول\n\n#لابتوبات",
  "buttons": [
   {
    "text": "🛒 اشتري الآن",
    "url": "https://www.amazon.eg/dp/B0G42LSRS8?tag=offershunte0f-21"
   },
   {
    "text": "📤 شارك القناة مع صحابك",
    "url": "https://t.me/share/url?url=https://t.me/OffersHunter2026&text=%D8%A3%D9%82%D9%88%D9%89%20%D8%B9%D8%B1%D9%88%D8%B6%20%D8%A3%D9%85%D8%A7%D8%B2%D9%88%D9%86%20%D9%85%D8%B5%D8%B1%20%F0%9F%94%A5"
   }
  ]
 }
]""")

for p in POSTS:
    r = requests.post(f"{API}/editMessageCaption", timeout=30, data={
        "chat_id": CHAT, "message_id": p["id"], "caption": p["caption"], "parse_mode": "HTML"})
    print(f"[caption] {p['id']}: {r.status_code} ok={r.json().get('ok')} {str(r.json().get('description'))[:120]}")
    if p.get("buttons"):
        kb = {"inline_keyboard": [[{"text": b["text"], "url": b["url"]} for b in p["buttons"]]]}
        r2 = requests.post(f"{API}/editMessageReplyMarkup", timeout=30, data={
            "chat_id": CHAT, "message_id": p["id"], "reply_markup": json.dumps(kb, ensure_ascii=False)})
        print(f"[buttons] {p['id']}: {r2.status_code} ok={r2.json().get('ok')} {str(r2.json().get('description'))[:120]}")
