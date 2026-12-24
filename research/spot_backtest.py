"""Research-only long spot backtest. No credentials, execution, or messages.

Data: closed Binance 15m candles. 1h and 4h derived without lookahead.
One fixed strategy, not optimized. Latest 30 days are a separate period,
not a pristine out-of-sample test (universe picked with recent data).
"""
import argparse
import bisect
import concurrent.futures
from collections import Counter
import datetime as dt
import json
import math
import statistics
import time
import urllib.parse
import urllib.request
from dataclasses import dataclass

STEP = 900_000
DAY = 86_400_000
SYMBOLS = ["BTCUSDT","ETHUSDT","BNBUSDT","HYPEUSDT","ZECUSDT","NEARUSDT","SOLUSDT"]
LOCAL = dt.timezone(dt.timedelta(hours=5))
FEE = 0.001
SLIP = 0.0005
MAX_BARS = 192
BASE = "https://data-api.binance.vision/api/v3/klines"


@dataclass(frozen=True)
class Bar:
    t: int
    o: float
    h: float
    l: float
    c: float
    q: float


def get_page(symbol, start, end):
    params = urllib.parse.urlencode(dict(symbol=symbol,interval="15m",startTime=start,
                                         endTime=end-1,limit=1000))
    with urllib.request.urlopen(urllib.request.Request(BASE+"?"+params,
                                      headers={"User-Agent":"Mozilla/5.0"}),timeout=20) as r:
        return json.load(r)


def load(symbol, start, end):
    raw = []
    cursor = start
    while cursor < end:
        for i in range(3):
            try:
                page = get_page(symbol,cursor,end)
                break
            except Exception:
                if i==2:
                    raise
                time.sleep(2**i)
        if not isinstance(page,list) or not page:
            raise ValueError(f"{symbol} missing page at {cursor}")
        page = [x for x in page if cursor<=int(x[0])<end and int(x[6])<end]
        if not page or int(page[-1][0])<cursor:
            raise ValueError("non-progressing page")
        raw.extend(page)
        cursor = int(page[-1][0])+STEP
    bars = [Bar(int(x[0]),*[float(x[i]) for i in (1,2,3,4,7)]) for x in raw]
    expected = (end-start)//STEP
    assert len(bars)==expected and bars[0].t==start and bars[-1].t==end-STEP, (symbol,len(bars),expected)
    assert all(v.t-u.t==STEP for u,v in zip(bars,bars[1:])), symbol
    assert all(math.isfinite(x) and x>0 for b in bars for x in (b.o,b.h,b.l,b.c)), symbol
    assert all(b.l<=min(b.o,b.c)<=max(b.o,b.c)<=b.h and b.q>=0 for b in bars),symbol
    print(f"DATA {symbol} {len(bars)} closed 15m bars")
    return bars


def aggregate(bars, size):
    groups=[]
    span=size*STEP
    for i in range(len(bars)-size+1):
        if bars[i].t%span:
            continue
        chunk=bars[i:i+size]
        if chunk[-1].t+STEP!=chunk[0].t+span:
            continue
        groups.append(Bar(chunk[0].t,chunk[0].o,max(b.h for b in chunk),
                          min(b.l for b in chunk),chunk[-1].c,sum(b.q for b in chunk)))
    return groups


def ema(values, n):
    a=2/(n+1)
    result=[]
    prev=None
    for v in values:
        prev=v if prev is None else a*v+(1-a)*prev
        result.append(prev)
    return result


class Trend:
    def __init__(self,bars,size):
        self.bars=aggregate(bars,size)
        self.ends=[b.t+size*STEP for b in self.bars]
        closes=[b.c for b in self.bars]
        self.fast=ema(closes,20)
        self.slow=ema(closes,50)
    def value(self,at):
        i=bisect.bisect_right(self.ends,at)-1
        if i<75:
            return False,None
        yes=self.bars[i].c>self.fast[i]>self.slow[i] and self.fast[i]>self.fast[i-3]
        return yes,self.fast[i]


def local_rising(trend,at):
    i=bisect.bisect_right(trend.ends,at)-1
    return i>=75 and trend.bars[i].c>trend.fast[i] and trend.fast[i]>trend.fast[i-3]


def candidate(bars,i,one,four,market,mode,stats):
    if i<21:
        return None
    b=bars[i]
    at=b.t+STEP
    stats["seen"]+=1
    if not (market.value(at)[0] if mode=="breakout" else local_rising(market,at)):
        return None
    stats["market"]+=1
    if not (four.value(at)[0] if mode=="breakout" else local_rising(four,at)):
        return None
    stats["coin_4h"]+=1
    up,fast=one.value(at)
    if not up:
        return None
    stats["coin_1h"]+=1
    prev=bars[i-20:i]
    if mode=="breakout":
        if b.c<=max(x.h for x in prev):
            return None
    else:
        # Reclaim a short consolidation after a dip toward the 1h trend.
        if b.c<=max(x.h for x in prev[-3:]) or min(x.l for x in prev[-8:])>fast*1.004:
            return None
    stats["trigger"]+=1
    volume=statistics.median(x.q for x in prev)
    if volume<=0 or b.q<(1.3 if mode=="breakout" else 1.15)*volume:
        return None
    stats["volume"]+=1
    tr=[max(x.h-x.l,abs(x.h-y.c),abs(x.l-y.c)) for y,x in zip(bars[i-14:i],bars[i-13:i+1])]
    atr=statistics.mean(tr)
    if b.c-fast>(3 if mode=="breakout" else 4)*atr:
        return None
    stats["extension"]+=1
    stop=min(x.l for x in bars[i-7:i+1])-0.15*atr
    risk=(b.c-stop)/b.c
    if not 0.006<=risk<=0.025:
        return None
    stats["risk"]+=1
    target=b.c*(1+max(0.02,2*risk))
    if target/b.c-1>0.050001:
        return None
    return {"reference":b.c,"stop":stop,"target":target,"score":min(b.q/volume,4)}


def exit_at(bar,position,forced=False):
    """Stop wins if both touched in one candle; include adverse gap."""
    stop,target=position["stop"],position["target"]
    if bar.o<=stop:
        return bar.o*(1-SLIP),"stop_gap"
    if bar.l<=stop:
        return stop*(1-SLIP),"stop"
    if bar.h>=target:
        return target*(1-SLIP),"target"
    if forced:
        return bar.c*(1-SLIP),"timeout"
    return None


def local_day(ms):
    return dt.datetime.fromtimestamp(ms/1000,LOCAL).date().isoformat()


def simulate(data,begin,end,market,one,four,mode,force_end=True):
    stats=Counter()
    timeline=data["BTCUSDT"]
    position=pending=None
    trades=[]
    day_count={}
    for i,b in enumerate(timeline):
        if b.t<begin or b.t>=end:
            continue
        day=local_day(b.t)
        if pending:
            sym,c=pending
            entry=data[sym][i].o*(1+SLIP)
            stop,target=c["stop"],c["target"]
            rr=((target-entry)/entry-2*(FEE+SLIP))/((entry-stop)/entry+2*(FEE+SLIP)) if entry>stop else -1
            if (day_count.get(day,0)<2 and abs(entry/c["reference"]-1)<=0.0025
                and stop<entry<target and rr>=1.5):
                position=dict(symbol=sym,entry=entry,stop=stop,target=target,index=i,time=b.t)
                day_count[day]=day_count.get(day,0)+1
            pending=None
        if position:
            result=exit_at(data[position["symbol"]][i],position,
                           i-position["index"]+1>=MAX_BARS or (force_end and b.t+STEP>=end))
            if result:
                price,why=result
                entry=position["entry"]
                net=(price*(1-FEE)-entry*(1+FEE))/(entry*(1+FEE))
                risk=(entry-position["stop"])/entry
                trades.append(dict(symbol=position["symbol"],net=net,r=net/risk,why=why,time=position["time"]))
                position=None
        if not position and b.t+STEP<end and day_count.get(local_day(b.t+STEP),0)<2:
            candidates=[]
            for sym,bars in data.items():
                c=candidate(bars,i,one[sym],four[sym],market,mode,stats)
                if c:
                    candidates.append((c["score"],sym,c))
            if candidates:
                _,sym,c=max(candidates,key=lambda x:(x[0],x[1]))
                pending=(sym,c)
    stats['open_positions']=int(position is not None)
    return trades,dict(stats)


def report(trades,days):
    if not trades:
        return {"trades":0,"days":days}
    nets=[t["net"] for t in trades]
    rs=[t["r"] for t in trades]
    win=[x for x in nets if x>0]
    loss=[-x for x in nets if x<0]
    cum=peak=dd=0
    for r in rs:
        cum+=r
        peak=max(peak,cum)
        dd=max(dd,peak-cum)
    return dict(trades=len(trades),days=days,signal_days=len({local_day(t["time"]) for t in trades}),
                win_pct=round(100*len(win)/len(trades),2),avg_net_pct=round(100*statistics.mean(nets),3),
                profit_factor=round(sum(win)/sum(loss),3) if loss else None,
                total_R=round(sum(rs),2),max_drawdown_R=round(dd,2),
                by_symbol={s:{"n":len(sub),"avg_net_pct":round(100*statistics.mean(t["net"] for t in sub),3)}
                           for s in SYMBOLS if (sub:=[t for t in trades if t["symbol"]==s])})


def derivatives_context():
    # Informational only: current venue snapshot, not an input into historical tests.
    try:
        req=urllib.request.Request("https://api.hyperliquid.xyz/info",
            data=json.dumps({"type":"metaAndAssetCtxs"}).encode(),
            headers={"Content-Type":"application/json","User-Agent":"Mozilla/5.0"})
        with urllib.request.urlopen(req,timeout=15) as response:
            meta,contexts=json.load(response)
        included={s[:-4] for s in SYMBOLS}
        for m,c in zip(meta["universe"],contexts):
            if m["name"] not in included:
                continue
            funding,oi,mark=[float(c[k]) for k in ("funding","openInterest","markPx")]
            if not all(math.isfinite(x) for x in (funding,oi,mark)) or oi<0 or mark<=0:
                continue
            print("DERIVATIVE "+json.dumps(dict(venue="Hyperliquid",asset=m["name"],
                    as_of=dt.datetime.now(dt.timezone.utc).isoformat(),funding_hourly_pct=100*funding,
                    open_interest_asset=oi,open_interest_notional_usd=oi*mark)))
    except Exception as e:
        print("DERIVATIVE unavailable",type(e).__name__)


def main(historical=False,paper=False):
    end=int(time.time()*1000)//STEP*STEP
    if historical:
        end-=90*DAY
    if paper:
        paper_start=int(dt.datetime(2026,12,25,tzinfo=dt.timezone.utc).timestamp()*1000)
        stop=paper_start+30*DAY
        if end>stop+DAY:
            print('PAPER collection window ended; no new processing')
            return
        end=min(end,stop)
        if end<=paper_start:
            print('PAPER waiting for first closed candle')
            derivatives_context()
            return
        start=paper_start-15*DAY
    else:
        start=end-(180 if historical else 90)*DAY
    symbols=[s for s in SYMBOLS if not historical or s!='HYPEUSDT']
    with concurrent.futures.ThreadPoolExecutor(max_workers=4) as pool:
        data=dict(zip(symbols,pool.map(lambda s:load(s,start,end),symbols)))
    one={s:Trend(b,4) for s,b in data.items()}
    four={s:Trend(b,16) for s,b in data.items()}
    market=four["BTCUSDT"]
    if paper:
        trades,stats=simulate(data,paper_start,end,market,one,four,'breakout',force_end=False)
        print('PAPER_RESULT '+json.dumps(dict(as_of=dt.datetime.fromtimestamp(end/1000,dt.timezone.utc).isoformat(),filters=stats,**report(trades,(end-paper_start)/DAY))))
        derivatives_context()
        return
    # First 12 days warm-up. Two non-overlapping evaluation periods.
    boundary=end-(90 if historical else 30)*DAY
    for mode in ("breakout","pullback"):
        for name,l,r in [("early",start+12*DAY,boundary),("recent",boundary,end)]:
            trades,stats=simulate(data,l,r,market,one,four,mode)
            print("RESULT "+json.dumps(dict(strategy=mode,period=name,from_utc=dt.datetime.fromtimestamp(l/1000,dt.timezone.utc).isoformat(),
                                           to_utc=dt.datetime.fromtimestamp(r/1000,dt.timezone.utc).isoformat(),
                                           filters=stats,**report(trades,(r-l)//DAY))))


def self_test():
    p=dict(stop=95,target=110)
    assert exit_at(Bar(0,100,111,94,105,1),p)[1]=="stop"
    assert exit_at(Bar(0,92,96,90,94,1),p)[1]=="stop_gap"
    assert exit_at(Bar(0,100,111,96,105,1),p)[1]=="target"
    assert exit_at(Bar(0,100,105,96,103,1),p) is None
    x=[Bar(i*STEP,100,102,99,101,1) for i in range(5)]
    a=aggregate(x,4)
    assert len(a)==1 and a[0].q==4
    t=Trend(x,4)
    assert not t.value(4*STEP-1)[0] and bisect.bisect_right(t.ends,4*STEP-1)==0
    print("TEST conservative exits, closed-candle aggregation passed")


if __name__=="__main__":
    parser=argparse.ArgumentParser()
    parser.add_argument('--historical',action='store_true',help='Earlier non-overlapping six-symbol window; HYPE unavailable on Binance then')
    parser.add_argument('--paper',action='store_true',help='Forward paper evaluation, no orders or messages')
    args=parser.parse_args()
    if args.historical and args.paper:
        parser.error('Choose one mode')
    self_test()
    main(args.historical,args.paper)
