"""Macro Radar: public market data, no trading access."""
import math
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone, timedelta
from xml.etree import ElementTree as ET
import requests

LOCAL = timezone(timedelta(hours=5))
TREASURY = "https://home.treasury.gov/resource-center/data-chart-center/interest-rates/pages/xml"


def num(value):
    x = float(value)
    if not math.isfinite(x):
        raise ValueError("nonfinite data")
    return x


def recent(timestamp, hours):
    dt = datetime.fromtimestamp(num(timestamp), timezone.utc)
    age = (datetime.now(timezone.utc)-dt).total_seconds()/3600
    if not -0.1 <= age <= hours:
        raise ValueError("stale or future data")
    return dt


def get(url, **params):
    r = requests.get(url, params=params or None, headers={"User-Agent":"Mozilla/5.0"}, timeout=15)
    r.raise_for_status()
    return r


def safe(name, fn, *args):
    try:
        return fn(*args)
    except Exception as e:
        print(f"Данные {name}: {type(e).__name__}")
        return None


def binance(symbol):
    d = get("https://data-api.binance.vision/api/v3/ticker/24hr", symbol=symbol).json()
    if d["symbol"] != symbol or num(d["lastPrice"]) <= 0:
        raise ValueError("wrong market")
    return dict(price=num(d["lastPrice"]), change=num(d["priceChangePercent"]),
                low=num(d["lowPrice"]), high=num(d["highPrice"]),
                stamp=recent(num(d["closeTime"])/1000, 0.5), source="Binance")


def dxy():
    for host in ("query1", "query2"):
        try:
            d = get(f"https://{host}.finance.yahoo.com/v8/finance/chart/DX-Y.NYB",
                    range="5d", interval="1d").json()["chart"]["result"][0]
            m = d["meta"]
            if m["symbol"] != "DX-Y.NYB" or m["instrumentType"] != "INDEX":
                raise ValueError("wrong index")
            price = num(m["regularMarketPrice"])
            if "regularMarketChangePercent" in m:
                change = num(m["regularMarketChangePercent"])
            else:
                closes = [num(x) for x in d["indicators"]["quote"][0]["close"] if x is not None]
                change = 100*(price/closes[-2]-1)
            return dict(price=price, change=change, stamp=recent(m["regularMarketTime"],120),
                        source="Yahoo Finance")
        except Exception as e:
            print(f"DXY {host}: {type(e).__name__}")
    return None


def summarize(series):
    rows = sorted(series.items())
    if not rows:
        return None
    d,v = rows[-1]
    age = (datetime.now(timezone.utc).date()-datetime.fromisoformat(d).date()).days
    if not 0 <= age <= 10:
        return None
    return dict(value=v, date=d, age=age, delta=v-rows[-2][1] if len(rows)>1 else None,
                week=v-rows[-6][1] if len(rows)>=6 else None)


def treasury_rows(kind, fields):
    today = datetime.now(timezone.utc).date()
    prev = today.replace(day=1)-timedelta(days=1)
    result = {key:{} for key in fields}
    months = [today.strftime("%Y%m")]
    if today.day <= 12:
        months.insert(0, prev.strftime("%Y%m"))
    for month in months:
        try:
            root = ET.fromstring(get(TREASURY, data=kind, field_tdr_date_value_month=month).content)
        except Exception as e:
            print(f"{kind} {month}: {type(e).__name__}")
            continue
        for node in root.iter():
            if node.tag.split("}")[-1] != "properties":
                continue
            row = {e.tag.split("}")[-1]:e.text for e in node}
            day = (row.get("NEW_DATE") or "")[:10]
            if not day:
                continue
            for key,col in fields.items():
                try:
                    result[key][day] = num(row[col])
                except (KeyError,ValueError,TypeError):
                    pass
    return result


def yields():
    with ThreadPoolExecutor(max_workers=2) as pool:
        a = pool.submit(treasury_rows,"daily_treasury_yield_curve",{"US10Y":"BC_10YEAR","US3Y":"BC_3YEAR"})
        b = pool.submit(treasury_rows,"daily_treasury_real_yield_curve",{"TIPS":"TC_10YEAR"})
        series = {**a.result(),**b.result()}
    n,r = series["US10Y"],series["TIPS"]
    series["BE"] = {d:n[d]-r[d] for d in n.keys() & r.keys()}
    return {k:summarize(v) for k,v in series.items()}


def dominance():
    try:
        d = get("https://api.coingecko.com/api/v3/global").json()["data"]
        value,stamp,source = num(d["market_cap_percentage"]["btc"]),recent(d["updated_at"],2),"CoinGecko"
        if not 0 < value < 100:
            raise ValueError("invalid share")
    except Exception:
        d = get("https://api.coinpaprika.com/v1/global").json()
        value,stamp,source = num(d["bitcoin_dominance_percentage"]),recent(d["last_updated"],2),"CoinPaprika"
        if not 0 < value < 100:
            raise ValueError("invalid share")
    return dict(value=value,stamp=stamp,source=source)


def baskets():
    rows = get("https://api.coingecko.com/api/v3/coins/markets", vs_currency="usd",
               order="market_cap_desc", per_page=125, page=1, sparkline="false").json()
    if len(rows)!=125 or len({x["id"] for x in rows})!=125:
        raise ValueError("incomplete universe")
    rows.sort(key=lambda x:num(x["market_cap"]),reverse=True)
    stamps = []
    for row in rows:
        if num(row["market_cap"])<=0:
            raise ValueError("invalid capitalization")
        stamps.append(recent(datetime.fromisoformat(row["last_updated"].replace("Z","+00:00")).timestamp(),3))
    def basket(items):
        cap = sum(num(x["market_cap"]) for x in items)
        try:
            prevs = [num(x["market_cap"])-num(x["market_cap_change_24h"]) for x in items]
            if any(x<=0 for x in prevs):
                raise ValueError("invalid prior cap")
            ch = 100*(cap/sum(prevs)-1)
        except (ValueError, KeyError, TypeError):
            ch = None
        return dict(value=cap,change=ch)
    ex = [x for x in rows if x["id"] not in ("bitcoin","ethereum")]
    if len(ex)!=123:
        raise ValueError("missing BTC or ETH")
    all_cap = basket(rows)
    btc_row = next(x for x in rows if x["id"]=="bitcoin")
    share = 100*num(btc_row["market_cap"])/all_cap["value"]
    share_delta = None
    if all_cap["change"] is not None:
        try:
            prev_btc = num(btc_row["market_cap"])-num(btc_row["market_cap_change_24h"])
            prev_all = all_cap["value"]/(1+all_cap["change"]/100)
            if prev_btc>0 and prev_all>0:
                share_delta = share-100*prev_btc/prev_all
        except (ValueError,TypeError,KeyError):
            pass
    return dict(total3=basket(ex),others=basket(rows[10:]),stamp=min(stamps),share_delta=share_delta)


def snapshot():
    with ThreadPoolExecutor(max_workers=7) as pool:
        jobs = {"btc":pool.submit(safe,"BTC/USDT",binance,"BTCUSDT"),
                "eth":pool.submit(safe,"ETH/USDT",binance,"ETHUSDT"),
                "ethbtc":pool.submit(safe,"ETH/BTC",binance,"ETHBTC"),
                "dxy":pool.submit(safe,"DXY",dxy),
                "yields":pool.submit(safe,"облигации",yields),
                "dominance":pool.submit(safe,"BTC.D",dominance),
                "baskets":pool.submit(safe,"альткоины",baskets)}
        return {name:job.result() for name,job in jobs.items()}


def format_report(s):
    def stamp(v):
        return v["stamp"].astimezone(LOCAL).strftime("%d.%m %H:%M")
    def quote(v,label,decimals):
        if not v:
            return f"{label}: данные недоступны"
        return f"{label}: {v['price']:,.{decimals}f} | {v['change']:+.2f}%\n   {v['source']}, {stamp(v)}"
    lines = ["💰 <b>Крипторынок (24ч)</b>",quote(s["btc"],"BTC/USDT",0),quote(s.get("eth"),"ETH/USDT",2),quote(s["ethbtc"],"ETH/BTC",6)]
    dom = s["dominance"]
    lines.append(f"BTC.D: {dom['value']:.2f}% ({dom['source']}, {stamp(dom)})" if dom else "BTC.D: данные недоступны")
    b = s["baskets"]
    if b:
        for key,label in (("total3","Без BTC/ETH (аналог TOTAL3)"),("others","Без топ-10 (аналог OTHERS)")):
            v = b[key]
            ch = f" | {v['change']:+.2f}% за 24ч" if v["change"] is not None else ""
            lines.append(f"{label}: {v['value']/1e9:,.1f} млрд USD{ch}")
        if b["share_delta"] is not None:
            lines.append(f"Доля BTC в топ-125: {b['share_delta']:+.2f} п.п. за 24ч")
        lines.append(f"CoinGecko: топ-125 (текущий состав), {stamp(b)}. Расчётные аналоги, не индексы TradingView.")
    else:
        lines.append("TOTAL3 / OTHERS: данные недоступны")
    lines += ["","🏛 <b>Макроэкономика</b>",quote(s["dxy"],"DXY (изменение за сессию)",2)]
    rates = s["yields"] or {}
    for key,label in (("US10Y","US10Y (10 лет)"),("US3Y","US3Y (3 года)"),("TIPS","Реальная доходность 10Y"),("BE","Инфляционные ожидания 10Y*")):
        r = rates.get(key)
        if not r:
            lines.append(f"{label}: данные недоступны")
            continue
        ch = f" | {round(r['delta']*100):+d} б.п. к пред. дню" if r["delta"] is not None else ""
        week = f"; {round(r['week']*100):+d} б.п. за 5 сессий" if r["week"] is not None else ""
        lines.append(f"{label}: {r['value']:.2f}%{ch}{week} ({datetime.fromisoformat(r['date']).strftime('%d.%m')})")
    if any(rates.values()):
        lines.append("Минфин США: последние дневные данные. *Разница US10Y и TIPS; 1 б.п. = 0,01 п.п.")
    d,n,r = s["dxy"],rates.get("US10Y"),rates.get("TIPS")
    lines.append("\n⚖️ <b>Оценка фона</b>")
    if d and n and r and n["age"]<=4 and r["age"]<=4 and n["date"]==r["date"] and n["week"] is not None and r["week"] is not None:
        signs = [d["change"],n["week"],r["week"]]
        if all(x<0 for x in signs):
            lines.append("🟢 Доллар и доходности снижаются: фон для риска улучшается.")
        elif all(x>0 for x in signs):
            lines.append("🔴 Доллар и доходности растут: давление на риск.")
        else:
            lines.append("🟡 Смешанная динамика доллара и доходностей.")
        lines.append("DXY: дневное изменение; доходности: за 5 сессий.")
    else:
        lines.append("⚪ Недостаточно сопоставимых макроданных для оценки.")
    btc,eth = s["btc"],s["ethbtc"]
    if btc and eth and b and b["others"]["change"] is not None:
        if eth["change"]>0 and b["others"]["change"]>btc["change"] and b["others"]["change"]>0 and b["share_delta"] is not None and b["share_delta"]<0:
            lines.append("Альткоины опережают BTC, его доля в топ-125 снижается. Суточный сигнал, не подтверждение альтсезона.")
        elif eth["change"]<0 and b["others"]["change"]<btc["change"]:
            lines.append("Альткоины отстают от BTC за сутки.")
        else:
            lines.append("Однозначной ротации в альткоины за сутки не видно.")
    lines.append('Графики: <a href="https://www.tradingview.com/symbols/BTC.D/">BTC.D</a> | <a href="https://www.tradingview.com/symbols/TOTAL3/">TOTAL3</a> | <a href="https://www.tradingview.com/symbols/OTHERS/">OTHERS</a>')
    lines.append("Это обзор рынка, не сигнал на сделку.")
    return "\n".join(lines)
