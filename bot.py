import os
import asyncio
import logging
import requests
from bs4 import BeautifulSoup
from aiohttp import web
from telegram import Bot
from telegram.constants import ParseMode
from apscheduler.schedulers.asyncio import AsyncIOScheduler
from deep_translator import GoogleTranslator

# تنظیمات لاگ
logging.basicConfig(level=logging.INFO, format="%(asctime)s - %(levelname)s - %(message)s")

BOT_TOKEN = os.getenv("BOT_TOKEN")
CHANNEL_ID = os.getenv("CHANNEL_ID")
PORT = int(os.getenv("PORT", 8080))

bot = Bot(token=BOT_TOKEN)
translator = GoogleTranslator(source='auto', target='fa')

def translate_to_fa(text: str) -> str:
    """ترجمه متن به فارسی"""
    if not text:
        return ""
    try:
        return translator.translate(text[:400])
    except Exception as e:
        logging.warning(f"Translation error: {e}")
        return text

seen_news_titles = set()

async def send_crypto_prices():
    """ارسال قیمت ۵ رمز ارز برتر بازار (ساعتی)"""
    try:
        # استفاده از API پایدار بایننس برای جلوگیری از خطای 429
        symbols = [
            ("BTCUSDT", "بیت‌کوین", "BTC"),
            ("ETHUSDT", "اتریوم", "ETH"),
            ("BNBUSDT", "بایننس کوین", "BNB"),
            ("SOLUSDT", "سولانا", "SOL"),
            ("XRPUSDT", "ریپل", "XRP")
        ]
        
        headers = {"User-Agent": "Mozilla/5.0"}
        msg = "📊 **قیمت لحظه‌ای ۵ رمزارز برتر بازار**\n\n"
        
        for idx, (sym, name, ticker) in enumerate(symbols, 1):
            url = f"https://api.binance.com/api/v3/ticker/24hr?symbol={sym}"
            res = requests.get(url, headers=headers, timeout=10)
            if res.status_code == 200:
                data = res.json()
                price = float(data.get("lastPrice", 0))
                change_24h = float(data.get("priceChangePercent", 0))
                icon = "🟢" if change_24h >= 0 else "🔴"
                sign = "+" if change_24h >= 0 else ""
                
                msg += f"{idx}. **{name} ({ticker})**\n"
                msg += f"   💵 قیمت: `${price:,.2f}`\n"
                msg += f"   📈 تغییر ۲۴ ساعته: {icon} `{sign}{change_24h:.2f}%`\n\n"
            await asyncio.sleep(0.3)

        msg += "⏰ _بروزرسانی خودکار هر ۱ ساعت_\n"
        msg += f"🆔 {CHANNEL_ID}"

        await bot.send_message(chat_id=CHANNEL_ID, text=msg, parse_mode=ParseMode.MARKDOWN)
        logging.info("Prices sent successfully.")

    except Exception as e:
        logging.error(f"Failed to send prices: {e}")

async def send_crypto_news():
    """ارسال خلاصه فارسی ۵ خبر مهم بدون لینک (ساعتی)"""
    global seen_news_titles
    try:
        feed_url = "https://cointelegraph.com/rss"
        headers = {"User-Agent": "Mozilla/5.0"}
        response = requests.get(feed_url, headers=headers, timeout=12)
        
        if response.status_code != 200:
            logging.error(f"Error fetching news RSS: {response.status_code}")
            return

        # استفاده از html.parser پیش‌فرض پایتون به جای xml
        soup = BeautifulSoup(response.content, "html.parser")
        items = soup.find_all("item")

        new_items = []
        for item in items:
            title_tag = item.find("title")
            title_en = title_tag.get_text().strip() if title_tag else ""
            
            if title_en and title_en not in seen_news_titles:
                desc_tag = item.find("description")
                description_en = ""
                if desc_tag:
                    desc_soup = BeautifulSoup(desc_tag.get_text(), "html.parser")
                    description_en = desc_soup.get_text().strip()
                
                new_items.append((title_en, description_en))
                seen_news_titles.add(title_en)
                if len(new_items) == 5:
                    break

        if not new_items:
            logging.info("No new news to broadcast.")
            return

        msg = "📰 **۵ خبر مهم بازار کریپتو (خلاصه فارسی)**\n\n"
        
        for idx, (title_en, desc_en) in enumerate(new_items, 1):
            title_fa = translate_to_fa(title_en)
            desc_fa = translate_to_fa(desc_en) if desc_en else ""
            
            msg += f"🔹 **{idx}. {title_fa}**\n"
            if desc_fa:
                msg += f"▫️ {desc_fa}\n"
            msg += "\n" + "—"*15 + "\n\n"

        msg += f"🆔 {CHANNEL_ID}"

        await bot.send_message(chat_id=CHANNEL_ID, text=msg, parse_mode=ParseMode.MARKDOWN)
        logging.info("News sent successfully.")

    except Exception as e:
        logging.error(f"Failed to send news: {e}")

# وب‌سرور سبک برای تأیید پورت در رندر
async def health_check(request):
    return web.Response(text="Bot is running!")

async def start_web_server():
    app = web.Application()
    app.router.add_get("/", health_check)
    runner = web.AppRunner(app)
    await runner.setup()
    site = web.TCPSite(runner, "0.0.0.0", PORT)
    await site.start()
    logging.info(f"Web server started on port {PORT}")

async def main():
    # ۱. استارت وب‌سرور جهت تایید رندر
    await start_web_server()

    # ۲. زمان‌بندی ارسال‌ها هر ۱ ساعت
    scheduler = AsyncIOScheduler()
    scheduler.add_job(send_crypto_prices, 'interval', hours=1)
    scheduler.add_job(send_crypto_news, 'interval', hours=1)
    scheduler.start()
    logging.info("Scheduler started.")

    # ۳. ارسال اولین پیام‌ها بلافاصله پس از اجرا
    await send_crypto_prices()
    await send_crypto_news()

    # فعال نگه داشتن دائمی برنامه
    while True:
        await asyncio.sleep(3600)

if __name__ == "__main__":
    asyncio.run(main())
