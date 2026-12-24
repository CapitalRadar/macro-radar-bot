import os
import re
import requests
import feedparser
import time
from datetime import datetime, timezone, timedelta
from html import escape, unescape
from deep_translator import GoogleTranslator
from http.server import BaseHTTPRequestHandler, HTTPServer
import threading

BOT_TOKEN = os.environ.get("BOT_TOKEN")
CHAT_ID = os.environ.get("CHAT_ID")

RSS_FEEDS = [
    "https://bits.media/rss2/",
    "https://forklog.com/feed/",
    "https://ru.beincrypto.com/feed/",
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
def is_russian(text):
    return isinstance(text, str) and bool(re.search(r"[А-Яа-яЁё]", text))


def translate_text(text):
    if is_russian(text):
        return text
    # Резервный переводчик с публичным API; токен бота ему не передаётся.
    try:
        if len(text.encode("utf-8")) <= 500:
            response = requests.get(
                "https://api.mymemory.translated.net/get",
                params={"q": text, "langpair": "en|ru"},
                timeout=10,
            )
            data = response.json()
            translated = unescape(data.get("responseData", {}).get("translatedText", ""))
            if response.ok and str(data.get("responseStatus")) == "200" and is_russian(translated):
                return translated
    except Exception:
        pass
    try:
        translated = GoogleTranslator(source="en", target="ru").translate(text)
        if is_russian(translated):
            return translated
    except Exception:
        pass
    print("Перевод заголовка недоступен")
    return None


# -------- CLASSIFY --------
def classify_news(title):
    t = title.lower()

    if any(w in t for w in ("rate", "inflation", "ставк", "инфляц", "фрс")):
        return "🔵 Денежная политика"
    elif any(w in t for w in ("etf", "институцион", "биржевый фонд")):
        return "🟣 ETF и институционалы"
    elif any(w in t for w in ("nasdaq", "tech", "технолог", "насдак")):
        return "🟢 Технологический рынок"
    elif any(w in t for w in ("dollar", "yield", "доллар", "доходност", "облигац")):
        return "🟡 Доллар и облигации"
    elif any(w in t for w in ("war", "sanction", "санкц", "геополит")):
        return "🔴 Геополитика"
    else:
        return "🟠 Крипторынок"


# -------- GET NEWS --------
def get_news():
    headlines = []
    seen = set()
    for url in RSS_FEEDS:
        try:
            response = requests.get(url, timeout=12, headers={"User-Agent": "MacroRadarNewsBot/1.0"})
            response.raise_for_status()
            feed = feedparser.parse(response.content)
        except Exception as e:
            print("Лента новостей недоступна:", url, type(e).__name__)
            continue
        count = 0
        for entry in feed.entries:
            title = entry.get("title", "").strip()
            key = title.casefold()
            if not title or key in seen:
                continue
            seen.add(key)
            headlines.append(title)
            count += 1
            if len(headlines) >= 5:
                return headlines
            if count >= 2:
                break
    return headlines


# -------- MARKET MODE --------
def market_mode(btc, nasdaq, dxy):
    if btc is None or nasdaq is None or dxy is None:
        return "⚪ Недостаточно данных"

    score = 0

    if btc and btc["change"] > 0:
        score += 1
    if nasdaq and nasdaq["change"] > 0:
        score += 1
    if dxy and dxy["change"] < 0:
        score += 1

    return "🟢 Аппетит к риску" if score >= 2 else "🔴 Уход от риска"


# -------- SEND MESSAGE --------
def send_message():
    if not BOT_TOKEN or not CHAT_ID:
        raise RuntimeError("Telegram: BOT_TOKEN or CHAT_ID is missing")

    btc = get_btc_data()
    nasdaq, dxy = get_market_data()
    news = get_news()

    mode = market_mode(btc, nasdaq, dxy)

    message = "📊 <b>Крипто Макро Радар</b>\n\n"

    if btc:
        emoji = "🟢" if btc["change"] > 0 else "🔴"
        message += f"💰 <b>Биткоин (BTC):</b> ${btc['price']:,.0f} {emoji} {btc['change']:.2f}%\n"
    else:
        message += "💰 <b>Биткоин:</b> котировка недоступна\n"

    if nasdaq:
        emoji = "🟢" if nasdaq["change"] > 0 else "🔴"
        message += f"📈 <b>NASDAQ:</b> {emoji} {nasdaq['change']:.2f}%\n"
    else:
        message += "📈 <b>NASDAQ:</b> данные недоступны\n"

    if dxy:
        emoji = "🔴" if dxy["change"] > 0 else "🟢"
        message += f"💵 <b>Индекс доллара (DXY):</b> {emoji} {dxy['change']:.2f}%\n"
    else:
        message += "💵 <b>Индекс доллара:</b> данные недоступны\n"

    message += f"\n⚖️ <b>Режим рынка:</b> {mode}\n"

    message += "\n━━━━━━━━━━━━━━━━\n\n"
    message += "📰 <b>Главные события</b>\n\n"

    translated_count = 0
    for n in news:
        translated = translate_text(n)
        if not translated:
            continue
        category = classify_news(n)
        message += f"{category}\n"
        message += f"{escape(translated)}\n\n"
        translated_count += 1
    if not news:
        message += "Новости временно недоступны.\n\n"
    elif translated_count < len(news):
        message += "⚠️ Некоторые заголовки не показаны: перевод временно недоступен.\n\n"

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
