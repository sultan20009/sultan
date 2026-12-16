import os
import asyncio
import logging
from datetime import datetime, timezone

import ccxt
import pandas as pd
from dotenv import load_dotenv
from telegram import Update
from telegram.ext import Application, CommandHandler, ContextTypes
from telegram import InlineKeyboardButton, InlineKeyboardMarkup
from telegram.ext import CallbackQueryHandler
load_dotenv()

TELEGRAM_BOT_TOKEN = os.getenv("TELEGRAM_BOT_TOKEN", "").strip()
CHAT_ID = os.getenv("TELEGRAM_CHAT_ID", "").strip()
EXCHANGE_ID = os.getenv("EXCHANGE_ID", "binance").strip().lower()
SYMBOLS = [s.strip() for s in os.getenv("SYMBOLS", "BTC/USDT,ETH/USDT").split(",") if s.strip()]
TIMEFRAME = os.getenv("TIMEFRAME", "1m").strip()
POLL_SECONDS = int(os.getenv("POLL_SECONDS", "30"))
CANDLE_LIMIT = 150

logging.basicConfig(
    format="%(asctime)s | %(levelname)s | %(message)s",
    level=logging.INFO,
)
log = logging.getLogger("signal-bot")

exchange_class = getattr(ccxt, EXCHANGE_ID, None)
if exchange_class is None:
    raise RuntimeError(f"Exchange غير مدعوم: {EXCHANGE_ID}")
exchange = exchange_class({"enableRateLimit": True})


def calculate_signal(symbol: str):
    """Returns a rule-based signal from CLOSED candles; confidence is a score, not probability."""
    candles = exchange.fetch_ohlcv(symbol, timeframe=TIMEFRAME, limit=CANDLE_LIMIT)
    if not candles or len(candles) < 60:
        raise RuntimeError("بيانات الشموع غير كافية")

    df = pd.DataFrame(candles, columns=["timestamp", "open", "high", "low", "close", "volume"])
    # Ignore the latest candle because it may still be forming.
    df = df.iloc[:-1].copy()
    df["ema9"] = df["close"].ewm(span=9, adjust=False).mean()
    df["ema21"] = df["close"].ewm(span=21, adjust=False).mean()

    delta = df["close"].diff()
    gain = delta.clip(lower=0).ewm(alpha=1/14, adjust=False).mean()
    loss = (-delta.clip(upper=0)).ewm(alpha=1/14, adjust=False).mean()
    rs = gain / loss.replace(0, pd.NA)
    df["rsi"] = 100 - (100 / (1 + rs))

    ema12 = df["close"].ewm(span=12, adjust=False).mean()
    ema26 = df["close"].ewm(span=26, adjust=False).mean()
    macd = ema12 - ema26
    signal_line = macd.ewm(span=9, adjust=False).mean()
    df["macd"] = macd
    df["macd_signal"] = signal_line

    last = df.iloc[-1]
    prev = df.iloc[-2]
    price = float(last["close"])

    buy_checks = [
        last["ema9"] > last["ema21"],
        last["rsi"] >= 50 and last["rsi"] <= 70,
        last["macd"] > last["macd_signal"],
        last["close"] > prev["close"],
    ]
    sell_checks = [
        last["ema9"] < last["ema21"],
        last["rsi"] <= 50 and last["rsi"] >= 30,
        last["macd"] < last["macd_signal"],
        last["close"] < prev["close"],
    ]

    buy_score = sum(bool(x) for x in buy_checks)
    sell_score = sum(bool(x) for x in sell_checks)

    if buy_score >= 3 and buy_score > sell_score:
        direction = "🟢 شراء محتمل (BUY)"
        side = "BUY"
        score = buy_score
    elif sell_score >= 3 and sell_score > buy_score:
        direction = "🔴 بيع محتمل (SELL)"
        side = "SELL"
        score = sell_score
    else:
        direction = "🟡 انتظار — لا توجد إشارة واضحة"
        side = "WAIT"
        score = max(buy_score, sell_score)

    # Illustrative risk levels based on 1% stop and 1.5%/2.5% targets.
    if side == "BUY":
        stop = price * 0.99
        tp1, tp2 = price * 1.015, price * 1.025
    elif side == "SELL":
        stop = price * 1.01
        tp1, tp2 = price * 0.985, price * 0.975
    else:
        stop = tp1 = tp2 = None

    stamp = datetime.fromtimestamp(int(last["timestamp"]) / 1000, tz=timezone.utc)
    return {
        "symbol": symbol, "side": side, "direction": direction, "price": price,
        "rsi": float(last["rsi"]), "score": score, "stamp": stamp,
        "stop": stop, "tp1": tp1, "tp2": tp2,
    }


def format_signal(s):
    lines = [
        f"📊 {s['symbol']} | الإطار: {TIMEFRAME}",
        s["direction"],
        f"السعر عند إغلاق الشمعة: {s['price']:.8g}",
        f"RSI: {s['rsi']:.1f}",
        f"توافق الشروط: {s['score']}/4 (درجة فنية وليست احتمال ربح)",
        f"وقت الشمعة: {s['stamp'].strftime('%Y-%m-%d %H:%M UTC')}",
    ]
    if s["side"] != "WAIT":
        lines += [
            f"وقف خسارة إرشادي: {s['stop']:.8g}",
            f"هدف 1 إرشادي: {s['tp1']:.8g}",
            f"هدف 2 إرشادي: {s['tp2']:.8g}",
        ]
    lines.append("⚠️ إشارات تعليمية آلية وليست ضماناً للربح. راجع السيولة والرسوم والمخاطر قبل أي صفقة.")
    return "\n".join(lines)


async def start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await keyboard = []
    for i in range(0, len(SYMBOLS), 2):
        row = [
            InlineKeyboardButton(symbol, callback_data=f"coin:{symbol}")
            for symbol in SYMBOLS[i:i+2]
        ]
        keyboard.append(row)

    await update.message.reply_text(
        "اختر العملة التي تريد تحليلها:",
        reply_markup=InlineKeyboardMarkup(keyboard)
    )

async def coin_callback(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer()

    symbol = query.data.split(":", 1)[1]

    if symbol not in SYMBOLS:
        await query.edit_message_text("اختيار غير صالح.")
        return

    await query.edit_message_text(f"جارٍ تحليل {symbol}...")

    try:
        result = await asyncio.to_thread(calculate_signal, symbol)
        await query.message.reply_text(format_signal(result))
    except Exception as exc:
        log.exception("Analysis failed for %s", symbol)
        await query.message.reply_text(f"تعذر تحليل {symbol}: {exc}")
async def status(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await update.message.reply_text(
        f"المنصة: {EXCHANGE_ID}\nالعملات: {', '.join(SYMBOLS)}\n"
        f"الإطار: {TIMEFRAME}\nفحص كل: {POLL_SECONDS} ثانية\n"
        "التنفيذ الآلي للصفقات: متوقف"
    )


async def scan(update: Update, context: ContextTypes.DEFAULT_TYPE):
    messages = []
    for symbol in SYMBOLS:
        try:
            result = await asyncio.to_thread(calculate_signal, symbol)
            messages.append(format_signal(result))
        except Exception as exc:
            log.exception("Scan failed for %s", symbol)
            messages.append(f"تعذر تحليل {symbol}: {exc}")
    for message in messages:
        await update.message.reply_text(message)


async def monitor(app: Application):
    # Prevent repeated alerts for the same closed candle and same signal direction.
    last_sent = {}
    while True:
        for symbol in SYMBOLS:
            try:
                result = await asyncio.to_thread(calculate_signal, symbol)
                key = (symbol, result["stamp"].isoformat())
                if result["side"] != "WAIT" and last_sent.get(symbol) != (key, result["side"]):
                    await app.bot.send_message(chat_id=CHAT_ID, text=format_signal(result))
                    last_sent[symbol] = (key, result["side"])
            except Exception:
                log.exception("Monitoring error for %s", symbol)
        await asyncio.sleep(POLL_SECONDS)


async def post_init(app: Application):
    if CHAT_ID:
        app.create_task(monitor(app))


def main():
    if not TELEGRAM_BOT_TOKEN:
        raise SystemExit("ضع TELEGRAM_BOT_TOKEN داخل ملف .env أولاً")
    if not CHAT_ID:
        log.warning("لم يتم تحديد TELEGRAM_CHAT_ID؛ أوامر تيليجرام تعمل لكن التنبيهات الدورية لن تُرسل.")
    app = Application.builder().token(TELEGRAM_BOT_TOKEN).post_init(post_init).build()
    app.add_handler(CommandHandler("start", start))
    app.add_handler(CommandHandler("status", status))
    app.add_handler(CommandHandler("scan", scan))
   app.add_handler(CallbackQueryHandler(coin_callback, pattern=r"^coin:"))
    log.info("Bot is running")
    app.run_polling()


if __name__ == "__main__":
    main()
