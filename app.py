import os
import requests
import feedparser
import time
from datetime import datetime, timezone, timedelta
from html import escape
from deep_translator import GoogleTranslator
from http.server import BaseHTTPRequestHandler, HTTPServer
import threading

BOT_TOKEN = os.environ.get("BOT_TOKEN")
CHAT_ID = os.environ.get("CHAT_ID")

RSS_FEEDS = [
    "https://feeds.reuters.com/reuters/businessNews",
    "https://www.coindesk.com/arc/outboundfeeds/rss/",
]

SEND_HOURS = [6, 11, 16, 21]  # Челябинск UTC+5
CHELYABINSK_TZ = timezone(timedelta(hours=5))


# -------- BTC PRICE --------
def get_btc_data():
    try:
        r = requests.get(
            "https://api.binance.com/api/v3/ticker/24hr?symbol=BTCUSDT", timeout=10
        )
        data = r.json()
        return {
            "price": float(data["lastPrice"]),
            "change": float(data["priceChangePercent"]),
        }
    except:
        return None


# -------- NASDAQ + DXY --------
def get_market_data():
    try:
        url = "https://query1.finance.yahoo.com/v7/finance/quote?symbols=^IXIC,^DXY"

        headers = {
            "User-Agent": "Mozilla/5.0"
        }

        r = requests.get(url, headers=headers, timeout=10)
        data = r.json()["quoteResponse"]["result"]

        nasdaq = None
        dxy = None

        for item in data:
            if item["symbol"] == "^IXIC":
                nasdaq = {
                    "price": item["regularMarketPrice"],
                    "change": item["regularMarketChangePercent"],
                }
            elif item["symbol"] == "^DXY":
                dxy = {
                    "price": item["regularMarketPrice"],
                    "change": item["regularMarketChangePercent"],
                }

        return nasdaq, dxy

    except Exception as e:
        print("Market data error:", e)
        return None, None


# -------- TRANSLATE --------
def translate_text(text):
    try:
        return GoogleTranslator(source="auto", target="ru").translate(text)
    except:
        return text


# -------- CLASSIFY --------
def classify_news(title):
    t = title.lower()

    if "rate" in t or "inflation" in t:
        return "🔵 Денежная политика"
    elif "etf" in t:
        return "🟣 ETF и институционалы"
    elif "nasdaq" in t or "tech" in t:
        return "🟢 Технологический рынок"
    elif "dollar" in t or "yield" in t:
        return "🟡 Доллар и облигации"
    elif "war" in t or "sanction" in t:
        return "🔴 Геополитика"
    else:
        return "🟠 Крипторынок"


# -------- GET NEWS --------
def get_news():
    headlines = []
    for url in RSS_FEEDS:
        feed = feedparser.parse(url)
        for entry in feed.entries[:2]:
            headlines.append(entry.title)
    return headlines[:5]


# -------- MARKET MODE --------
def market_mode(btc, nasdaq, dxy):
    score = 0

    if btc and btc["change"] > 0:
        score += 1
    if nasdaq and nasdaq["change"] > 0:
        score += 1
    if dxy and dxy["change"] < 0:
        score += 1

    return "🟢 RISK-ON" if score >= 2 else "🔴 RISK-OFF"


# -------- SEND MESSAGE --------
def send_message():
    if not BOT_TOKEN or not CHAT_ID:
        raise RuntimeError("Telegram: BOT_TOKEN or CHAT_ID is missing")

    btc = get_btc_data()
    nasdaq, dxy = get_market_data()
    news = get_news()

    mode = market_mode(btc, nasdaq, dxy)

    message = "📊 <b>Crypto Macro Radar</b>\n\n"

    if btc:
        emoji = "🟢" if btc["change"] > 0 else "🔴"
        message += f"💰 <b>BTC:</b> ${btc['price']:,.0f} {emoji} {btc['change']:.2f}%\n"

    if nasdaq:
        emoji = "🟢" if nasdaq["change"] > 0 else "🔴"
        message += f"📈 <b>NASDAQ:</b> {emoji} {nasdaq['change']:.2f}%\n"

    if dxy:
        emoji = "🔴" if dxy["change"] > 0 else "🟢"
        message += f"💵 <b>DXY:</b> {emoji} {dxy['change']:.2f}%\n"

    message += f"\n⚖️ <b>Режим рынка:</b> {mode}\n"

    message += "\n━━━━━━━━━━━━━━━━\n\n"
    message += "📰 <b>Главные события</b>\n\n"

    for n in news:
        translated = translate_text(n)
        category = classify_news(n)

        message += f"{category}\n"
        message += f"{escape(translated or n)}\n\n"

    message += "━━━━━━━━━━━━━━━━\n"
    message += f"⏱ Обновление: {datetime.now(CHELYABINSK_TZ).strftime('%H:%M')} (Челябинск)"

    url = f"https://api.telegram.org/bot{BOT_TOKEN}/sendMessage"
    data = {
        "chat_id": CHAT_ID,
        "text": message,
        "parse_mode": "HTML",
    }

    try:
        response = requests.post(url, data=data, timeout=20)
    except requests.RequestException:
        raise RuntimeError("Telegram: network request failed") from None
    try:
        result = response.json()
    except ValueError:
        raise RuntimeError(f"Telegram: invalid response (HTTP {response.status_code})") from None
    if not response.ok or not result.get("ok"):
        raise RuntimeError(f"Telegram: delivery rejected (HTTP {response.status_code}, API code {result.get('error_code', 'unknown')})")
    print("Telegram: сообщение отправлено")


def should_send(event_name, current_hour):
    return event_name == "workflow_dispatch" or current_hour in SEND_HOURS


if __name__ == "__main__":
    current_hour = datetime.now(CHELYABINSK_TZ).hour
    event_name = os.environ.get("GITHUB_EVENT_NAME", "")

    if should_send(event_name, current_hour):
        print("Ручной запуск: отправка сообщения" if event_name == "workflow_dispatch" else "Отправка сообщения по расписанию")
        send_message()
    else:
        print("Не время отправки")
