"""Read-only expanded screener; outputs public-data snapshots and virtual journal."""
import concurrent.futures as cf, datetime as dt, json, math, statistics as st, time, urllib.parse, urllib.request
from pathlib import Path
import sys
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
import technical_v2 as v
from spot_context import depth

API="https://data-api.binance.vision/api/v3/"
IDS=dict(BTC="bitcoin",ETH="ethereum",BNB="binancecoin",SOL="solana",HYPE="hyperliquid",ZEC="zcash",XRP="ripple",LINK="chainlink",AVAX="avalanche-2",SUI="sui",TAO="bittensor",AAVE="aave",NEAR="near",RENDER="render-token",INJ="injective-protocol",BP="backpack")
START=int(dt.datetime(2026,12,25,7,tzinfo=dt.timezone.utc).timestamp()*1000)

def req(url,params=None,body=None):
    if params:url+="?"+urllib.parse.urlencode(params)
    r=urllib.request.Request(url,data=json.dumps(body).encode() if body else None,headers={"User-Agent":"MacroRadarResearch/2.0","Content-Type":"application/json"})
    with urllib.request.urlopen(r,timeout=15) as f:return json.load(f)
def safe(label,fn,*a):
    try:return fn(*a)
    except Exception as e:
        print("SOURCE_UNAVAILABLE",label,type(e).__name__,flush=True);return None
def num(x):
    z=float(x)
    if not math.isfinite(z):raise ValueError("nonfinite")
    return z
def recent_ms(t,hours):
    if not -.1<=(time.time()*1000-float(t))/3600000<=hours:raise ValueError("stale")
def caps():
    data=req("https://api.coingecko.com/api/v3/coins/markets",dict(vs_currency="usd",ids=",".join(IDS.values()),per_page=100,sparkline="false"))
    result={}
    for x in data:
        if x["id"] not in IDS.values():continue
        recent_ms(dt.datetime.fromisoformat(x["last_updated"].replace("Z","+00:00")).timestamp()*1000,3)
        cap=num(x["market_cap"])
        if cap>0:result[x["id"]]=cap
    return result
def global_context():
    d=req("https://api.coingecko.com/api/v3/global")["data"];recent_ms(d["updated_at"]*1000,3)
    p=d["market_cap_percentage"];total=num(d["total_market_cap"]["usd"])
    if total<=0:raise ValueError("invalid cap")
    return dict(source="CoinGecko",btc_d=num(p["btc"]),usdt_d=num(p["usdt"]) if "usdt" in p else None,
                total2_usd=total*(1-num(p["btc"])/100),total3_usd=total*(1-(num(p["btc"])+num(p["eth"]))/100),
                # global estimates, not exact TradingView index
                total_market_cap_usd=total,as_of=d["updated_at"])
def events():
    from zoneinfo import ZoneInfo
    east=ZoneInfo("America/New_York");now=dt.datetime.now(dt.timezone.utc)
    # Official published dates checked 25 Dec 2026; expires with paper test.
    # BLS calendar is attempted first, fixed documented dates only as fallback.
    import re
    upcoming=[];source="BLS calendar"
    try:
        url="https://www.bls.gov/schedule/news_release/bls.ics"
        with urllib.request.urlopen(urllib.request.Request(url,headers={"User-Agent":"Mozilla/5.0"}),timeout=15) as r:raw=r.read().decode("utf-8-sig")
        raw=re.sub(r"\r?\n[ \t]","",raw)
        if "BEGIN:VCALENDAR" not in raw:raise ValueError("not calendar")
        for block in raw.split("BEGIN:VEVENT")[1:]:
            title=re.search(r"(?m)^SUMMARY[^:]*:(.*)",block)
            t=re.search(r"(?m)^DTSTART([^:]*):(\d{8}T\d{6}Z?)",block)
            if not title or not t:continue
            label=title.group(1).lower()
            name="CPI" if "consumer price index" in label else "NFP" if "employment situation" in label else None
            if not name:continue
            rawdate=t.group(2);when=dt.datetime.strptime(rawdate.rstrip("Z"),"%Y%m%dT%H%M%S")
            when=when.replace(tzinfo=dt.timezone.utc if rawdate.endswith("Z") else east).astimezone(dt.timezone.utc)
            if now-dt.timedelta(hours=1)<=when<=now+dt.timedelta(days=45):upcoming.append((name,when))
        if not upcoming:raise ValueError("no relevant events")
    except Exception:
        source="BLS official schedule as checked 2026-12-25 (not live)"
        if now.date()<=dt.date(2027,1,24):
            upcoming=[("NFP",dt.datetime(2027,1,8,8,30,tzinfo=east).astimezone(dt.timezone.utc)),("CPI",dt.datetime(2027,1,13,8,30,tzinfo=east).astimezone(dt.timezone.utc))]
    fomc=dt.datetime(2027,1,27,14,tzinfo=east).astimezone(dt.timezone.utc)
    if now.date()<=dt.date(2027,1,24):upcoming.append(("FOMC",fomc))
    return dict(source=source,fomc_source="Federal Reserve revised meeting calendar 2026-11-12",events=[dict(name=n,utc=t.isoformat()) for n,t in sorted(upcoming,key=lambda x:x[1]) if t>=now-dt.timedelta(hours=1)],
                near_event=any(abs((t-now).total_seconds())<=3600 for n,t in upcoming))
def fear():
    x=req("https://api.alternative.me/fng/",dict(limit=1))["data"][0];recent_ms(int(x["timestamp"])*1000,48)
    return dict(value=int(x["value"]),source="Alternative.me",as_of=x["timestamp"])
def hyperliquid():
    meta,ctx=req("https://api.hyperliquid.xyz/info",body={"type":"metaAndAssetCtxs"})
    result={}
    for m,c in zip(meta["universe"],ctx):
        if m["name"] in IDS:
            f,oi,mark=map(num,(c["funding"],c["openInterest"],c["markPx"]))
            if oi>=0 and mark>0:result[m["name"]]=dict(source="Hyperliquid",funding_hourly_pct=f*100,oi_asset=oi,oi_notional_usd=oi*mark)
    return result
def futures(s,end):
    # one public venue; no fallback to invented estimates or other contracts
    root="https://fapi.binance.com"
    def oi():
        a=req(root+"/futures/data/openInterestHist",dict(symbol=s,period="1h",limit=5))
        recent_ms(a[-1]["timestamp"],3)
        return 100*(num(a[-1]["sumOpenInterest"])/num(a[0]["sumOpenInterest"])-1)
    def ratio():
        a=req(root+"/futures/data/globalLongShortAccountRatio",dict(symbol=s,period="1h",limit=1))[-1]
        recent_ms(a["timestamp"],3);return num(a["longShortRatio"])
    def cvd():
        a=req(root+"/fapi/v1/klines",dict(symbol=s,interval="15m",startTime=end-4*v.STEP,endTime=end-1,limit=4))
        if [int(x[0]) for x in a]!=list(range(end-4*v.STEP,end,v.STEP)):raise ValueError("gap")
        q=sum(num(x[7]) for x in a);buy=sum(num(x[10]) for x in a)
        if not 0<=buy<=q or q<=0:raise ValueError("volume")
        return dict(delta_quote=2*buy-q,buy_share_pct=100*buy/q)
    return dict(source="Binance USDT-M",oi_change_4h_pct=safe(s+" OI",oi),long_short_accounts=safe(s+" ratio",ratio),
                futures_flow_1h=safe(s+" futures delta",cvd),liquidations=None)
def bitget_context(s,end):
    root="https://api.bitget.com/api/v3/market/"
    def get(path,params):
        obj=req(root+path,params)
        if obj.get("code")!="00000":raise ValueError("Bitget response")
        recent_ms(obj["requestTime"],.25)
        return obj["data"]
    def oi():
        rows=sorted(get("open-interest-history",dict(symbol=s,period="1h"))["list"],key=lambda x:int(x["timestamp"]))
        rows=[x for x in rows if x["symbol"]==s and int(x["timestamp"])<=end]
        recent_ms(rows[-1]["timestamp"],3)
        if len(rows)<5 or int(rows[-1]["timestamp"])-int(rows[-5]["timestamp"])!=4*3600000:raise ValueError("OI coverage")
        return 100*(num(rows[-1]["openInterest"])/num(rows[-5]["openInterest"])-1)
    def ratio():
        rows=sorted(get("futures-account-long-short",dict(symbol=s,period="1h")),key=lambda x:int(x["ts"]))
        rows=[x for x in rows if int(x["ts"])<=end];recent_ms(rows[-1]["ts"],3)
        return num(rows[-1]["longShortAccountRatio"])
    def flow():
        rows=sorted(get("futures-active-buy-sell",dict(symbol=s,period="1h")),key=lambda x:int(x["ts"]))
        # Timestamp convention is not documented as close; select definitely elapsed hour.
        rows=[x for x in rows if int(x["ts"])+3600000<=end];x=rows[-1];recent_ms(x["ts"],3)
        buy,sell=num(x["buyVolume"]),num(x["sellVolume"])
        if buy<0 or sell<0 or buy+sell<=0:raise ValueError("flow")
        last=rows[-24:];complete=len(last)==24 and all(int(y["ts"])-int(z["ts"])==3600000 for z,y in zip(last,last[1:]))
        return dict(buy_share_pct=100*buy/(buy+sell),delta_reported_units=buy-sell,cvd_24h_reported_units=sum(num(y["buyVolume"])-num(y["sellVolume"]) for y in last) if complete else None,as_of=x["ts"])
    def liq():
        x=get("liquidations",dict(category="USDT-FUTURES",symbol=s,limit=100))
        rows=x["list"];cut=end-3600000
        recent=[r for r in rows if r["symbol"]==s and cut<=int(r["ts"])<end]
        # The exchange documents amount, not universal dollar units. Count observations only.
        return dict(long_count=sum(r["side"]=="buy" for r in recent),short_count=sum(r["side"]=="sell" for r in recent),
                    sample_count=len(rows),potentially_truncated=len(rows)==100 and min(int(r["ts"]) for r in rows)>cut,scope="Bitget reported records only; delays possible")
    result=dict(source="Bitget USDT futures",oi_change_4h_pct=safe(s+" Bitget OI",oi));time.sleep(1.05)
    result["long_short_accounts"]=safe(s+" Bitget ratio",ratio);time.sleep(1.05)
    result["futures_flow_1h"]=safe(s+" Bitget flow",flow);time.sleep(1.05)
    result["liquidations"]=safe(s+" Bitget liquidations",liq)
    return result

def large_trades(symbol):
    # latest aggregate trades only; not full-hour tape
    rows=req(API+"aggTrades",dict(symbol=symbol,limit=500))
    if not rows:return None
    recent_ms(rows[-1]["T"],.25)
    buy=sell=0.;n=0
    for x in rows:
        val=num(x["p"])*num(x["q"])
        if val>=50000:
            n+=1
            if x["m"]:sell+=val
            else:buy+=val
    return dict(sample=len(rows),start_ms=rows[0]["T"],end_ms=rows[-1]["T"],threshold_usdt=50000,n=n,buy_usdt=buy,sell_usdt=sell)
def backpack_reserve(cap):
    root="https://api.mexc.com/api/v3/"
    t=req(root+"ticker/24hr",dict(symbol="BPUSDT"));recent_ms(t["closeTime"],.5)
    if t["symbol"]!="BPUSDT":raise ValueError("wrong market")
    d=req(root+"depth",dict(symbol="BPUSDT",limit=500))
    bids=[tuple(map(num,x)) for x in d["bids"]];asks=[tuple(map(num,x)) for x in d["asks"]]
    if not bids or not asks or not 0<bids[0][0]<asks[0][0]:raise ValueError("invalid book")
    mid=(bids[0][0]+asks[0][0])/2
    return dict(asset="BP",name="Backpack",venue="MEXC BP/USDT",cap=cap,price=num(t["lastPrice"]),volume_24h_usdt=num(t["quoteVolume"]),
                spread_pct=100*(asks[0][0]-bids[0][0])/mid,bid_depth_0_5pct_usdt=sum(p*q for p,q in bids if p>=mid*.995),
                ask_depth_0_5pct_usdt=sum(p*q for p,q in asks if p<=mid*1.005),status="reserve, no validated same-venue strategy")
def ticker(s):
    x=req(API+"ticker/24hr",dict(symbol=s));recent_ms(x["closeTime"],.5)
    if x["symbol"]!=s:raise ValueError("wrong symbol")
    return dict(price=num(x["lastPrice"]),volume_24h_usdt=num(x["quoteVolume"]),change_24h_pct=num(x["priceChangePercent"]))
def get_asset(a,end,cap):
    s=a+"USDT";t=ticker(s);book=depth(s)
    stamp=dt.datetime.fromisoformat(book["book_read_utc"]);recent_ms(stamp.timestamp()*1000,.25)
    reasons=[]
    if cap is None:reasons.append("capitalization unavailable")
    elif cap<500e6:reasons.append("capitalization < $500m")
    if t["volume_24h_usdt"]<5e6:reasons.append("spot volume < $5m")
    if book["spread_pct"]>.2:reasons.append("spread > 0.2%")
    if min(book["bid_depth_0_5pct_usdt"],book["ask_depth_0_5pct_usdt"])<30000:reasons.append("visible depth < $30k")
    if abs(t["change_24h_pct"])>25:reasons.append("extreme 24h movement")
    if reasons and a not in v.CORE:
        return dict(asset=a,symbol=s,ticker=t,book=book,cap=cap,reasons=reasons),None,None
    begin=START-35*v.DAY if a in v.CORE else end-35*v.DAY
    bars=v.load(s,"15m",begin,end)
    daily=v.load(s,"1d",(begin//v.DAY-300)*v.DAY,end//v.DAY*v.DAY,allow_late=True)
    f=v.features(bars,daily)
    five_end=int(time.time()*1000)//300000*300000
    five=v.load(s,"5m",five_end-300*300000,five_end)
    ff=v.Features(five,300000)
    context={str(k):x.summary(x.ix(end)) for k,x in f.items()}
    context["5"]=ff.summary(len(five)-1);context["5"]["as_of"]=five_end
    poc,val,vah=v.profile(five[-288:]);d=f[1440];z=d.ix(end)
    atr_pct=100*d.atr[z]/daily[z].c
    day=[b for b in bars if b.t>=end//v.DAY*v.DAY];vol=sum(b.q for b in bars[-4:]);buy=sum(b.buy for b in bars[-4:])
    if atr_pct<1.5:reasons.append("daily ATR < 1.5%")
    if abs(bars[-1].c/bars[-5].c-1)>.10:reasons.append("extreme 1h movement")
    return dict(asset=a,symbol=s,ticker=t,book=book,cap=cap,reasons=reasons,atr_daily_pct=atr_pct,
                technical=context,session_vwap=v.vwap(day),profile_proxy_24h=dict(poc=poc,val=val,vah=vah,method="5m volume at mean execution price"),
                spot_delta_1h_usdt=2*buy-vol,spot_cvd_24h_usdt=sum(2*x.buy-x.q for x in bars[-96:]),spot_buy_share_pct=100*buy/vol if vol else None,
                book_imbalance=(book["bid_depth_0_5pct_usdt"]-book["ask_depth_0_5pct_usdt"])/(book["bid_depth_0_5pct_usdt"]+book["ask_depth_0_5pct_usdt"]) if book["bid_depth_0_5pct_usdt"]+book["ask_depth_0_5pct_usdt"]>0 else None,
                unlock_calendar=None),bars,f

def fmt(row,btc):
    c=row["candidate"];p=c["reference"];risk=(p-c["stop"])/p
    targets=[]
    for i in range(3):
        t=c["targets"][i] if i<len(c["targets"]) else None
        targets.append(f"Цель {i+1}: {t:.8g} (+{100*(t/p-1):.2f}% до расходов)" if t else f"Цель {i+1}: не подтверждена")
    return "\n".join(["🧪 ВИРТУАЛЬНЫЙ СПОТОВЫЙ СЦЕНАРИЙ (не рекомендация)",row["symbol"],f"Цена закрытия: {p:.8g}",
        f"Зона: {c['entry_low']:.8g}–{c['entry_high']:.8g}",*targets,f"Отмена/стоп: {c['stop']:.8g}",
        f"R:R к T1 до расходов: {(c['target']-p)/(p-c['stop']):.2f}",f"Оценка {c['score']}/100 (не вероятность)",
        "Горизонт: до 48 часов, контроль на закрытии 15m",f"BTC: {btc}",f"Причина: {'ретест' if c['kind']=='retest' else 'пробой'}; тренд 1H/4H, подтверждение объёмом.",
        "Риски: зазор цены, неизвестные разблокировки, комиссии, ограничения данных. Ликвидность снимка не гарантирует исполнение."])

def macro_snapshot():
    from market_data import snapshot
    d=snapshot()
    # Existing verified macro providers, no fabricated historical inputs.
    return json.loads(json.dumps(d,default=lambda x:x.isoformat()))

def main():
    end=int(time.time()*1000)//v.STEP*v.STEP
    if end>START+30*v.DAY+v.DAY:
        print("SCAN_WINDOW_ENDED");return
    cap=safe("market caps",caps) or {};glob=safe("global market",global_context);fg=safe("Fear & Greed",fear)
    hyp=safe("Hyperliquid",hyperliquid) or {};calendar=safe("macro calendar",events)
    # BP = Backpack remains reserve; listing and identity require explicit verification.
    # No automatic substitution if ticker is not listed or identity unknown.
    assets=v.UNIVERSE
    with cf.ThreadPoolExecutor(max_workers=4) as p:
        results=list(p.map(lambda a:safe(a,get_asset,a,end,cap.get(IDS[a])),assets))
    rows={};data={};fs={}
    for a,res in zip(assets,results):
        if res is None:rows[a]=dict(asset=a,reasons=["source unavailable"]);continue
        r,b,f=res;rows[a]=r
        if b is not None:data[r["symbol"]]=b;fs[r["symbol"]]=f
    btc=fs.get("BTCUSDT");eth=fs.get("ETHUSDT")
    phase="unknown"
    if btc and eth:
        x=btc[240];y=eth[240]
        bx=x.ix(end);ey=y.ix(end)
        phase="bullish 4H" if x.trend(bx) and y.trend(ey) else "mixed/bearish 4H"
        if data["BTCUSDT"][-1].c/data["BTCUSDT"][-5].c-1<-.018:phase="BTC rapid drop"
    bp=safe("BP reserve",backpack_reserve,cap.get(IDS["BP"]))
    macro=safe("macro",macro_snapshot)
    print("MARKET_CONTEXT "+json.dumps(dict(as_of=end,phase=phase,global_market=glob,macro=macro,fear_greed=fg,hyperliquid=hyp,
          bp=bp,macro_calendar=calendar,liquidations=None)),flush=True)
    for a,row in rows.items():
        s=a+"USDT";b=data.get(s)
        if b and btc and eth:
            f=fs[s];q=fs["BTCUSDT"][240].b[-31:];k=f[240].b[-31:]
            try:row["correlation_4h_30"]=st.correlation([math.log(z.c/y.c) for y,z in zip(q,q[1:])],[math.log(z.c/y.c) for y,z in zip(k,k[1:])])
            except (ValueError,st.StatisticsError):row["correlation_4h_30"]=None
            row["relative_vs_btc_4h_pct"]=100*(b[-1].c/b[-17].c-data["BTCUSDT"][-1].c/data["BTCUSDT"][-17].c)
            c=v.candidate(s,f,btc,len(b)-1,"structure_only")
            row["candidate"]=c
            row["hyperliquid"]=hyp.get(a)
            if c or a in ("BTC","ETH"):
                row["large_trades"]=safe(s+" tape",large_trades,s)
                row["derivatives"]=bitget_context(s,end)
                if row["derivatives"].get("futures_flow_1h") and row["spot_buy_share_pct"] is not None:
                    row["spot_futures_comparison"]="different venue and possibly different window; no synchronized divergence claim"
                if c and c["score"]>=80 and not row["reasons"] and phase=="bullish 4H" and calendar and not calendar["near_event"]:
                    row["preview"]=fmt(row,phase)
        # no live recommendations: diagnostic only
        print("SCREEN "+json.dumps(row,ensure_ascii=False),flush=True)
    eligible=sorted((r for r in rows.values() if not r["reasons"] and "technical" in r),key=lambda r:(r.get("relative_vs_btc_4h_pct",0),r["ticker"]["volume_24h_usdt"]),reverse=True)
    print("SCREEN_RANK "+json.dumps([r["asset"] for r in eligible]),flush=True)
    if "BTCUSDT" not in data or "ETHUSDT" not in data:raise RuntimeError("BTC/ETH closed candles unavailable")
    # Replay fixed 30-day future period; unchanged pre-registered core only.
    paper_data={s:b for s,b in data.items() if s[:-4] in v.CORE}
    paper_fs={s:f for s,f in fs.items() if s in paper_data}
    journal=[];stats=None
    if end<=START+30*v.DAY and end>START and set(paper_data)=={a+"USDT" for a in v.CORE} and data["BTCUSDT"][0].t<=START:
        journal={};stats={}
        for mode in ("old","old_guard","v2"):
            trades,journal_events,pos=v.simulate(paper_data,paper_fs,START,end,mode,force_end=False)
            journal[mode]=journal_events
            stats[mode]=dict(total=v.statistics(trades,(end-START)/v.DAY),day=v.statistics([t for t in trades if t["exit_time"]>=end-v.DAY],1),
                     week=v.statistics([t for t in trades if t["exit_time"]>=end-7*v.DAY],7),open_position=pos)
        print("V2_PAPER "+json.dumps(stats),flush=True)
    else:print("V2_PAPER waiting or incomplete core coverage",flush=True)
    Path("research-output").mkdir(exist_ok=True)
    out=dict(as_of=end,phase=phase,market=glob,fear_greed=fg,calendar=calendar,macro=macro,hyperliquid=hyp,bp=bp,rank=[r["asset"] for r in eligible],screen=rows,stats=stats,journal=journal)
    Path("research-output/snapshot.json").write_text(json.dumps(out,ensure_ascii=False,indent=2),encoding="utf-8")
    print("SCAN_OK",len(rows),sum(bool(r.get("technical")) for r in rows.values()),"full technical snapshots",flush=True)
if __name__=="__main__":main()
