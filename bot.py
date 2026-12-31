import asyncio
import html
import logging
import os
import re
import xml.etree.ElementTree as ET
from html.parser import HTMLParser

from aiohttp import ClientSession, ClientTimeout, web
from apscheduler.schedulers.asyncio import AsyncIOScheduler
from deep_translator import GoogleTranslator
from telegram import Bot
from telegram.constants import ParseMode

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s - %(levelname)s - %(message)s"
)
logger = logging.getLogger(__name__)

# متغیرها از بخش Environment سایت Render خوانده می‌شوند
BOT_TOKEN = (os.getenv("BOT_TOKEN") or "").strip()
CHANNEL_ID = (os.getenv("CHANNEL_ID") or "").strip()
PORT = int(os.getenv("PORT", "10000"))

last_sent_news_id = None


class TextOnlyParser(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.parts = []

    def handle_data(self, data):
        self.parts.append(data)


def clean_news_text(raw_text: str) -> str:
    """پاکسازی تگ‌های HTML و فاصله‌های اضافی"""
    parser = TextOnlyParser()
    parser.feed(html.unescape(raw_text or ""))
    text = " ".join(parser.parts)
    text = re.sub(r"https?://\S+", "", text)
    return re.sub(r"\s+", " ", text).strip()


async def get_json(url: str, params=None):
    """دریافت داده‌های JSON با تایم‌اوت مناسب"""
    timeout = ClientTimeout(total=20)
    headers = {"User-Agent": "CryptoReporter/1.0"}
    async with ClientSession(timeout=timeout, headers=headers) as session:
        async with session.get(url, params=params) as response:
            if response.status != 200:
                body = await response.text()
                raise RuntimeError(f"HTTP {response.status} from {url}: {body[:150]}")
            return await response.json(content_type=None)


async def get_text(url: str):
    """دریافت محتوای RSS"""
    timeout = ClientTimeout(total=20)
    headers = {"User-Agent": "Mozilla/5.0 CryptoReporter/1.0"}
    async with ClientSession(timeout=timeout, headers=headers) as session:
        async with session.get(url) as response:
            if response.status != 200:
                body = await response.text()
                raise RuntimeError(f"HTTP {response.status} from RSS: {body[:150]}")
            return await response.text()


async def get_btc_price_binance():
    """دریافت بدون دردسر و بدون نیاز به API Key قیمت بیت‌کوین از بایننس"""
    data = await get_json(
        "https://data-api.binance.vision/api/v3/ticker/24hr",
        params={"symbol": "BTCUSDT"}
    )
    price = float(data.get("lastPrice", 0))
    change = float(data.get("priceChangePercent", 0))
    return price, change


def local_tag(tag: str) -> str:
    return tag.split("}")[-1].lower()


def get_child_text(parent, wanted_name: str) -> str:
    for child in parent:
        if local_tag(child.tag) == wanted_name:
            return "".join(child.itertext()).strip()
    return ""


async def translate_to_persian(text: str) -> str:
    """ترجمه متن در ترد جداگانه جهت جلوگیری از بلاک شدن بات"""
    def _translate():
        translator = GoogleTranslator(source="auto", target="fa")
        return translator.translate(text)

    return await asyncio.to_thread(_translate)


async def fetch_latest_news():
    """دریافت آخرین خبر از فید RSS کوین‌تلگراف"""
    global last_sent_news_id

    rss_text = await get_text("https://cointelegraph.com/rss")
    root = ET.fromstring(rss_text)

    item = None
    for element in root.iter():
        if local_tag(element.tag) == "item":
            item = element
            break

    if item is None:
        return None

    title = clean_news_text(get_child_text(item, "title"))
    description = clean_news_text(get_child_text(item, "description"))[:220]
    guid = get_child_text(item, "guid")
    link = get_child_text(item, "link")

    news_id = guid or link or title
    if not title or not news_id:
        return None

    is_new = (news_id != last_sent_news_id)

    # ترجمه یک‌مرحله‌ای عنوان و خلاصه
    to_translate = f"عنوان: {title}"
    if description:
        to_translate += f"\nخلاصه: {description}"

    try:
        translated = await translate_to_persian(to_translate[:500])
    except Exception as e:
        logger.warning(f"Translation failed: {e}")
        translated = f"عنوان: {title}\nخلاصه: {description}"

    return {
        "id": news_id,
        "is_new": is_new,
        "text": translated.strip()
    }


async def send_combined_report(bot: Bot):
    """ارسال قیمت بیت‌کوین و خبر در قالب یک پیام جامع هر نیم ساعت"""
    global last_sent_news_id

    try:
        if not CHANNEL_ID:
            logger.error("CHANNEL_ID is empty!")
            return

        # ۱. دریافت قیمت بیت‌کوین
        btc_price, btc_change = await get_btc_price_binance()
        icon = "🟢" if btc_change >= 0 else "🔴"
        sign = "+" if btc_change >= 0 else ""

        # ۲. دریافت خبر
        news_info = None
        try:
            news_info = await fetch_latest_news()
        except Exception as e:
            logger.warning(f"Failed to fetch news: {e}")

        # ۳. ساخت متن پیام
        message = (
            "🪙 <b>وضعیت لحظه‌ای بیت‌کوین (BTC)</b>\n\n"
            f"💵 قیمت: <code>${btc_price:,.2f}</code>\n"
            f"📈 تغییرات ۲۴ ساعته: {icon} <code>{sign}{btc_change:.2f}%</code>\n"
            "───────────────\n"
        )

        if news_info and news_info.get("text"):
            message += (
                "📰 <b>آخرین خبر منتخب:</b>\n"
                f"{html.escape(news_info['text'])}\n\n"
            )
            # ذخیره شناسه آخرین خبر ارسال‌شده
            last_sent_news_id = news_info["id"]
        else:
            message += "📰 <i>خبر جدیدی در این لحظه یافت نشد.</i>\n\n"

        message += "⏰ <i>به‌روزرسانی خودکار هر ۳۰ دقیقه</i>"

        # ارسال به کانال تلگرام
        await bot.send_message(
            chat_id=CHANNEL_ID,
            text=message,
            parse_mode=ParseMode.HTML
        )
        logger.info("Combined report sent successfully.")

    except Exception:
        logger.exception("Error sending combined report.")


async def health_check(request):
    """پاسخ به پورت رندر جهت زنده نگه داشتن وب‌سرویس"""
    return web.Response(text="Bot is running OK.")


async def start_web_server():
    app = web.Application()
    app.router.add_get("/", health_check)
    runner = web.AppRunner(app)
    await runner.setup()
    site = web.TCPSite(runner, "0.0.0.0", PORT)
    await site.start()
    logger.info(f"Web server started on port {PORT}")
    return runner


async def main():
    runner = await start_web_server()
    scheduler = None

    try:
        if not BOT_TOKEN or not CHANNEL_ID:
            raise RuntimeError("BOT_TOKEN or CHANNEL_ID is not configured in Render Environment.")

        async with Bot(token=BOT_TOKEN) as bot:
            # ارسال یک بار بلافاصله پس از اجرا شدن
            await send_combined_report(bot)

            # تنظیم زمان‌بندی: اجرا هر ۳۰ دقیقه یک‌بار
            scheduler = AsyncIOScheduler()
            scheduler.add_job(
                send_combined_report,
                "interval",
                args=[bot],
                minutes=30,
                id="crypto_combined_job",
                max_instances=1,
                coalesce=True,
                misfire_grace_time=300
            )
            scheduler.start()
            logger.info("Scheduler started successfully for every 30 minutes.")

            await asyncio.Event().wait()

    finally:
        if scheduler and scheduler.running:
            scheduler.shutdown(wait=False)
        await runner.cleanup()


if __name__ == "__main__":
    asyncio.run(main())
