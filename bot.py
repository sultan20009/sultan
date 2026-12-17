import os
import logging
import requests
from telegram import Update, InlineKeyboardButton, InlineKeyboardMarkup
from telegram.ext import (
    Application,
    CommandHandler,
    CallbackQueryHandler,
    ContextTypes
)

# الإعدادات
TELEGRAM_BOT_TOKEN = os.getenv("TELEGRAM_BOT_TOKEN")
OTCHARTS_API_KEY = os.getenv("OTCHARTS_API_KEY")

API_URL = "https://otcharts.com/v1/candles"

PAIRS = {
    "EURUSD_otc": "EUR/USD OTC",
    "GBPUSD_otc": "GBP/USD OTC",
    "USDJPY_otc": "USD/JPY OTC",
    "BTCUSD_otc": "BTC/USD OTC",
    "AUDUSD_otc": "AUD/USD OTC"
}

logging.basicConfig(level=logging.INFO)


def get_candles(symbol):
    headers = {
        "Authorization": f"Bearer {OTCHARTS_API_KEY}"
    }

    params = {
        "venue": "otc",
        "symbol": symbol,
        "tf": 60,
        "limit": 100
    }

    response = requests.get(
        API_URL,
        headers=headers,
        params=params,
        timeout=20
    )

    response.raise_for_status()
    return response.json().get("candles", [])


def calculate_ema(values, period):
    multiplier = 2 / (period + 1)
    ema = values[0]

    for value in values[1:]:
        ema = (value * multiplier) + (ema * (1 - multiplier))

    return ema


def analyze(candles):
    if len(candles) < 30:
        return "لا توجد شموع كافية للتحليل."

    closes = [float(c["close"]) for c in candles]

    ema9 = calculate_ema(closes[-30:], 9)
    ema21 = calculate_ema(closes[-30:], 21)

    gains = []
    losses = []

    for i in range(1, 15):
        change = closes[-i] - closes[-i - 1]

        if change > 0:
            gains.append(change)
            losses.append(0)
        else:
            gains.append(0)
            losses.append(abs(change))

    avg_gain = sum(gains) / 14
    avg_loss = sum(losses) / 14

    if avg_loss == 0:
        rsi = 100
    else:
        rs = avg_gain / avg_loss
        rsi = 100 - (100 / (1 + rs))

    if ema9 > ema21 and 50 < rsi < 70:
        signal = "🟢 CALL - شراء"
    elif ema9 < ema21 and 30 < rsi < 50:
        signal = "🔴 PUT - بيع"
    else:
        signal = "🟡 انتظار - لا توجد فرصة واضحة"

    return (
        f"الإشارة: {signal}\n"
        f"RSI: {rsi:.2f}\n"
        f"EMA 9: {ema9:.6f}\n"
        f"EMA 21: {ema21:.6f}\n"
        f"الفريم: دقيقة واحدة\n"
        f"مدة الصفقة المقترحة: دقيقة واحدة"
    )


async def start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    keyboard = [
        [InlineKeyboardButton(name, callback_data=symbol)]
        for symbol, name in PAIRS.items()
    ]

    await update.message.reply_text(
        "مرحباً بك في بوت إشارات OTC.\n\n"
        "اختر زوج التداول للتحليل:",
        reply_markup=InlineKeyboardMarkup(keyboard)
    )


async def pairs(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await start(update, context)


async def scan(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await update.message.reply_text(
        "اختر زوج OTC من القائمة أولاً باستخدام /start"
    )


async def pair_selected(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer()

    symbol = query.data
    name = PAIRS.get(symbol)

    await query.edit_message_text(
        f"⏳ جارٍ تحليل {name} ..."
    )

    try:
        candles = await __import__("asyncio").to_thread(
            get_candles, symbol
        )

        if not candles:
            result = "لم تصل بيانات الشموع."
        else:
            result = analyze(candles)

        await query.message.reply_text(
            f"📊 تحليل {name}\n\n{result}\n\n"
            "تنبيه: الإشارة تحليلية وليست ضماناً للربح."
        )

    except Exception as error:
        logging.exception("Analysis error")
        await query.message.reply_text(
            f"تعذر التحليل حالياً: {error}"
        )


def main():
    if not TELEGRAM_BOT_TOKEN or not OTCHARTS_API_KEY:
        raise ValueError("تأكد من إضافة مفاتيح التشغيل.")

    app = Application.builder().token(
        TELEGRAM_BOT_TOKEN
    ).build()

    app.add_handler(CommandHandler("start", start))
    app.add_handler(CommandHandler("pairs", pairs))
    app.add_handler(CommandHandler("scan", scan))
    app.add_handler(CallbackQueryHandler(pair_selected))

    app.run_polling()


if __name__ == "__main__":
    main()
