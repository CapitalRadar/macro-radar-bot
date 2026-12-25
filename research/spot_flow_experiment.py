"""Exploratory spot order-flow + relative-strength test; never sends alerts/orders.
Compare identical price setup with vs without spot buy-flow/relative strength.
Existing forward paper baseline remains unchanged. Historical periods previously
examined for another strategy; these are exploratory, not unseen holdouts.
"""
import bisect
import concurrent.futures
import datetime as dt
import json
import math
import statistics
import time
from dataclasses import dataclass
import spot_backtest as base


@dataclass(frozen=True)
class FlowBar(base.Bar):
    buy_quote: float


def load_flow(symbol,start,end):
    raw=[]
    cursor=start
    while cursor<end:
        for i in range(3):
            try:
                page=base.get_page(symbol,cursor,end)
                break
            except Exception:
                if i==2:
                    raise
                time.sleep(2**i)
        if not isinstance(page,list) or not page:
            raise ValueError(f"{symbol} missing page")
        page=[x for x in page if cursor<=int(x[0])<end and int(x[6])<end]
        if not page or int(page[-1][0])<cursor:
            raise ValueError("non-progressing page")
        raw.extend(page)
        cursor=int(page[-1][0])+base.STEP
    bars=[FlowBar(int(x[0]),*[float(x[i]) for i in (1,2,3,4,7,10)]) for x in raw]
    assert len(bars)==(end-start)//base.STEP and bars[0].t==start and bars[-1].t==end-base.STEP
    assert all(v.t-u.t==base.STEP for u,v in zip(bars,bars[1:]))
    assert all(math.isfinite(x) and x>0 for b in bars for x in (b.o,b.h,b.l,b.c))
    assert all(b.l<=min(b.o,b.c)<=max(b.o,b.c)<=b.h and math.isfinite(b.q) and
               math.isfinite(b.buy_quote) and 0<=b.buy_quote<=b.q+1e-6 for b in bars)
    print("FLOW_DATA",symbol,len(bars))
    return bars


def buy_share(bars):
    q=sum(b.q for b in bars)
    return sum(b.buy_quote for b in bars)/q if q>0 else None


def relative_strength(bars,btc,i):
    # Both series are aligned to the same fully closed 15m candles.
    return (bars[i].c/bars[i-16].c)/(btc[i].c/btc[i-16].c)-1


def make_candidate(data):
    btc=data["BTCUSDT"]
    def candidate(bars,i,one,four,market,mode,stats):
        if i<21:
            return None
        b=bars[i]
        at=b.t+base.STEP
        stats["seen"]+=1
        # A local 4h BTC uptrend, not necessarily a long-term bull market.
        if not base.local_rising(market,at):
            return None
        stats["market"]+=1
        if not base.local_rising(four,at) or not base.local_rising(one,at):
            return None
        stats["coin_trend"]+=1
        j=bisect.bisect_right(one.ends,at)-1
        fast=one.fast[j]
        prev=bars[i-20:i]
        if b.c<=max(x.h for x in prev[-8:]) or b.h<=b.l or (b.c-b.l)/(b.h-b.l)<0.65:
            return None
        stats["trigger"]+=1
        volume=statistics.median(x.q for x in prev)
        if volume<=0 or b.q<1.2*volume:
            return None
        stats["volume"]+=1
        if mode=="flow_rs":
            # 53% of total spot turnover initiated by market buyers over the last hour.
            share=buy_share(bars[i-3:i+1])
            if share is None or share<0.53:
                return None
            stats["flow"]+=1
            if bars is not btc and relative_strength(bars,btc,i)<=0:
                return None
            stats["relative_strength"]+=1
        tr=[max(x.h-x.l,abs(x.h-y.c),abs(x.l-y.c)) for y,x in zip(bars[i-14:i],bars[i-13:i+1])]
        atr=statistics.mean(tr)
        if b.c-fast>4*atr:
            return None
        stats["extension"]+=1
        stop=min(x.l for x in bars[i-5:i+1])-0.15*atr
        risk=(b.c-stop)/b.c
        if not 0.006<=risk<=0.025:
            return None
        stats["risk"]+=1
        target=b.c*(1+max(0.02,2*risk))
        if target/b.c-1>0.050001:
            return None
        return dict(reference=b.c,stop=stop,target=target,score=min(b.q/volume,4))
    return candidate


def run_window(start,end,split,symbols,window):
    with concurrent.futures.ThreadPoolExecutor(max_workers=4) as pool:
        data=dict(zip(symbols,pool.map(lambda s:load_flow(s,start,end),symbols)))
    one={s:base.Trend(b,4) for s,b in data.items()}
    four={s:base.Trend(b,16) for s,b in data.items()}
    original=base.candidate
    try:
        # Same execution/fees/cap of two signals per day as original.
        for mode in ("breakout","price_only","flow_rs"):
            base.candidate=original if mode=="breakout" else make_candidate(data)
            for phase,l,r in [("early",start+12*base.DAY,split),("late",split,end)]:
                trades,stats=base.simulate(data,l,r,four["BTCUSDT"],one,four,mode)
                print("FLOW_RESULT "+json.dumps(dict(window=window,phase=phase,mode=mode,filters=stats,
                            **base.report(trades,(r-l)//base.DAY))))
    finally:
        base.candidate=original


def main():
    # Fixed endpoint, exactly matching original historical tests.
    end=int(dt.datetime(2026,12,24,22,tzinfo=dt.timezone.utc).timestamp()*1000)
    start=end-90*base.DAY
    run_window(start,end,end-30*base.DAY,base.SYMBOLS,"recent_90d")
    old_end=start
    old_start=old_end-180*base.DAY
    run_window(old_start,old_end,old_end-90*base.DAY,[s for s in base.SYMBOLS if s!="HYPEUSDT"],"earlier_180d")


if __name__=="__main__":
    base.self_test()
    bars=[FlowBar(i*base.STEP,100,102,99,101,10,6) for i in range(20)]
    assert buy_share(bars)==0.6
    assert relative_strength(bars,bars,19)==0
    assert buy_share([FlowBar(0,100,102,99,101,0,0)]) is None
    print("FLOW_TEST spot turnover and relative-strength calculations passed")
    main()
