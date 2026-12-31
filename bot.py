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


# تنظیمات گزارش‌گیری
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s - %(levelname)s - %(message)s",
)
logger = logging.getLogger(__name__)


# این مقادیر را در بخش Environment سرویس Render وارد کنید
BOT_TOKEN = (os.getenv("BOT_TOKEN") or "").strip()
CHANNEL_ID = (os.getenv("CHANNEL_ID") or "").strip()

# Render مقدار PORT را خودش تنظیم می‌کند
PORT = int(os.getenv("PORT", "10000"))


class TextOnlyParser(HTMLParser):
    """تبدیل محتوای HTML به متن ساده."""

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.parts = []

    def handle_data(self, data):
        self.parts.append(data)


def clean_news_text(raw_text: str) -> str:
    """پاک‌کردن تگ‌های HTML و فاصله‌های اضافی از متن خبر."""
    parser = TextOnlyParser()
    parser.feed(html.unescape(raw_text or ""))

    text = " ".join(parser.parts)
    text = re.sub(r"https?://\S+", "", text)
    text = re.sub(r"\s+", " ", text)

    return text.strip()


async def get_json(url: str, params=None):
    """دریافت پاسخ JSON از یک نشانی اینترنتی."""
    timeout = ClientTimeout(total=20)
    headers = {"User-Agent": "CryptoReporter/1.0"}

    async with ClientSession(timeout=timeout, headers=headers) as session:
        async with session.get(url, params=params) as response:
            if response.status != 200:
                body = await response.text()
                raise RuntimeError(
                    f"HTTP {response.status} هنگام دریافت داده: {body[:200]}"
                )

            return await response.json(content_type=None)


async def get_text(url: str) -> str:
    """دریافت متن فید RSS."""
    timeout = ClientTimeout(total=20)
    headers = {"User-Agent": "Mozilla/5.0 CryptoReporter/1.0"}

    async with ClientSession(timeout=timeout, headers=headers) as session:
        async with session.get(url) as response:
            if response.status != 200:
                body = await response.text()
                raise RuntimeError(
                    f"HTTP {response.status} هنگام دریافت RSS: {body[:200]}"
                )

            return await response.text()


async def get_btc_price_binance():
    """دریافت قیمت و تغییرات ۲۴ساعته بیت‌کوین از API عمومی بایننس."""
    data = await get_json(
        "https://data-api.binance.vision/api/v3/ticker/24hr",
        params={"symbol": "BTCUSDT"},
    )

    price = float(data["lastPrice"])
    change = float(data["priceChangePercent"])

    return price, change


def local_tag(tag: str) -> str:
    """استخراج نام تگ XML، حتی اگر دارای namespace باشد."""
    return tag.split("}")[-1].lower()


def get_child_text(parent, wanted_name: str) -> str:
    """خواندن متن یک تگ فرزند از RSS."""
    for child in parent:
        if local_tag(child.tag) == wanted_name.lower():
            return "".join(child.itertext()).strip()

    return ""


async def translate_to_persian(text: str) -> str:
    """ترجمهٔ متن به فارسی بدون مسدودکردن حلقهٔ اصلی ربات."""

    def translate():
        translator = GoogleTranslator(source="auto", target="fa")
        return translator.translate(text)

    return await asyncio.to_thread(translate)


async def fetch_latest_news():
    """گرفتن آخرین خبر Cointelegraph و ترجمهٔ آن به فارسی."""
    rss_text = await get_text("https://cointelegraph.com/rss")
    root = ET.fromstring(rss_text)

    item = None
    for element in root.iter():
        if local_tag(element.tag) == "item":
            item = element
            break

    if item is None:
        logger.warning("هیچ خبری در فید RSS پیدا نشد.")
        return None

    title = clean_news_text(get_child_text(item, "title"))
    description = clean_news_text(get_child_text(item, "description"))
    link = get_child_text(item, "link")
    guid = get_child_text(item, "guid")

    if not title:
        logger.warning("عنوان خبر در فید RSS خالی است.")
        return None

    # متن اصلی انگلیسی؛ توضیح خبر برای ترجمه کوتاه نگه داشته می‌شود
    original_text = title
    if description:
        original_text += "\n\n" + description[:350]

    try:
        translated_text = await translate_to_persian(original_text[:700])
        if not translated_text:
            raise RuntimeError("مترجم متن خالی برگرداند.")
    except Exception:
        logger.exception("ترجمهٔ خبر انجام نشد.")
        translated_text = "ترجمهٔ فارسی این خبر فعلاً در دسترس نیست."

    return {
        "id": guid or link or title,
        "title": title,
        "original": original_text,
        "translated": translated_text.strip(),
        "link": link,
    }


async def send_combined_report(bot: Bot):
    """ارسال قیمت بیت‌کوین به‌همراه متن انگلیسی خبر و ترجمهٔ فارسی آن."""
    if not CHANNEL_ID:
        logger.error("متغیر CHANNEL_ID در Render تنظیم نشده است.")
        return

    try:
        btc_price, btc_change = await get_btc_price_binance()

        if btc_change >= 0:
            change_icon = "🟢"
            change_sign = "+"
        else:
            change_icon = "🔴"
            change_sign = ""

        message = (
            "🪙 <b>وضعیت لحظه‌ای بیت‌کوین (BTC)</b>\n\n"
            f"💵 قیمت: <code>${btc_price:,.2f}</code>\n"
            f"📈 تغییرات ۲۴ ساعته: {change_icon} "
            f"<code>{change_sign}{btc_change:.2f}%</code>\n"
            "━━━━━━━━━━━━━━━━━━\n"
        )

        try:
            news = await fetch_latest_news()
        except Exception:
            logger.exception("دریافت خبر از Cointelegraph انجام نشد.")
            news = None

        if news:
            original = html.escape(news["original"])
            translated = html.escape(news["translated"])

            message += (
                "📰 <b>آخرین خبر به زبان اصلی:</b>\n"
                f"<blockquote>{original}</blockquote>\n\n"
                "🇮🇷 <b>ترجمهٔ فارسی:</b>\n"
                f"<blockquote>{translated}</blockquote>\n"
            )

            if news.get("link"):
                safe_link = html.escape(news["link"], quote=True)
                message += f'\n🔗 <a href="{safe_link}">مشاهدهٔ منبع خبر</a>\n'
        else:
            message += "📰 <i>در حال حاضر خبری دریافت نشد.</i>\n"

        message += "\n⏰ <i>به‌روزرسانی خودکار هر ۳۰ دقیقه</i>"

        await bot.send_message(
            chat_id=CHANNEL_ID,
            text=message,
            parse_mode=ParseMode.HTML,
            disable_web_page_preview=True,
        )

        logger.info("گزارش با موفقیت به کانال ارسال شد.")

    except Exception:
        logger.exception("ارسال گزارش با خطا مواجه شد.")


async def health_check(request):
    """نشانی ساده برای پاسخ‌گویی به بررسی سلامت Render."""
    return web.Response(text="Bot is running OK.")


async def start_web_server():
    """راه‌اندازی وب‌سرور سبک برای سرویس Render."""
    app = web.Application()
    app.router.add_get("/", health_check)

    runner = web.AppRunner(app)
    await runner.setup()

    site = web.TCPSite(app_runner=runner, host="0.0.0.0", port=PORT)
    await site.start()

    logger.info("وب‌سرور روی پورت %s اجرا شد.", PORT)
    return runner


async def main():
    runner = await start_web_server()
    scheduler = None

    try:
        if not BOT_TOKEN:
            raise RuntimeError(
                "BOT_TOKEN در بخش Environment سرویس Render تنظیم نشده است."
            )

        if not CHANNEL_ID:
            raise RuntimeError(
                "CHANNEL_ID در بخش Environment سرویس Render تنظیم نشده است."
            )

        async with Bot(token=BOT_TOKEN) as bot:
            # ارسال یک گزارش پس از بالا آمدن ربات
            await send_combined_report(bot)

            # سپس ارسال گزارش هر ۳۰ دقیقه
            scheduler = AsyncIOScheduler()
            scheduler.add_job(
                send_combined_report,
                trigger="interval",
                minutes=30,
                args=[bot],
                id="crypto_combined_report",
                max_instances=1,
                coalesce=True,
                misfire_grace_time=300,
            )
            scheduler.start()

            logger.info("زمان‌بندی ارسال هر ۳۰ دقیقه فعال شد.")
            await asyncio.Event().wait()

    finally:
        if scheduler and scheduler.running:
            scheduler.shutdown(wait=False)

        await runner.cleanup()


if __name__ == "__main__":
    asyncio.run(main())
