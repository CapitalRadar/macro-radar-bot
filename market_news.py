"""Fresh, attributable crypto news. Public RSS only, no trading calls."""
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import datetime, timezone, timedelta
from email.utils import parsedate_to_datetime
from html import escape, unescape
import re
from urllib.parse import urlsplit, urlunsplit
from urllib.request import Request, urlopen
from xml.etree import ElementTree as ET

LOCAL = timezone(timedelta(hours=5))
MAX_AGE = timedelta(hours=48)
MAX_BYTES = 8 * 1024 * 1024
FEEDS = (
    ("Bits.media", "https://bits.media/rss2/"),
    ("ForkLog", "https://forklog.com/feed/"),
    ("BeInCrypto", "https://ru.beincrypto.com/feed/"),
    ("CoinDesk", "https://www.coindesk.com/arc/outboundfeeds/rss/"),
    ("ФРС США", "https://www.federalreserve.gov/feeds/press_all.xml"),
    ("BLS США", "https://www.bls.gov/feed/bls_latest.rss"),
    ("SEC США", "https://www.sec.gov/news/pressreleases.rss"),
)
# High-impact themes first. Avoid commentary, advertising, and generic price predictions.
RULES = (
    ("Макроэкономика", 6, r"\b(?:fomc|cpi|pce|fed|inflation|payrolls?|interest rates?|dxy)\b|ключев[а-я]* ставк|процентн[а-я]* ставк|ставк[а-я]* фрс|инфляц|фрс|безработиц|доходност[а-я]* (?:гос)?облигац|рынок труда|денежн[а-я]+ политик"),
    ("ETF и институционалы", 4, r"\betfs?\b|биржев[а-я]+ фонд|институционал|приток[а-я]* средств|отток[а-я]* средств|\b(?:ibit|fbtc)\b"),
    ("Регулирование", 5, r"\b(?:sec|cftc|mica|regulator|regulation|stablecoins?)\b|регулирован|регулятор|стейблкоин|лицензи[яию]|минфин[а-я]* сша|\busdt\b.*(?:налог|vat)|налог[а-я]*.*\busdt\b"),
    ("Ликвидность и риск", 6, r"ликвидац|взлом|похит|отмыван|приостанов|банкротств|экспирац|пул[а-я]* ликвидност|продаж[а-я]* биткоин[а-я]* майнер|\b(?:options expiration|expiry|liquidations?|hack(?:ed)?|exploit|bankruptcy|outage)\b"),
    ("BTC и ETH", 3, r"\b(?:bitcoin|btc|ethereum|eth)\b|биткоин|биткойн|эфириум|эфир(?:а|ом|у)?\b"),
    ("Рынок альткоинов", 2, r"\b(?:solana|bnb|hype|zcash|near|xrp|chainlink|avax|sui|tao|aave|render|inj)\b|солан|альткоин|крипторын|капитализац"),
)
SKIP = re.compile(r"реклам[аы]|партнерск[а-я]+ материал|партнёрск[а-я]+ материал|пресс-релиз|прогноз цен|что такое|как купить|как заработать|рынк[а-я]* прогнозов|делать ставки|зомби-etf|прогноз на 2027|обзор за год|как конфликты|глава .*переоцен|итоги \d{4}|\bноты на базе\b|\bдоходностью до\b|топ\s*\d+|\bsponsored\b|\bprice prediction\b|\bhow to buy\b", re.I)
WATCH = {
    "Макроэкономика": "Что смотреть: реакцию DXY и доходностей; статистику сравнивать с ожиданиями рынка.",
    "ETF и институционалы": "Что смотреть: подтверждённый чистый приток/отток и реакцию спотовых объёмов.",
    "Регулирование": "Что смотреть: официальный текст решения, сроки и затронутые активы.",
    "Ликвидность и риск": "Что смотреть: подтверждённый объём события, ликвидность и возможное давление на рынок.",
    "BTC и ETH": "Что смотреть: подтверждение движения spot-объёмом и реакцию на уровни.",
    "Рынок альткоинов": "Что смотреть: сохраняется ли движение относительно BTC, а не только к USDT.",
}

@dataclass(frozen=True)
class Article:
    title: str
    url: str
    source: str
    published: datetime
    category: str
    weight: int

def clean_title(raw):
    return " ".join(unescape(raw or "").split())

def topic(title):
    if SKIP.search(title):
        return None
    for category, weight, pattern in RULES:
        if re.search(pattern, title, re.I):
            return category, weight
    return None

def parse_date(raw):
    try:
        try:
            dt = parsedate_to_datetime(raw)
        except (TypeError, ValueError):
            dt = datetime.fromisoformat(raw.replace("Z", "+00:00"))
        if dt.tzinfo is None:
            return None
        return dt.astimezone(timezone.utc)
    except (TypeError, ValueError, AttributeError, OverflowError):
        return None

def verified_link(url, feed_url):
    try:
        u, f = urlsplit(url), urlsplit(feed_url)
        # Match publisher's host, allowing subdomains of the same publisher.
        host = (u.hostname or "").lower().removeprefix("www.")
        domain = (f.hostname or "").lower().removeprefix("www.")
        if u.scheme != "https" or not host or u.username or u.password or len(url)>800:
            return None
        if host != domain and not host.endswith("." + domain):
            return None
        return urlunsplit((u.scheme, u.netloc, u.path or "/", u.query, ""))
    except (TypeError, ValueError):
        return None

def child_text(node, names):
    for child in node:
        if child.tag.rsplit("}",1)[-1] in names:
            if child.tag.rsplit("}",1)[-1] == "link" and child.get("href"):
                if child.get("rel", "alternate") != "alternate":
                    continue
                return child.get("href")
            val = "".join(child.itertext()).strip()
            if val:
                return val
    return ""

def parse_feed(raw, source, feed_url, now):
    root = ET.fromstring(raw)
    articles = []
    items = [n for n in root.iter() if n.tag.rsplit("}",1)[-1] in ("item","entry")]
    for item in items[:75]:
        title = clean_title(child_text(item, {"title"}))
        stamp = parse_date(child_text(item, {"pubDate", "published", "date"}))
        link = verified_link(child_text(item, {"link"}), feed_url)
        rule = topic(title)
        if not title or not link or not stamp or not rule:
            continue
        if not timedelta(minutes=-5) <= now - stamp <= MAX_AGE:
            continue
        weight = rule[1]
        if re.search(r"\b(?:btc|eth|bitcoin|ethereum)\b|биткоин|биткойн|эфириум", title, re.I):
            weight += 2
        if re.search(r"экспирац|options expiration|рекорд.*майнер|продаж[а-я]* биткоин[а-я]* майнер|минфин сша", title, re.I):
            weight += 2
        if source in ("ФРС США","BLS США","SEC США"):
            weight += 2
        articles.append(Article(title, link, source, stamp, rule[0], weight))
    return articles

def fetch_feed(feed, now):
    source, url = feed
    try:
        req = Request(url, headers={"User-Agent":"Mozilla/5.0 MacroRadarNewsBot/2.0"})
        with urlopen(req, timeout=9) as res:
            raw = res.read(MAX_BYTES+1)
        if len(raw)>MAX_BYTES:
            raise ValueError("feed exceeds limit")
        return parse_feed(raw, source, url, now), None
    except Exception as exc:
        # Never log untrusted response contents.
        print("RSS недоступна:", source, type(exc).__name__)
        return [], source

def title_fingerprint(title):
    return re.sub(r"[\W_]+", " ", title.casefold()).strip()

def select_articles(articles, limit=4):
    selected, urls, keys, counts, topics = [], set(), set(), {}, {}
    # Rank by explicit relevance then date. Restrict duplicates and publisher concentration.
    for a in sorted(articles, key=lambda a: (a.weight, a.published), reverse=True):
        u = urlsplit(a.url)
        canonical = (u.hostname, u.path.rstrip("/"))
        key = title_fingerprint(a.title)
        words = set(key.split())
        if canonical in urls or key in keys or counts.get(a.source,0)>=2 or topics.get(a.category,0)>=(2 if a.category == "Ликвидность и риск" else 1):
            continue
        if any(len(words & old) >= 4 and len(words & old)/max(len(words | old),1)>=0.72 for old in (set(k.split()) for k in keys)):
            continue
        selected.append(a)
        keys.add(key); urls.add(canonical)
        counts[a.source] = counts.get(a.source,0)+1
        topics[a.category] = topics.get(a.category,0)+1
        if len(selected)>=limit:
            break
    return selected

def get_news(now=None):
    now = now or datetime.now(timezone.utc)
    with ThreadPoolExecutor(max_workers=7) as executor:
        results = list(executor.map(lambda feed: fetch_feed(feed, now), FEEDS))
    articles = [a for found, _ in results for a in found]
    failed = [err for _, err in results if err]
    return select_articles(articles), failed

def excerpt(title):
    words = title.split()
    short = " ".join(words[:15])
    if len(short)>145:
        short = short[:145].rsplit(" ",1)[0] or short[:145]
    return short + ("…" if short != title else "")

def render_news(articles, failed, translate):
    blocks = []
    skipped=0
    for a in articles:
        title = translate(a.title)
        if not title:
            skipped+=1
            continue
        date = a.published.astimezone(LOCAL).strftime("%d.%m %H:%M")
        blocks.append(
            f"<b>{escape(a.category)}</b> · {escape(a.source)} · {date}\n"
            f'<a href="{escape(a.url, quote=True)}">{escape(excerpt(title))}</a>\n'
            f"{WATCH[a.category]}\n"
        )
    if not blocks:
        blocks.append("Свежих релевантных материалов за последние 48 ч не найдено или они недоступны на русском. Старые новости не подставляются.\n")
    if failed:
        blocks.append(f"⚠️ Недоступны {len(failed)} из {len(FEEDS)} лент; обзор неполный.\n")
    if skipped:
        blocks.append(f"⚠️ Без перевода пропущено: {skipped}.\n")
    return blocks

def outlook(snapshot):
    btc, eth = snapshot.get("btc"), snapshot.get("eth")
    if not btc or not eth:
        return "⚪ Нет свежих котировок BTC и ETH одновременно: оценка направления недоступна."
    lines = []
    def label(q, symbol):
        if q.get("low") is not None and q.get("high") is not None:
            lines.append(f"{symbol}: диапазон 24ч {q['low']:,.0f}–{q['high']:,.0f} USDT.")
    label(btc,"BTC"); label(eth,"ETH")
    if btc["change"]>0 and eth["change"]>0:
        lines.append("🟢 BTC и ETH растут за 24ч. Для продолжения роста нужен устойчивый пробой верхней границы диапазона с объёмом; при возврате под неё возможен откат.")
    elif btc["change"]<0 and eth["change"]<0:
        lines.append("🔴 BTC и ETH снижаются за 24ч. Покупки на споте не форсировать; смотреть удержание нижней границы и восстановление спроса.")
    else:
        lines.append("🟡 BTC и ETH движутся неодинаково или почти без изменений. Дождаться подтверждения общего направления вместо погони за ценой.")
    if eth["change"] > btc["change"] + 0.25:
        lines.append("ETH опережает BTC за 24ч; это относительная сила, не подтверждение альтсезона.")
    elif btc["change"] > eth["change"] + 0.25:
        lines.append("ETH отстаёт от BTC за 24ч; устойчивого спроса на альты этим не подтверждаем.")
    lines.append("Диапазоны — наблюдаемые экстремумы, а не прогноз и не уровни стопа.")
    return "\n".join(lines)

def visible_utf16(text):
    # Telegram's limit is after entity parsing; use stricter raw HTML length.
    return len(text.encode("utf-16-le"))//2

def build_message(snapshot, market_report, articles, failed, translate, now=None):
    now = now or datetime.now(timezone.utc)
    base = "📊 <b>Крипто Макро Радар</b>\n\n"+market_report+"\n\n<b>Условный сценарий</b>\n"+outlook(snapshot)
    tail = "\n━━━━━━━━━━━━━━━━\n⏱ Обновление: "+now.astimezone(LOCAL).strftime("%d.%m %H:%M")+" (Челябинск)"
    head = base+"\n\n━━━━━━━━━━━━━━━━\n📰 <b>Важные события за 48 ч</b>\nПо данным указанных источников; заявления требуют проверки первоисточника.\n"
    parts=render_news(articles,failed,translate)
    buf=head
    for i, block in enumerate(parts):
        if visible_utf16(buf+"\n"+block+tail)>4096:
            # Add no partial HTML tags/attributes.
            warn="\nЧасть заголовков скрыта из-за лимита сообщения; открывайте источники."
            if visible_utf16(buf+warn+tail)<=4096:
                buf+=warn
            break
        buf+="\n"+block
    if visible_utf16(buf+tail)>4096:
        # Defensive fallback if market report changes in the future.
        fallback="📊 <b>Крипто Макро Радар</b>\n\n"+outlook(snapshot)+"\n\nПолный обзор временно не помещается."
        return fallback+tail
    return buf+tail
