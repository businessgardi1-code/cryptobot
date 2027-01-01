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
ARZDIGITAL_API_KEY = os.getenv("ARZDIGITAL_API_KEY", "").strip()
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
                try:
                    return await response.json(content_type=None)
                except Exception as e:
                    logger.error(f"JSON Parse Error for {url}: {e}")
            else:
                logger.warning(f"Error {response.status} for {url}")
            return None

async def get_market_data():
    market_info = {}
    
    # 1. دریافت قیمت بیت‌کوین و اتریوم (Binance)
    try:
        binance_data = await get_json("https://data-api.binance.vision/api/v3/ticker/24hr", 
                                      params={"symbols": '["BTCUSDT","ETHUSDT"]'})
        if binance_data and isinstance(binance_data, list):
            for item in binance_data:
                market_info[item["symbol"]] = {
                    "price": float(item["lastPrice"]),
                    "change": float(item["priceChangePercent"])
                }
    except Exception as e: 
        logger.warning(f"Binance Fetch Error: {e}")

    # 2. دریافت قیمت از ارزدیجیتال (بر اساس مستندات رسمی: data دیکشنری از اسلاگ‌هاست)
    if ARZDIGITAL_API_KEY:
        try:
            url = "https://api.arzdigital.com/v1/prices"
            params = {"slugs": "emami-gold,azadi-gold-half,united-states-dollar"}
            headers = {"X-API-Key": ARZDIGITAL_API_KEY}
            
            res = await get_json(url, params=params, headers=headers)
            
            if res and res.get("status") == "success":
                data_dict = res.get("data", {})
                if isinstance(data_dict, dict):
                    for slug, info in data_dict.items():
                        if isinstance(info, dict):
                            price_toman = info.get("price_irt")
                            change = info.get("change_irt_24h", 0)
                            if price_toman is not None:
                                market_info[slug] = {
                                    "price": float(price_toman),
                                    "change": float(change) if change is not None else 0.0
                                }
            else:
                logger.error(f"ArzDigital API failed response: {res}")
        except Exception as e:
            logger.error(f"ArzDigital Fetch Error: {e}")
    else:
        logger.warning("ARZDIGITAL_API_KEY is not set in Render Environment Variables.")

    # 3. شاخص ترس و طمع
    try:
        fng = await get_json("https://api.alternative.me/fng/?limit=1")
        if fng and "data" in fng:
            market_info["fear_greed"] = fng["data"][0]
    except Exception as e: 
        logger.warning(f"F&G Fetch Error: {e}")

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
        logger.warning(f"News Fetch Error: {e}")
        return None

async def send_report(bot: Bot):
    global last_sent_news_id
    market = await get_market_data()
    news = await fetch_news()

    msg = "🪙 <b>نبض لحظه‌ای بازار</b>\n\n"
    
    # کریپتو
    if "BTCUSDT" in market:
        b = market["BTCUSDT"]
        msg += f"💵 <b>بیت‌کوین (BTC):</b> <code>${b['price']:,.0f}</code> (<code>{b['change']}%</code>)\n"
    
    if "ETHUSDT" in market:
        e = market["ETHUSDT"]
        msg += f"💎 <b>اتریوم (ETH):</b> <code>${e['price']:,.0f}</code> (<code>{e['change']}%</code>)\n"

    # بازار ایران (ارزدیجیتال)
    msg += "\n🇮🇷 <b>بازار طلا و ارز (تومان):</b>\n"
    if "emami-gold" in market:
        s = market["emami-gold"]
        icon_s = "🟢" if s["change"] >= 0 else "🔴"
        msg += f"💰 <b>سکه امامی:</b> <code>{s['price']:,.0f}</code> ({icon_s} <code>{s['change']}%</code>)\n"
    
    if "azadi-gold-half" in market:
        n = market["azadi-gold-half"]
        icon_n = "🟢" if n["change"] >= 0 else "🔴"
        msg += f"🌓 <b>نیم سکه:</b> <code>{n['price']:,.0f}</code> ({icon_n} <code>{n['change']}%</code>)\n"

    if "united-states-dollar" in market:
        d = market["united-states-dollar"]
        icon_d = "🟢" if d["change"] >= 0 else "🔴"
        msg += f"💵 <b>دلار آزاد:</b> <code>{d['price']:,.0f}</code> ({icon_d} <code>{d['change']}%</code>)\n"

    # ترس و طمع
    if "fear_greed" in market:
        fg = market["fear_greed"]
        msg += f"\n⚡ <b>ترس و طمع:</b> <code>{fg['value']}/100</code> ({fg['value_classification']})\n"

    msg += "━━━━━━━━━━━━━━\n"

    # اخبار
    if news and news["id"] != last_sent_news_id:
        msg += f"{news['text']}\n"
        if news["link"]: msg += f'🔗 <a href="{news["link"]}">ادامه مطلب...</a>\n'
        last_sent_news_id = news["id"]
    else:
        msg += "📰 <i>گزارش بازار به‌روزرسانی شد.</i>\n"

    msg += "\n⏰ <i>به‌روزرسانی خودکار هر ۳۰ دقیقه</i>"

    try:
        await bot.send_message(chat_id=CHANNEL_ID, text=msg, parse_mode=ParseMode.HTML, disable_web_page_preview=True)
        logger.info("Report sent successfully.")
    except Exception as e: 
        logger.error(f"Telegram Send Error: {e}")

async def main():
    app = web.Application()
    app.router.add_get("/", lambda r: web.Response(text="Bot is Live!"))
    runner = web.AppRunner(app)
    await runner.setup()
    site = web.TCPSite(runner, "0.0.0.0", PORT)
    await site.start()

    async with Bot(token=BOT_TOKEN) as bot:
        await send_report(bot)
        sched = AsyncIOScheduler()
        sched.add_job(send_report, "interval", minutes=30, args=[bot])
        sched.start()
        await asyncio.Event().wait()

if __name__ == "__main__":
    asyncio.run(main())
