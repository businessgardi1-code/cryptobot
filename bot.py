import os
import time
import logging
import requests
import feedparser
from telegram import Bot
from telegram.constants import ParseMode
import asyncio

# لاگ‌ها
logging.basicConfig(format="%(asctime)s - %(name)s - %(levelname)s - %(message)s", level=logging.INFO)
logger = logging.getLogger(__name__)

# دریافت تنظیمات از متغیرهای محیطی
BOT_TOKEN = os.getenv("BOT_TOKEN")
CHANNEL_ID = os.getenv("CHANNEL_ID", "@bit_hamrah")

if not BOT_TOKEN:
    raise ValueError("توکن ربات تلگرام (BOT_TOKEN) تنظیم نشده است!")

bot = Bot(token=BOT_TOKEN)
sent_news_links = set()

def get_top_5_crypto():
    """دریافت ۵ ارز برتر بر اساس ارزش بازار از کوین‌گکو"""
    url = "https://api.coingecko.com/api/v3/coins/markets"
    params = {
        "vs_currency": "usd",
        "order": "market_cap_desc",
        "per_page": 5,
        "page": 1,
        "sparkline": "false",
        "price_change_percentage": "24h"
    }
    headers = {"User-Agent": "Mozilla/5.0"}
    try:
        response = requests.get(url, params=params, headers=headers, timeout=15)
        if response.status_code == 200:
            return response.json()
    except Exception as e:
        logger.error(f"خطا در دریافت قیمت: {e}")
    return None

def format_price_message(coins):
    msg = "📊 <b>۵ ارز برتر بازار (ارزش بازار)</b>\n"
    msg += f"⏱ به‌روزرسانی: {time.strftime('%H:%M')}\n\n"
    
    for i, coin in enumerate(coins, 1):
        name = coin.get("name", "")
        symbol = coin.get("symbol", "").upper()
        price = coin.get("current_price", 0)
        change_24h = coin.get("price_change_percentage_24h") or 0
        market_cap = coin.get("market_cap", 0)
        
        emoji_change = "🟢" if change_24h >= 0 else "🔴"
        
        msg += f"{i}. <b>{name} ({symbol})</b>\n"
        msg += f"   💰 قیمت: ${price:,.2f}\n"
        msg += f"   {emoji_change} تغییر ۲۴ ساعت: {change_24h:+.2f}%\n"
        msg += f"   📦 مارکت‌کپ: ${market_cap:,.0f}\n\n"
        
    msg += f"🆔 {CHANNEL_ID}"
    return msg

def get_latest_news():
    """دریافت جدیدترین اخبار رمزارز از فیدهای معتبر"""
    feeds = [
        "https://cointelegraph.com/rss",
        "https://www.coindesk.com/arc/outboundfeeds/rss/"
    ]
    news_items = []
    for feed_url in feeds:
        try:
            feed = feedparser.parse(feed_url)
            for entry in feed.entries[:5]:
                link = entry.get("link", "")
                title = entry.get("title", "")
                if link and link not in sent_news_links:
                    news_items.append({"title": title, "link": link})
        except Exception as e:
            logger.error(f"خطا در فید {feed_url}: {e}")
            
    return news_items[:5]

async def send_prices_job():
    coins = get_top_5_crypto()
    if coins:
        text = format_price_message(coins)
        try:
            await bot.send_message(chat_id=CHANNEL_ID, text=text, parse_mode=ParseMode.HTML, disable_web_page_preview=True)
            logger.info("قیمت‌ها با موفقیت در کانال ارسال شد.")
        except Exception as e:
            logger.error(f"خطا در ارسال به کانال: {e}")

async def send_news_job():
    global sent_news_links
    news_list = get_latest_news()
    if not news_list:
        return
        
    msg = "📰 <b>مهم‌ترین اخبار اخیر بازار رمزارز</b>\n\n"
    for i, item in enumerate(news_list, 1):
        msg += f"{i}. <a href='{item['link']}'>{item['title']}</a>\n\n"
        sent_news_links.add(item['link'])
        
    msg += f"🆔 {CHANNEL_ID}"
    
    # محدود نگه‌داشتن حافظه کش لینک‌ها
    if len(sent_news_links) > 200:
        sent_news_links = set(list(sent_news_links)[-100:])
        
    try:
        await bot.send_message(chat_id=CHANNEL_ID, text=msg, parse_mode=ParseMode.HTML, disable_web_page_preview=False)
        logger.info("اخبار با موفقیت در کانال ارسال شد.")
    except Exception as e:
        logger.error(f"خطا در ارسال خبرها: {e}")

async def main():
    logger.info("ربات شروع به کار کرد...")
    # یک بار در ابتدا ارسال کن
    await send_prices_job()
    
    last_news_time = 0
    price_interval = 5 * 60      # هر ۵ دقیقه
    news_interval = 60 * 60      # هر یک ساعت

    while True:
        try:
            await send_prices_job()
            
            # اگر ۱ ساعت گذشته بود اخبار هم بفرست
            now = time.time()
            if now - last_news_time >= news_interval:
                await send_news_job()
                last_news_time = now
                
        except Exception as e:
            logger.error(f"خطای کلی در حلقه اصلی: {e}")
            
        await asyncio.sleep(price_interval)

if __name__ == "__main__":
    asyncio.run(main())
