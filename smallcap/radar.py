"""Spot research only. All market requests are public GETs."""
import argparse
import collections
import concurrent.futures
import datetime as dt
import json
import math
import os
import pathlib
import re
import statistics
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request

UTC = dt.timezone.utc
LOCAL = dt.timezone(dt.timedelta(hours=5))
DAY = 86400000
EXCLUDE = set("BTC ETH SOL BNB AKT ATOM ZRO ARB HBAR IO ZK LINK CFG ONDO".split())
DERIVED = re.compile(r"stablecoin|wrapped |bridged |xstock|tokenized stock|bstocks|pegged|staked |tokenized etf", re.I)


def number(n):
    v = float(n)
    if not math.isfinite(v) or v <= 0:
        raise ValueError("invalid number")
    return v


def get(url):
    for attempt in range(2):
        try:
            with urllib.request.urlopen(url, timeout=25) as response:
                return json.load(response)
        except urllib.error.HTTPError as error:
            if error.code < 500 or attempt:
                raise
        except (OSError, ValueError):
            if attempt:
                raise
        time.sleep(2)


def public(key):
    if key.startswith("cg"):
        return get("https://api.coingecko.com/api/v3/coins/markets?vs_currency=usd&order=market_cap_desc"
                   f"&per_page=250&page={int(key[2:])}&sparkline=false&price_change_percentage=7d")
    api = "https://api.binance.com/api/v3/"
    if key in ("info", "day"):
        return get(api + ("exchangeInfo" if key == "info" else "ticker/24hr"))
    kind, pair = key.split("/")
    if not re.fullmatch("[A-Z0-9]{1,24}USDT", pair):
        raise ValueError("invalid pair")
    return get(api + (f"klines?symbol={pair}&interval=1d&limit=32" if kind == "data"
                      else f"depth?symbol={pair}&limit=100"))


def universe(coins, info, tickers, now, counts):
    ids = {c['id']: c for c in coins}
    if len(ids) < 950:
        raise ValueError("Неполная выборка CoinGecko")
    seen = collections.Counter(c['symbol'].upper() for c in ids.values())
    pairs = {x['symbol'] for x in info['symbols'] if x['status'] == 'TRADING'
             and x['isSpotTradingAllowed'] and x['quoteAsset'] == 'USDT'}
    prices = {t['symbol']: t for t in tickers if t['symbol'] in pairs}
    counts['unique'] = len(ids)
    for c in ids.values():
        try:
            if not (150 <= c['market_cap_rank'] <= 1000 and 5e6 <= number(c['market_cap']) <= 150e6):
                continue
            counts['range'] += 1
            s = c['symbol'].upper()
            p = s + 'USDT'
            if (s in EXCLUDE or seen[s] != 1 or not re.fullmatch('[A-Z0-9]{1,24}', s)
                    or DERIVED.search(c['name']) or 'USD' in s or not re.fullmatch('[a-z0-9_-]+', c['id'])):
                continue
            if p not in prices:
                counts['no_spot'] += 1
                continue
            t = prices[p]
            stamp = dt.datetime.fromisoformat(c['last_updated'].replace('Z', '+00:00')).timestamp()
            if not (-120 <= now - stamp <= 1800 and -120 <= now - t['closeTime']/1000 <= 900):
                counts['stale'] += 1
                continue
            price = number(t['lastPrice'])
            vol = number(t['quoteVolume'])
            if abs(price / number(c['current_price']) - 1) > .05 or vol < 200000:
                continue
            fdv = c.get("fully_diluted_valuation")
            yield dict(pair=p, id=c['id'], rank=c['market_cap_rank'], cap=c['market_cap'],
                       price=price, volume=vol, fdv=number(fdv) if fdv else None,
                       change=float(t['priceChangePercent']))
        except (ValueError, KeyError, TypeError):
            counts['bad_row'] += 1


def history(bars, now):
    today = int(now * 1000) // DAY * DAY
    closed = [b for b in bars if b[6] < today][-31:]
    if [b[0] for b in closed] != list(range(today - 31*DAY, today, DAY)):
        raise ValueError("Неполная история")
    closes = [number(b[4]) for b in closed]
    turnover = [number(b[7]) for b in closed]
    widths = [(number(b[2])-number(b[3])) / number(b[4]) for b in closed]
    if min(widths) < 0:
        raise ValueError("bad range")
    return dict(week=closes[-1]/closes[-8], ratio=turnover[-1]/statistics.mean(turnover[:-1]),
                squeeze=statistics.mean(widths[-5:]) / max(statistics.mean(widths[:-5]), 1e-8))


def depth(book, price):
    bids, asks = book['bids'], book['asks']
    bid, ask = number(bids[0][0]), number(asks[0][0])
    mid = (bid+ask)/2
    if bid >= ask or abs(mid/price-1) > .05:
        raise ValueError('bad book')
    def dollars(levels):
        return sum(number(p)*number(q) for p,q in levels if .98*mid <= number(p) <= 1.02*mid)
    return dict(spread=100*(ask-bid)/mid, bids=dollars(bids), asks=dollars(asks))


def momentum(row, bars, btc, now):
    h = history(bars, now)
    rs = 100*(h['week']/btc['week']-1)
    if not math.isfinite(row['change']) or abs(row['change']) > 25 or h["ratio"] > 10 or rs > 50:
        return 'spike'
    if rs <= 0 or h['ratio'] < 1:
        return 'weak'
    dilution = row['fdv']/row['cap'] if row['fdv'] else None
    score = (min(30, 15*(h['ratio']-1)) + min(30, rs*2)
             + max(0, min(15, 30*(1-h['squeeze'])))
             + (10*min(1, 1/dilution) if dilution else 0))
    row.update(h, rs=rs, score=score)
    return 'watch'


def order(rows):
    return sorted(rows, key=lambda x: (-x['score'], x['id']))


def scan(read=public, clock=time.time):
    counts = collections.Counter()
    coins = []
    for i in range(1,5):
        page = read(f'cg{i}')
        if not isinstance(page, list) or not page:
            raise ValueError('Нет страницы CoinGecko')
        coins.extend(page)
    info, tickers = read('info'), read('day')
    now = clock()
    rows = list(universe(coins, info, tickers, now, counts))
    if not rows:
        raise ValueError("Нет свежих спотовых пар")
    btc = history(read('data/BTCUSDT'), now)
    counts['pairs'] = len(rows)
    def analyze(row):
        try:
            return momentum(row, read('data/'+row['pair']), btc, now)
        except (ValueError, KeyError, TypeError, IndexError, OSError):
            return 'missing_history'
    with concurrent.futures.ThreadPoolExecutor(4) as pool:
        for state in pool.map(analyze, rows):
            counts[state] += 1
    qualified = []
    shortlist = order([r for r in rows if 'score' in r])[:25]
    def inspect(row):
        try:
            return depth(read('books/'+row['pair']), row['price'])
        except (ValueError, KeyError, TypeError, IndexError, OSError):
            return None

    with concurrent.futures.ThreadPoolExecutor(4) as pool:
        books = list(pool.map(inspect, shortlist))
    for row, d in zip(shortlist, books):
        if d is None:
            counts['missing_depth'] += 1
            continue
        if d['spread'] > .5 or min(d['bids'],d['asks']) < 5000:
            counts['thin'] += 1
            continue
        row.update(d)
        row['score'] = round(row['score']+15*min(1,min(d['bids'],d['asks'])/50000),2)
        qualified.append(row)
    if counts['missing_history'] > .2*len(rows) or (shortlist and counts['missing_depth']==len(shortlist)):
        raise ValueError('Недостаточно биржевых данных')
    counts['checked'] = len(shortlist)
    counts['qualified'] = len(qualified)
    if clock() - now > 900:
        raise ValueError('Сбор занял более 15 минут, повторите позже')
    return dict(time=now, counts=dict(counts), rows=order(qualified))


def render(snap, previous=()):
    local = dt.datetime.fromtimestamp(snap['time'], LOCAL)
    c = snap['counts']
    hits = collections.Counter(r['id'] for s in previous for r in s['rows'])
    lines = [f"Small Cap Radar · {local:%d.%m.%Y %H:%M} (Челябинск)",
             "Binance Spot · кандидаты для изучения",
             f"CoinGecko: {c['unique']} · в диапазоне: {c['range']} · пар: {c['pairs']}",
             f"Проверка стакана: {c['checked']} · прошли: {c['qualified']}"]
    for field,label in [('stale','устарели'),('missing_history','нет истории'),('missing_depth','нет стакана'),
                        ('spike','резкие скачки'),('thin','малая глубина или широкий спред')]:
        if c.get(field):
            lines.append(f"{label}: {c[field]}")
    if not snap['rows']:
        lines.append('Подходящих кандидатов сегодня нет.')
    for i,r in enumerate(snap['rows'][:5],1):
        cap = r['cap']/1e6
        dilution = f"{r['fdv']/r['cap']:.1f}×" if r['fdv'] else 'нет данных'
        lines.extend(['', f"{i}. {r['pair'][:-4]} · {r['id']} · №{r['rank']} · {r['score']:.1f}/100",
                      f"Капитализация ${cap:.1f} млн · FDV/кап.: {dilution}",
                      f"Оборот вчера к 30 дням {r['ratio']:.2f}× · к BTC за 7 дней {r['rs']:+.1f}%",
                      f"Диапазон 5/26 дней {r['squeeze']:.2f}× · спред {r['spread']:.2f}%",
                      f"Заявки покупателей до −2%: {r['bids']:,.0f} USDT"])
        if abs(r['change']) >= 10:
            lines.append(f"⚠ За 24 ч {r['change']:+.1f}% · повышенная волатильность")
        if r['fdv'] and r['fdv'] > 2*r['cap']:
            lines.append("⚠ FDV больше двух капитализаций · проверить эмиссию")
        if previous:
            lines.append(f"Проходил фильтры в {hits[r['id']]} из {len(previous)} прошлых срезов недели")
    lines += ['', 'Баллы отражают условия отбора. Новости, крупные кошельки и разблокировки нужно проверять отдельно.',
              'Источник: CoinGecko (coingecko.com), Binance. Сделки не открываются.']
    return '\n'.join(lines)


def save(path, data):
    with tempfile.NamedTemporaryFile('w', dir=path.parent, delete=False, encoding='utf8') as f:
        f.write(data)
    os.replace(f.name, path)


def telegram(message):
    token = os.environ['BOT_TOKEN']
    body = urllib.parse.urlencode(dict(chat_id=os.environ['CHAT_ID'], text=message,
                                      disable_web_page_preview='true')).encode()
    try:
        with urllib.request.urlopen(f'https://api.telegram.org/bot{token}/sendMessage',
                                    data=body, timeout=20) as reply:
            if not json.load(reply).get('ok'):
                raise ValueError()
    except Exception:
        raise SystemExit('Проверьте доставку в Telegram. Повтор автоматически заблокирован.') from None


def publish(snap, folder, send=False):
    folder.mkdir(parents=True, exist_ok=True)
    date = dt.datetime.fromtimestamp(snap['time'], LOCAL).date()
    previous = []
    for n in range(1,7):
        path = folder / f'{date-dt.timedelta(days=n)}.json'
        if path.exists():
            previous.append(json.loads(path.read_text(encoding='utf8')))
    report = render(snap, previous)
    save(folder/f'{date}.json', json.dumps(snap, ensure_ascii=False, indent=2, allow_nan=False))
    save(folder/f'{date}.txt', report+'\n')
    print(report)
    if send and date.weekday() == 6:
        if not (os.getenv('BOT_TOKEN') and os.getenv('CHAT_ID')):
            raise SystemExit('Не заданы BOT_TOKEN и CHAT_ID')
        marker = folder/f'{date}.attempt'
        try:
            marker.touch(exist_ok=False)
        except FileExistsError:
            print('Попытка отправки уже была.')
            return
        telegram(report)
        (folder/f'{date}.sent').touch()


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--out', type=pathlib.Path, default=pathlib.Path('smallcap-data'))
    parser.add_argument('--send-sunday', action='store_true', help='Отправить воскресный отчёт в Telegram')
    args = parser.parse_args()
    publish(scan(), args.out, args.send_sunday)
