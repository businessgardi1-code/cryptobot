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

# مقادیر از بخش Environment در رندر خوانده می‌شوند
BOT_TOKEN = (os.getenv("BOT_TOKEN") or "").strip()
CHANNEL_ID = (os.getenv("CHANNEL_ID") or "").strip()
PORT = intsecret-757702ff"PORT", "10000"))

last_sent_news_id = None


class TextOnlyParser(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.parts = []

    def handle_data(self, data):
        self.parts.append(data)


def clean_news_text(raw_text: str) -> str:
    """پاکسازی تگ‌های HTML و فاصله‌های اضافه"""
    parser = TextOnlyParser()
    parser.feed(html.unescape(raw_text or ""))
    text = " ".join(parser.parts)
    text = re.sub(r"https?://\S+", "", text)
    return re.sub(r"\s+", " ", text).strip()


async def get_json(url: str, params=None):
    """دریافت داده‌های JSON با هندلینگ خطا"""
    timeout = ClientTimeout(total=20)
    headers = {"User-Agent": "CryptoReporter/1.0"}
    async with ClientSession(timeout=timeout, headers=headers) as session:
        async with session.get(url, params=params) as response:
            if response.status != 200:
                body = await response.text()
                raise RuntimeError(f"HTTP {response.status} from {url}: {body[:150]}")
            return await response.json(content_type=None)


async def get_text(url: str):
    """دریافت محتوای فید RSS"""
    timeout = ClientTimeout(total=20)
    headers = {"User-Agent": "Mozilla/5.0 CryptoReporter/1.0"}
    async with ClientSession(timeout=timeout, headers=headers) as session:
        async with session.get(url) as response:
            if response.status != 200:
                body = await response.text()
                raise RuntimeError(f"HTTP {response.status} from RSS: {body[:150]}")
            return await response.text()


async def get_btc_price_binance():
    """دریافت لحظه‌ای قیمت بیت‌کوین از بایننس بدون نیاز به کلید API"""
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
    """ترجمه متن به فارسی در ترد پس‌زمینه"""
    def _translate():
        translator = GoogleTranslator(source="auto", target="fa")
        return translator.translate(text)

    return await asyncio.to_thread(_translate)


async def fetch_latest_news():
    """دریافت آخرین خبر کوین‌تلگراف همراه با متن اصلی و ترجمه فارسی"""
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

    # متن اصلی انگلیسی
    original_text = f"Title: {title}"
    if description:
        original_text += f"\nSummary: {description}"

    # تلاش برای ترجمه فارسی
    try:
        translated_text = await translate_to_persian(original_text[:500])
        if not translated_text:
            raise RuntimeError("Empty response from translator")
    except Exception as e:
        logger.warning(f"Translation failed: {e}")
        translated_text = "ترجمه فارسی این خبر موقتاً در دسترس نیست."

    return {
        "id": news_id,
        "original": original_text,
        "translated": translated_text.strip()
    }


async def send_combined_report(bot: Bot):
    """ارسال پست شامل قیمت بیت‌کوین، خبر انگلیسی و ترجمه فارسی"""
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

        # ۳. ساخت قالب پیام
        message = (
            "🪙 <b>وضعیت لحظه‌ای بیت‌کوین (BTC)</b>\n\n"
            f"💵 قیمت: <code>${btc_price:,.2f}</code>\n"
            f"📈 تغییرات ۲۴ ساعته: {icon} <code>{sign}{btc_change:.2f}%</code>\n"
            "──────────────────\n"
        )

        if news_info:
            original = html.escape(news_info["original"])
            translated = html.escape(news_info["translated"])

            message += (
                "📰 <b>آخرین خبر منتخب (English):</b>\n"
                f"<blockquote>{original}</blockquote>\n\n"
                "🇮🇷 <b>ترجمه فارسی:</b>\n"
                f"<blockquote>{translated}</blockquote>\n\n"
            )
            last_sent_news_id = news_info["id"]
        else:
            message += "📰 <i>خبر تازه‌ای در این نوبت دریافت نشد.</i>\n\n"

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
    """پاسخ ساده برای پورت وب‌سرویس رندر"""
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
            # ارسال آنی یک پیام بلافاصله پس از دیپلوی و بالا آمدن
            await send_combined_report(bot)

            # زمان‌بندی منظم هر ۳۰ دقیقه یک‌بار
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
