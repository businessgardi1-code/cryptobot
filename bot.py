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


# تنظیم گزارش خطاها در Render
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s - %(levelname)s - %(message)s",
)
logger = logging.getLogger(__name__)


# این دو متغیر را در Render، بخش Environment، تنظیم کنید
BOT_TOKEN = os.getenv("BOT_TOKEN", "").strip()
CHANNEL_ID = os.getenv("CHANNEL_ID", "").strip()

# Render مقدار PORT را تنظیم می‌کند؛ مقدار پیش‌فرض برای اجرای محلی است
PORT = int(os.getenv("PORT", "10000"))


class TextOnlyParser(HTMLParser):
    """استخراج متن ساده از محتوای HTML."""

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.parts = []

    def handle_data(self, data):
        self.parts.append(data)


def clean_news_text(raw_text: str) -> str:
    """پاک‌کردن HTML و فاصله‌های اضافی از متن خبر."""
    parser = TextOnlyParser()
    parser.feed(html.unescape(raw_text or ""))

    text = " ".join(parser.parts)
    text = re.sub(r"https?://\S+", "", text)
    text = re.sub(r"\s+", " ", text)

    return text.strip()


async def get_json(url: str, params=None):
    """دریافت دادهٔ JSON از اینترنت."""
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
    """دریافت متن فید خبری RSS."""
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


async def get_btc_price():
    """دریافت قیمت و تغییرات ۲۴ ساعتهٔ بیت‌کوین از بایننس."""
    data = await get_json(
        "https://data-api.binance.vision/api/v3/ticker/24hr",
        params={"symbol": "BTCUSDT"},
    )

    price = float(data["lastPrice"])
    change = float(data["priceChangePercent"])

    return price, change


def local_tag(tag: str) -> str:
    """گرفتن نام تگ XML، حتی اگر namespace داشته باشد."""
    return tag.split("}")[-1].lower()


def get_child_text(parent, wanted_name: str) -> str:
    """خواندن متن تگ موردنظر از RSS."""
    for child in parent:
        if local_tag(child.tag) == wanted_name.lower():
            return "".join(child.itertext()).strip()

    return ""


async def translate_to_persian(text: str) -> str:
    """ترجمه به فارسی بدون متوقف‌کردن اجرای ربات."""

    def translate():
        translator = GoogleTranslator(source="auto", target="fa")
        return translator.translate(text)

    return await asyncio.to_thread(translate)


async def fetch_latest_news():
    """دریافت آخرین خبر Cointelegraph و ترجمهٔ آن."""
    rss_text = await get_text("https://cointelegraph.com/rss")
    root = ET.fromstring(rss_text)

    item = None
    for element in root.iter():
        if local_tag(element.tag) == "item":
            item = element
            break

    if item is None:
        logger.warning("خبری در فید RSS پیدا نشد.")
        return None

    title = clean_news_text(get_child_text(item, "title"))
    description = clean_news_text(get_child_text(item, "description"))
    link = get_child_text(item, "link")
    guid = get_child_text(item, "guid")

    if not title:
        logger.warning("عنوان خبر در فید RSS خالی است.")
        return None

    # متن اصلی انگلیسی
    original_text = title
    if description:
        original_text += "\n\n" + description[:350]

    # ترجمهٔ فارسی متن خبر
    try:
        translated_text = await translate_to_persian(original_text[:700])

        if not translated_text:
            raise RuntimeError("مترجم متن خالی برگرداند.")

    except Exception:
        logger.exception("ترجمهٔ خبر با خطا مواجه شد.")
        translated_text = "ترجمهٔ فارسی این خبر فعلاً در دسترس نیست."

    return {
        "id": guid or link or title,
        "original": original_text,
        "translated": translated_text.strip(),
        "link": link,
    }


async def send_combined_report(bot: Bot):
    """ارسال قیمت بیت‌کوین و خبر انگلیسی به‌همراه ترجمهٔ فارسی."""
    if not CHANNEL_ID:
        logger.error("CHANNEL_ID در Environment رندر تنظیم نشده است.")
        return

    # دریافت قیمت بیت‌کوین
    btc_price = None
    btc_change = None

    try:
        btc_price, btc_change = await get_btc_price()
    except Exception:
        logger.exception("دریافت قیمت بیت‌کوین ناموفق بود.")

    # دریافت خبر
    news = None

    try:
        news = await fetch_latest_news()
    except Exception:
        logger.exception("دریافت خبر از Cointelegraph ناموفق بود.")

    # ساخت بخش قیمت
    if btc_price is not None and btc_change is not None:
        if btc_change >= 0:
            change_icon = "🟢"
            change_sign = "+"
        else:
            change_icon = "🔴"
            change_sign = ""

        price_section = (
            f"💵 قیمت: <code>${btc_price:,.2f}</code>\n"
            f"📈 تغییرات ۲۴ ساعته: {change_icon} "
            f"<code>{change_sign}{btc_change:.2f}%</code>\n"
        )
    else:
        price_section = "⚠️ دریافت قیمت بیت‌کوین در این نوبت ممکن نشد.\n"

    message = (
        "🪙 <b>وضعیت لحظه‌ای بیت‌کوین (BTC)</b>\n\n"
        f"{price_section}"
        "━━━━━━━━━━━━━━━━━━\n"
    )

    # افزودن متن اصلی و ترجمهٔ فارسی خبر
    if news:
        original = html.escape(news["original"])
        translated = html.escape(news["translated"])

        message += (
            "📰 <b>متن خبر به زبان اصلی:</b>\n"
            f"<blockquote>{original}</blockquote>\n\n"
            "🇮🇷 <b>ترجمهٔ فارسی:</b>\n"
            f"<blockquote>{translated}</blockquote>\n"
        )

        # لینک منبع خبر، در صورت وجود
        if news.get("link"):
            safe_link = html.escape(news["link"], quote=True)
            message += f'\n🔗 <a href="{safe_link}">مشاهدهٔ منبع خبر</a>\n'
    else:
        message += "📰 <i>در این نوبت خبری دریافت نشد.</i>\n"

    message += "\n⏰ <i>به‌روزرسانی خودکار هر ۳۰ دقیقه</i>"

    try:
        await bot.send_message(
            chat_id=CHANNEL_ID,
            text=message,
            parse_mode=ParseMode.HTML,
            disable_web_page_preview=True,
        )
        logger.info("گزارش با موفقیت به کانال ارسال شد.")

    except Exception:
        logger.exception("ارسال پیام به کانال ناموفق بود.")


async def health_check(request):
    """پاسخ ساده برای بررسی سلامت سرویس Render."""
    return web.Response(text="Bot is running OK.")


async def start_web_server():
    """راه‌اندازی وب‌سرور موردنیاز Render."""
    app = web.Application()
    app.router.add_get("/", health_check)

    runner = web.AppRunner(app)
    await runner.setup()

    # نکتهٔ مهم: آرگومان اول باید runner باشد، نه app_runner
    site = web.TCPSite(runner, host="0.0.0.0", port=PORT)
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
            # ارسال یک گزارش بلافاصله پس از شروع ربات
            await send_combined_report(bot)

            # ارسال گزارش بعدی هر ۳۰ دقیقه
            scheduler = AsyncIOScheduler()
            scheduler.add_job(
                send_combined_report,
                trigger="interval",
                minutes=30,
                args=[bot],
                id="crypto_report",
                max_instances=1,
                coalesce=True,
                misfire_grace_time=300,
            )
            scheduler.start()

            logger.info("زمان‌بندی ارسال هر ۳۰ دقیقه فعال شد.")

            # زنده نگه‌داشتن ربات
            await asyncio.Event().wait()

    finally:
        if scheduler and scheduler.running:
            scheduler.shutdown(wait=False)

        await runner.cleanup()


if __name__ == "__main__":
    asyncio.run(main())
