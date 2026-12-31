import re
import html as html_lib
import xml.etree.ElementTree as ET
import os
import asyncio
import logging
import html
import requests
from bs4 import BeautifulSoup
from aiohttp import web
from telegram import Bot
from telegram.constants import ParseMode
from apscheduler.schedulers.asyncio import AsyncIOScheduler
from deep_translator import GoogleTranslator

# تنظیمات لاگ
logging.basicConfig(level=logging.INFO, format="%(asctime)s - %(levelname)s - %(message)s")

BOT_TOKEN = (os.getenv("BOT_TOKEN") or "").strip()
CHANNEL_ID = (os.getenv("CHANNEL_ID") or "").strip()
PORT = int(os.getenv("PORT", 8080))

bot = Bot(token=BOT_TOKEN)
translator = GoogleTranslator(source='en', target='fa')

def translate_to_fa(text: str) -> str:
    """ترجمه متن به فارسی با مدیریت خطا"""
    if not text:
        return ""
    try:
        # پاکسازی و ارسال بخش اصلی متن
        clean_text = text.strip()[:250]
        res = translator.translate(clean_text)
        return res if res else text
    except Exception as e:
        logging.warning(f"Translation warning: {e}")
        return text

seen_news_titles = set()

async def send_crypto_prices():
    """ارسال قیمت ۵ رمزارز برتر بازار"""
    try:
        symbols = [
            ("BTCUSDT", "بیت‌کوین", "BTC"),
            ("ETHUSDT", "اتریوم", "ETH"),
            ("BNBUSDT", "بایننس کوین", "BNB"),
            ("SOLUSDT", "سولانا", "SOL"),
            ("XRPUSDT", "ریپل", "XRP")
        ]
        
        headers = {"User-Agent": "Mozilla/5.0"}
        msg = "📊 <b>قیمت لحظه‌ای ۵ رمزارز برتر بازار</b>\n\n"
        
        for idx, (sym, name, ticker) in enumerate(symbols, 1):
            url = f"https://api.binance.com/api/v3/ticker/24hr?symbol={sym}"
            res = requests.get(url, headers=headers, timeout=10)
            if res.status_code == 200:
                data = res.json()
                price = float(data.get("lastPrice", 0))
                change_24h = float(data.get("priceChangePercent", 0))
                icon = "🟢" if change_24h >= 0 else "🔴"
                sign = "+" if change_24h >= 0 else ""
                
                msg += f"<b>{idx}. {name} ({ticker})</b>\n"
                msg += f"   💵 قیمت: <code>${price:,.2f}</code>\n"
                msg += f"   📈 تغییر ۲۴ ساعته: {icon} <code>{sign}{change_24h:.2f}%</code>\n\n"
            await asyncio.sleep(0.3)

        msg += "⏰ <i>بروزرسانی خودکار هر ۱ ساعت</i>\n"
        msg += f"🆔 {html.escape(CHANNEL_ID)}"

        await bot.send_message(chat_id=CHANNEL_ID, text=msg, parse_mode=ParseMode.HTML)
        logging.info("Prices sent successfully to channel.")

    except Exception as e:
        logging.error(f"Failed to send prices: {e}")

async def send_crypto_news():
    """ارسال خلاصه فارسی ۵ خبر مهم بدون لینک"""
    global seen_news_titles
    try:
        feed_url = "https://cointelegraph.com/rss"
        headers = {"User-Agent": "Mozilla/5.0"}
        response = requests.get(feed_url, headers=headers, timeout=12)
        
        if response.status_code != 200:
            logging.error(f"Error fetching news RSS: {response.status_code}")
            return

        soup = BeautifulSoup(response.content, "html.parser")
        items = soup.find_all("item")

        new_items = []
        for item in items:
            title_tag = item.find("title")
            title_en = title_tag.get_text().strip() if title_tag else ""
            
            if title_en and title_en not in seen_news_titles:
                desc_tag = item.find("description")
                desc_en = ""
                if desc_tag:
                    desc_soup = BeautifulSoup(desc_tag.get_text(), "html.parser")
                    desc_en = desc_soup.get_text().strip()
                
                new_items.append((title_en, desc_en))
                seen_news_titles.add(title_en)
                if len(new_items) == 5:
                    break

        if not new_items:
            logging.info("No new news found.")
            return

        msg = "📰 <b>۵ خبر مهم بازار کریپتو (خلاصه فارسی)</b>\n\n"
        
        for idx, (title_en, desc_en) in enumerate(new_items, 1):
            title_fa = translate_to_fa(title_en)
            await asyncio.sleep(1)  # وقفه جهت جلوگیری از بلاک شدن توسط گوگل
            
            desc_fa = translate_to_fa(desc_en[:180]) if desc_en else ""
            await asyncio.sleep(1)

            clean_title = html.escape(title_fa)
            clean_desc = html.escape(desc_fa)

            msg += f"🔹 <b>{idx}. {clean_title}</b>\n"
            if clean_desc:
                msg += f"▫️ {clean_desc}\n"
            msg += "\n" + "—"*15 + "\n\n"

        msg += f"🆔 {html.escape(CHANNEL_ID)}"

        await bot.send_message(chat_id=CHANNEL_ID, text=msg, parse_mode=ParseMode.HTML)
        logging.info("News sent successfully to channel.")

    except Exception as e:
        logging.error(f"Failed to send news: {e}")

# وب‌سرور سبک برای تأیید پورت رندر
async def health_check(request):
    return web.Response(text="Bot is running!")

async def start_web_server():
    app = web.Application()
    app.router.add_get("/", health_check)
    runner = web.AppRunner(app)
    await runner.setup()
    site = web.TCPSite(runner, "0.0.0.0", PORT)
    await site.start()
    logging.info(f"Web server active on port {PORT}")

async def main():
    await start_web_server()

    # ارسال اولیه فوراً پس از استارت
    await send_crypto_prices()
    await send_crypto_news()

    # زمان‌بندی منظم هر ۱ ساعت
    scheduler = AsyncIOScheduler()
    scheduler.add_job(send_crypto_prices, 'interval', hours=1)
    scheduler.add_job(send_crypto_news, 'interval', hours=1)
    scheduler.start()
    logging.info("Scheduler running.")

    while True:
        await asyncio.sleep(3600)

if __name__ == "__main__":
    asyncio.run(main())
