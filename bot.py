import asyncio
import html
import logging
import os
import re
import xml.etree.ElementTree as ET
from html.parser import HTMLParser

from aiohttp import ClientSession, ClientTimeout, web
from apscheduler.schedulers.asyncio import AsyncIOScheduler
from telegram import Bot
from telegram.constants import ParseMode

# تنظیم لاگ‌ها
logging.basicConfig(level=logging.INFO, format="%(asctime)s - %(levelname)s - %(message)s")
logger = logging.getLogger(__name__)

# متغیرهای محیطی
BOT_TOKEN = os.getenv("BOT_TOKEN", "").strip()
CHANNEL_ID = os.getenv("CHANNEL_ID", "").strip()
PORT = int(os.getenv("PORT", "10000"))

last_sent_news_id = None

class TextOnlyParser(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.parts = []
    def handle_data(self, data):
        self.parts.append(data)

def clean_news_text(raw_text: str) -> str:
    parser = TextOnlyParser()
    parser.feed(html.unescape(raw_text or ""))
    text = " ".join(parser.parts)
    text = re.sub(r"https?://\S+", "", text)
    text = re.sub(r"\s+", " ", text).strip()
    return text

async def get_json(url: str, params=None, headers=None):
    timeout = ClientTimeout(total=15)
    req_headers = {"User-Agent": "Mozilla/5.0"}
    if headers:
        req_headers.update(headers)
    async with ClientSession(timeout=timeout, headers=req_headers) as session:
        async with session.get(url, params=params) as response:
            if response.status == 200:
                return await response.json(content_type=None)
            return None

async def get_market_data():
    market_info = {}
    
    # 1. دریافت قیمت بیت‌کوین و اتریوم (Binance)
    try:
        binance_data = await get_json("https://data-api.binance.vision/api/v3/ticker/24hr", 
                                      params={"symbols": '["BTCUSDT","ETHUSDT"]'})
        if binance_data:
            for item in binance_data:
                market_info[item["symbol"]] = {
                    "price": float(item["lastPrice"]),
                    "change": float(item["priceChangePercent"]),
                    "high": float(item["highPrice"]), "low": float(item["lowPrice"])
                }
    except Exception as e: 
        logger.warning(f"خطا در دریافت بایننس: {e}")

    # 2. دریافت قیمت طلا و سکه از ارزدیجیتال (ArzDigital API)
    try:
        arz_url = "https://api.arzdigital.com/v1/prices"
        arz_params = {"slugs": "emami-gold,azadi-gold-half"}
        # هدر اختیاری اگر نیاز به امنیت یا کلید خاصی داشته باشد (می‌توانید خالی بگذارید)
        arz_data = await get_json(arz_url, params=arz_params)
        
        if arz_data:
            # بررسی ساختارهای مختلف احتمالی پاسخ JSON
            items_list = []
            if isinstance(arz_data, list):
                items_list = arz_data
            elif isinstance(arz_data, dict):
                items_list = arz_data.get("data", arz_data.get("prices", []))
                if not items_list and "slug" in arz_data:
                    items_list = [arz_data]

            for item in items_list:
                slug = item.get("slug")
                price = item.get("price")
                if slug and price is not None:
                    try:
                        market_info[slug] = {"price": float(price)}
                    except ValueError:
                        pass
    except Exception as e: 
        logger.warning(f"خطا در دریافت قیمت از ارزدیجیتال: {e}")

    # 3. شاخص ترس و طمع
    try:
        fng = await get_json("https://api.alternative.me/fng/?limit=1")
        if fng and "data" in fng:
            market_info["fear_greed"] = fng["data"][0]
    except Exception as e: 
        logger.warning(f"خطا در دریافت شاخص ترس: {e}")

    return market_info

async def fetch_news():
    try:
        async with ClientSession() as session:
            async with session.get("https://cointelegraph.com/rss") as resp:
                if resp.status != 200: return None
                root = ET.fromstring(await resp.text())
                item = next((el for el in root.iter() if el.tag.split('}')[-1] == "item"), None)
                if not item: return None
                
                title = next((el.text for el in item if el.tag.split('}')[-1] == "title"), "")
                desc = next((el.text for el in item if el.tag.split('}')[-1] == "description"), "")
                link = next((el.text for el in item if el.tag.split('}')[-1] == "link"), "")
                guid = next((el.text for el in item if el.tag.split('}')[-1] == "guid"), link)
                
                return {"id": guid, "text": f"📰 <b>{title}</b>\n\n{clean_news_text(desc)[:300]}...", "link": link}
    except Exception as e:
        logger.warning(f"خطا در دریافت فید خبر: {e}")
        return None

async def send_report(bot: Bot):
    global last_sent_news_id
    market = await get_market_data()
    news = await fetch_news()

    msg = "🪙 <b>نبض لحظه‌ای بازار</b>\n\n"
    
    # بیت‌کوین
    if "BTCUSDT" in market:
        b = market["BTCUSDT"]
        icon = "🟢" if b["change"] >= 0 else "🔴"
        msg += f"💵 <b>بیت‌کوین (BTC):</b> <code>${b['price']:,.0f}</code> ({icon} <code>{b['change']}%</code>)\n"
    
    # اتریوم
    if "ETHUSDT" in market:
        e = market["ETHUSDT"]
        icon_e = "🟢" if e["change"] >= 0 else "🔴"
        msg += f"💎 <b>اتریوم (ETH):</b> <code>${e['price']:,.0f}</code> ({icon_e} <code>{e['change']}%</code>)\n"

    # سکه و طلا (ایران) - ارزدیجیتال
    if "emami-gold" in market:
        s = market["emami-gold"]
        msg += f"💰 <b>سکه امامی:</b> <code>{s['price']:,.0f} تومان</code>\n"
    if "azadi-gold-half" in market:
        n = market["azadi-gold-half"]
        msg += f"🌓 <b>نیم سکه:</b> <code>{n['price']:,.0f} تومان</code>\n"

    # ترس و طمع
    if "fear_greed" in market:
        fg = market["fear_greed"]
        msg += f"\n⚡ <b>ترس و طمع:</b> <code>{fg['value']}/100</code> ({fg['value_classification']})\n"

    msg += "━━━━━━━━━━━━━━\n"

    # بخش خبر
    if news and news["id"] != last_sent_news_id:
        msg += f"{news['text']}\n"
        if news["link"]: 
            msg += f'🔗 <a href="{news["link"]}">Read full article</a>\n'
        last_sent_news_id = news["id"]
    else:
        msg += "📰 <i>خبر جدیدی نیست؛ بازار به‌روز شد.</i>\n"

    msg += "\n⏰ <i>به‌روزرسانی هر ۳۰ دقیقه</i>"

    try:
        await bot.send_message(chat_id=CHANNEL_ID, text=msg, parse_mode=ParseMode.HTML, disable_web_page_preview=True)
        logger.info("گزارش با موفقیت به کانال ارسال شد.")
    except Exception as e: 
        logger.error(f"ارسال تلگرام ناموفق: {e}")

async def main():
    app = web.Application()
    app.router.add_get("/", lambda r: web.Response(text="Bot is running and healthy!"))
    runner = web.AppRunner(app)
    await runner.setup()
    site = web.TCPSite(runner, "0.0.0.0", PORT)
    await site.start()
    logger.info(f"وب‌سرور روی پورت {PORT} روشن شد.")

    async with Bot(token=BOT_TOKEN) as bot:
        await send_report(bot)
        sched = AsyncIOScheduler()
        sched.add_job(send_report, "interval", minutes=30, args=[bot])
        sched.start()
        await asyncio.Event().wait()

if __name__ == "__main__":
    asyncio.run(main())
