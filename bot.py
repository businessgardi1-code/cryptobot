import asyncio
import html
import json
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

# این مقادیر را در بخش Environment سایت Render تنظیم کنید؛
# توکن را داخل این فایل یا گیت‌هاب ننویسید.
BOT_TOKEN = (os.getenv("BOT_TOKEN") or "").strip()
CHANNEL_ID = (os.getenv("CHANNEL_ID") or "").strip()
PORT = int(os.getenv("PORT", "10000"))

last_sent_news_id = None


class TextOnlyParser(HTMLParser):
    """تبدیل متن HTML خبر به متن ساده."""

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.parts = []

    def handle_data(self, data):
        self.parts.append(data)


def clean_news_text(raw_text):
    """حذف HTML، فاصله‌های اضافه و لینک‌های احتمالی از متن خبر."""
    parser = TextOnlyParser()
    parser.feed(html.unescape(raw_text or ""))
    text = " ".join(parser.parts)
    text = re.sub(r"https?://\S+", "", text)
    return re.sub(r"\s+", " ", text).strip()


async def get_json(url, params=None):
    """گرفتن پاسخ JSON از یک نشانی اینترنتی."""
    timeout = ClientTimeout(total=25)
    headers = {"User-Agent": "CryptoNewsBot/1.0"}

    async with ClientSession(timeout=timeout, headers=headers) as session:
        async with session.get(url, params=params) as response:
            if response.status != 200:
                body = await response.text()
                raise RuntimeError(
                    f"HTTP {response.status} from {url}: {body[:200]}"
                )
            return await response.json(content_type=None)


async def get_text(url):
    """گرفتن پاسخ متنی از یک نشانی اینترنتی."""
    timeout = ClientTimeout(total=25)
    headers = {"User-Agent": "Mozilla/5.0 CryptoNewsBot/1.0"}

    async with ClientSession(timeout=timeout, headers=headers) as session:
        async with session.get(url) as response:
            if response.status != 200:
                body = await response.text()
                raise RuntimeError(
                    f"HTTP {response.status} from RSS: {body[:200]}"
                )
            return await response.text()


def format_price(value):
    """نمایش قیمت با تعداد رقم اعشار مناسب."""
    value = float(value or 0)
    if value >= 1000:
        return f"{value:,.2f}"
    if value >= 1:
        return f"{value:,.4f}"
    return f"{value:,.6f}"


async def get_binance_fallback_prices():
    """
    منبع جایگزین قیمت‌ها.
    این فهرست رمزارزهای منتخب است و الزاماً رتبه‌بندی لحظه‌ای ارزش بازار نیست.
    """
    symbols = ["BTCUSDT", "ETHUSDT", "BNBUSDT", "SOLUSDT", "XRPUSDT"]
    names = {
        "BTCUSDT": ("بیت‌کوین", "BTC"),
        "ETHUSDT": ("اتریوم", "ETH"),
        "BNBUSDT": ("بایننس‌کوین", "BNB"),
        "SOLUSDT": ("سولانا", "SOL"),
        "XRPUSDT": ("ریپل", "XRP"),
    }

    data = await get_json(
        "https://data-api.binance.vision/api/v3/ticker/24hr",
        params={"symbols": json.dumps(symbols)}
    )

    if not isinstance(data, list):
        raise RuntimeError("Unexpected response from Binance")

    results = []
    for row in data:
        symbol = row.get("symbol", "")
        if symbol not in names:
            continue

        name, ticker = names[symbol]
        results.append({
            "name": name,
            "symbol": ticker,
            "price": float(row.get("lastPrice", 0)),
            "change": float(row.get("priceChangePercent", 0)),
        })

    if not results:
        raise RuntimeError("No price data returned by Binance")

    return results


async def get_top_market_cap_prices():
    """دریافت ۵ رمزارز اول بر اساس ارزش بازار؛ در صورت خطا تلاش با منبع جایگزین."""
    try:
        data = await get_json(
            "https://api.coingecko.com/api/v3/coins/markets",
            params={
                "vs_currency": "usd",
                "order": "market_cap_desc",
                "per_page": 5,
                "page": 1,
                "sparkline": "false",
            }
        )

        if not isinstance(data, list) or not data:
            raise RuntimeError("CoinGecko returned no coin data")

        results = []
        for coin in data:
            results.append({
                "name": coin.get("name", "نامشخص"),
                "symbol": (coin.get("symbol") or "").upper(),
                "price": float(coin.get("current_price") or 0),
                "change": float(
                    coin.get("price_change_percentage_24h") or 0
                ),
            })

        return results, True

    except Exception as exc:
        logger.warning("CoinGecko unavailable; trying Binance fallback: %s", exc)
        results = await get_binance_fallback_prices()
        return results, False


async def send_crypto_prices(bot):
    """ارسال قیمت رمزارزها هر ساعت."""
    try:
        if not CHANNEL_ID:
            logger.error("CHANNEL_ID is empty; check Render Environment.")
            return

        coins, is_market_cap_ranking = await get_top_market_cap_prices()

        if is_market_cap_ranking:
            title = "📊 <b>۵ رمزارز برتر بر اساس ارزش بازار</b>"
            note = ""
        else:
            title = "📊 <b>قیمت ۵ رمزارز منتخب</b>"
            note = (
                "\n<i>رتبه‌بندی ارزش بازار فعلاً در دسترس نیست؛ "
                "قیمت‌ها از منبع جایگزین گرفته شده‌اند.</i>\n"
            )

        message = title + "\n\n"

        for index, coin in enumerate(coins[:5], start=1):
            name = html.escape(str(coin["name"]))
            symbol = html.escape(str(coin["symbol"]))
            price = format_price(coin["price"])
            change = float(coin["change"])
            icon = "🟢" if change >= 0 else "🔴"
            sign = "+" if change >= 0 else ""

            message += (
                f"<b>{index}. {name} ({symbol})</b>\n"
                f"💵 قیمت: <code>${price}</code>\n"
                f"📈 تغییر ۲۴ ساعته: {icon} "
                f"<code>{sign}{change:.2f}%</code>\n\n"
            )

        message += note
        message += "⏰ <i>به‌روزرسانی قیمت‌ها هر ساعت</i>"

        await bot.send_message(
            chat_id=CHANNEL_ID,
            text=message,
            parse_mode=ParseMode.HTML
        )
        logger.info("Price message sent successfully.")

    except Exception:
        logger.exception("Failed to send crypto prices.")


def local_tag(tag):
    """نام تگ XML را بدون پیشوند namespace برمی‌گرداند."""
    return tag.split("}")[-1].lower()


def get_child_text(parent, wanted_name):
    """پیدا کردن متن یکی از تگ‌های فرزند XML."""
    for child in parent:
        if local_tag(child.tag) == wanted_name:
            return "".join(child.itertext()).strip()
    return ""


async def translate_to_persian(text):
    """ترجمهٔ یک متن کوتاه با یک درخواست."""
    def translate_sync():
        translator = GoogleTranslator(source="auto", target="fa")
        return translator.translate(text)

    return await asyncio.to_thread(translate_sync)


async def send_latest_crypto_news(bot):
    """بررسی آخرین خبر کوین‌تلگراف و ارسال آن؛ هر خبر فقط یک‌بار."""
    global last_sent_news_id

    try:
        if not CHANNEL_ID:
            logger.error("CHANNEL_ID is empty; check Render Environment.")
            return

        rss_text = await get_text("https://cointelegraph.com/rss")
        root = ET.fromstring(rss_text)

        item = None
        for element in root.iter():
            if local_tag(element.tag) == "item":
                item = element
                break

        if item is None:
            logger.warning("No news item found in Cointelegraph RSS.")
            return

        title = get_child_text(item, "title")
        description = get_child_text(item, "description")
        guid = get_child_text(item, "guid")
        link = get_child_text(item, "link")

        news_id = guid or link or title
        if not title or not news_id:
            logger.warning("The latest news has no title or ID.")
            return

        if news_id == last_sent_news_id:
            logger.info("Latest news was already sent; skipping.")
            return

        description = clean_news_text(description)[:350]
        title = clean_news_text(title)

        text_to_translate = f"عنوان: {title}"
        if description:
            text_to_translate += f"\nخلاصه: {description}"

        try:
            # عنوان و خلاصه در یک درخواست ترجمه می‌شوند.
            translated_text = await translate_to_persian(
                text_to_translate[:700]
            )
            if not translated_text:
                raise RuntimeError("Translator returned empty text.")

            message = (
                "📰 آخرین خبر کوین‌تلگراف\n\n"
                f"{translated_text.strip()}\n\n"
                "⏰ بررسی خودکار هر ۳۰ دقیقه"
            )

        except Exception as translation_error:
            # اگر مترجم محدود شده باشد، ارسال خبر متوقف نمی‌شود.
            logger.warning(
                "Translation unavailable; sending original text: %s",
                translation_error
            )
            message = (
                "📰 آخرین خبر کوین‌تلگراف\n\n"
                "ترجمهٔ خودکار فعلاً در دسترس نیست؛ متن اصلی خبر:\n\n"
                f"{title}\n\n"
                f"{description}\n\n"
                "⏰ بررسی خودکار هر ۳۰ دقیقه"
            )

        # عمداً بدون Markdown و HTML ارسال می‌شود تا کاراکترهای خبر خطا نسازند.
        await bot.send_message(chat_id=CHANNEL_ID, text=message)

        # خبر فقط پس از ارسال موفق، ثبت می‌شود تا در نوبت بعد تکرار نشود.
        last_sent_news_id = news_id
        logger.info("Latest news sent successfully.")

    except Exception:
        logger.exception("Failed to fetch or send latest crypto news.")


async def health_check(request):
    """مسیر ساده برای باز ماندن پورت Web Service در Render."""
    return web.Response(text="Crypto bot is running.")


async def start_web_server():
    app = web.Application()
    app.router.add_get("/", health_check)

    runner = web.AppRunner(app)
    await runner.setup()

    site = web.TCPSite(runner, "0.0.0.0", PORT)
    await site.start()

    logger.info("Web server started on port %s.", PORT)
    return runner


async def main():
    runner = await start_web_server()
    scheduler = None

    try:
        if not BOT_TOKEN:
            raise RuntimeError(
                "BOT_TOKEN is missing. Add it in Render Environment."
            )

        if not CHANNEL_ID:
            raise RuntimeError(
                "CHANNEL_ID is missing. Add it in Render Environment."
            )

        async with Bot(token=BOT_TOKEN) as bot:
            # ارسال اولیه بعد از بالا آمدن سرویس
            await send_crypto_prices(bot)
            await send_latest_crypto_news(bot)

            # اجرای دوره‌ای
            scheduler = AsyncIOScheduler()
            scheduler.add_job(
                send_crypto_prices,
                "interval",
                args=[bot],
                hours=1,
                id="crypto_prices",
                max_instances=1,
                coalesce=True,
                misfire_grace_time=300,
            )
            scheduler.add_job(
                send_latest_crypto_news,
                "interval",
                args=[bot],
                minutes=30,
                id="latest_crypto_news",
                max_instances=1,
                coalesce=True,
                misfire_grace_time=300,
            )
            scheduler.start()

            logger.info("Scheduler started.")
            await asyncio.Event().wait()

    finally:
        if scheduler and scheduler.running:
            scheduler.shutdown(wait=False)
        await runner.cleanup()


if __name__ == "__main__":
    asyncio.run(main())
