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


# متغیرهای محیطی از Render
BOT_TOKEN = os.getenv("BOT_TOKEN", "").strip()
CHANNEL_ID = os.getenv("CHANNEL_ID", "").strip()
PORT = int(os.getenv("PORT", "10000"))

# متغیر سراسری برای ذخیره آخرین شناسه خبر ارسال شده (جلوگیری از ارسال خبر تکراری)
last_sent_news_id = None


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
    headers = {"User-Agent": "CryptoReporter/2.0"}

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
    headers = {"User-Agent": "Mozilla/5.0 CryptoReporter/2.0"}

    async with ClientSession(timeout=timeout, headers=headers) as session:
        async with session.get(url) as response:
            if response.status != 200:
                body = await response.text()
                raise RuntimeError(
                    f"HTTP {response.status} هنگام دریافت RSS: {body[:200]}"
                )

            return await response.text()


async def get_market_data():
    """دریافت اطلاعات بازار از بایننس (بیت‌کوین و اتریوم) و شاخص ترس و طمع."""
    market_info = {}

    try:
        # دریافت قیمت BTC و ETH همزمان از بایننس
        data = await get_json(
            "https://data-api.binance.vision/api/v3/ticker/24hr",
            params={"symbols": '["BTCUSDT","ETHUSDT"]'},
        )

        for item in data:
            symbol = item["symbol"]
            market_info[symbol] = {
                "price": float(item["lastPrice"]),
                "change": float(item["priceChangePercent"]),
                "high": float(item["highPrice"]),
                "low": float(item["lowPrice"]),
            }
    except Exception:
        logger.exception("دریافت اطلاعات بازار از بایننس ناموفق بود.")

    # دریافت شاخص ترس و طمع (Fear & Greed Index)
    try:
        fng_data = await get_json("https://api.alternative.me/fng/?limit=1")
        if "data" in fng_data and len(fng_data["data"]) > 0:
            val = fng_data["data"][0]["value"]
            cls = fng_data["data"][0]["value_classification"]
            market_info["fear_greed"] = {"value": val, "classification": cls}
    except Exception:
        logger.exception("دریافت شاخص ترس و طمع ناموفق بود.")

    return market_info


def local_tag(tag: str) -> str:
    """گرفتن نام تگ XML."""
    return tag.split("}")[-1].lower()


def get_child_text(parent, wanted_name: str) -> str:
    """خواندن متن تگ موردنظر از RSS."""
    for child in parent:
        if local_tag(child.tag) == wanted_name.lower():
            return "".join(child.itertext()).strip()

    return ""


async def translate_to_persian(text: str) -> str:
    """ترجمه به فارسی بدون مسدودکردن ترد اصلی."""

    def translate():
        translator = GoogleTranslator(source="auto", target="fa")
        return translator.translate(text)

    return await asyncio.to_thread(translate)


async def fetch_latest_news():
    """دریافت آخرین خبر Cointelegraph."""
    try:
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
        description = clean_news_text(get_child_text(item, "description"))
        link = get_child_text(item, "link")
        guid = get_child_text(item, "guid") or link or title

        if not title:
            return None

        original_text = title
        if description:
            original_text += "\n\n" + description[:300]

        return {
            "id": guid,
            "original": original_text,
            "link": link,
        }
    except Exception:
        logger.exception("خطا در دریافت فید خبری.")
        return None


async def send_combined_report(bot: Bot):
    global last_sent_news_id

    if not CHANNEL_ID:
        logger.error("CHANNEL_ID تنظیم نشده است.")
        return

    # دریافت اطلاعات بازار و بررسی خبر جدید
    market_data = await get_market_data()
    latest_news = await fetch_latest_news()

    # بررسی اینکه آیا خبر جدید است یا تکراری
    news_to_send = None
    if latest_news and latest_news["id"] != last_sent_news_id:
        # خبر جدید است! ترجمه اش کن
        original_content = latest_news["original"]
        try:
            translated_content = await translate_to_persian(
                original_content[:600]
            )
        except Exception:
            translated_content = "ترجمهٔ فارسی این خبر فعلاً در دسترس نیست."

        news_to_send = {
            "original": original_content,
            "translated": translated_content.strip(),
            "link": latest_news["link"],
        }
        # به‌روزرسانی آخرین شناسه ارسال شده
        last_sent_news_id = latest_news["id"]

    # --- ساخت پیام کانال ---
    message = "🪙 <b>نبض لحظه‌ای بازار کریپتو</b>\n\n"

    # بخش بیت‌کوین
    if "BTCUSDT" in market_data:
        btc = market_data["BTCUSDT"]
        btc_icon = "🟢" if btc["change"] >= 0 else "🔴"
        btc_sign = "+" if btc["change"] >= 0 else ""
        message += (
            f"💵 <b>بیت‌کوین (BTC):</b> <code>${btc['price']:,.2f}</code> "
            f"({btc_icon} <code>{btc_sign}{btc['change']:.2f}%</code>)\n"
            f"📊 سقف/کف ۲۴س: <code>${btc['high']:,.2f}</code> / <code>${btc['low']:,.2f}</code>\n"
        )

    # بخش اتریوم
    if "ETHUSDT" in market_data:
        eth = market_data["ETHUSDT"]
        eth_icon = "🟢" if eth["change"] >= 0 else "🔴"
        eth_sign = "+" if eth["change"] >= 0 else ""
        message += (
            f"💎 <b>اتریوم (ETH):</b> <code>${eth['price']:,.2f}</code> "
            f"({eth_icon} <code>{eth_sign}{eth['change']:.2f}%</code>)\n"
        )

    # بخش شاخص ترس و طمع
    if "fear_greed" in market_data:
        fg = market_data["fear_greed"]
        message += f"⚡ <b>شاخص ترس و طمع:</b> <code>{fg['value']}/100</code> ({fg['classification']})\n"

    message += "━━━━━━━━━━━━━━━━━━\n"

    # بخش خبر (اگر خبر جدید آمده باشد)
    if news_to_send:
        orig_esc = html.escape(news_to_send["original"])
        trans_esc = html.escape(news_to_send["translated"])
        message += (
            "📰 <b>تازه‌ترین رویداد بازار (Cointelegraph):</b>\n"
            f"<blockquote>{orig_esc}</blockquote>\n\n"
            "🇮🇷 <b>ترجمهٔ فارسی:</b>\n"
            f"<blockquote>{trans_esc}</blockquote>\n"
        )
        if news_to_send.get("link"):
            safe_link = html.escape(news_to_send["link"], quote=True)
            message += f'\n🔗 <a href="{safe_link}">مشاهدهٔ منبع خبر</a>\n'
    else:
        message += "📰 <i>در این بازه خبر جدیدی منتشر نشده است؛ گزارش بازار به‌روز شد.</i>\n"

    message += "\n⏰ <i>به‌روزرسانی خودکار هر ۳۰ دقیقه</i>"

    try:
        await bot.send_message(
            chat_id=CHANNEL_ID,
            text=message,
            parse_mode=ParseMode.HTML,
            disable_web_page_preview=True,
        )
        logger.info("گزارش جدید با موفقیت به کانال ارسال شد.")
    except Exception:
        logger.exception("ارسال پیام به کانال ناموفق بود.")


async def health_check(request):
    return web.Response(text="Bot is running OK.")


async def start_web_server():
    app = web.Application()
    app.router.add_get("/", health_check)

    runner = web.AppRunner(app)
    await runner.setup()

    site = web.TCPSite(runner, host="0.0.0.0", port=PORT)
    await site.start()

    logger.info("وب‌سرور روی پورت %s اجرا شد.", PORT)
    return runner


async def main():
    runner = await start_web_server()
    scheduler = None

    try:
        if not BOT_TOKEN or not CHANNEL_ID:
            raise RuntimeError(
                "BOT_TOKEN یا CHANNEL_ID در Environment رندر تنظیم نشده است."
            )

        async with Bot(token=BOT_TOKEN) as bot:
            # ارسال گزارش اولیه به محض بالا آمدن ربات
            await send_combined_report(bot)

            # تنظیم زمان‌بند هر ۳۰ دقیقه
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

            logger.info("زمان‌بند هر ۳۰ دقیقه فعال شد.")
            await asyncio.Event().wait()

    finally:
        if scheduler and scheduler.running:
            scheduler.shutdown(wait=False)
        await runner.cleanup()


if __name__ == "__main__":
    asyncio.run(main())
