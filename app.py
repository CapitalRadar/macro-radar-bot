import os
import re
import requests
from datetime import datetime, timezone, timedelta
from html import unescape
from market_data import snapshot, format_report
from market_news import get_news, build_message

BOT_TOKEN = os.environ.get("BOT_TOKEN")
CHAT_ID = os.environ.get("CHAT_ID")

SEND_HOURS = [6, 11, 16, 21]  # Челябинск UTC+5
CHELYABINSK_TZ = timezone(timedelta(hours=5))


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
    print("Перевод заголовка недоступен")
    return None


# -------- SEND MESSAGE --------
def build_preview():
    data = snapshot()
    articles, failed = get_news()
    return build_message(data, format_report(data), articles, failed, translate_text)


def send_message():
    if not BOT_TOKEN or not CHAT_ID:
        raise RuntimeError("Telegram: BOT_TOKEN or CHAT_ID is missing")

    message = build_preview()

    url = f"https://api.telegram.org/bot{BOT_TOKEN}/sendMessage"
    data = {
        "chat_id": CHAT_ID,
        "text": message,
        "parse_mode": "HTML",
        "disable_web_page_preview": True,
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
    import sys
    if "--preview" in sys.argv:
        print(build_preview())
        raise SystemExit(0)
    current_hour = datetime.now(CHELYABINSK_TZ).hour
    event_name = os.environ.get("GITHUB_EVENT_NAME", "")

    if should_send(event_name, current_hour):
        print("Ручной запуск: отправка сообщения" if event_name == "workflow_dispatch" else "Отправка сообщения по расписанию")
        send_message()
    else:
        print("Не время отправки")
