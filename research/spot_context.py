"""Read-only spot liquidity and flow snapshots for paper research.
No orders, alerts, credentials, or change to the tested entry strategy.
"""
import concurrent.futures
import datetime as dt
import json
import math
import time
import urllib.parse
import urllib.request
import spot_backtest as base
from spot_flow_experiment import load_flow,buy_share,relative_strength

API="https://data-api.binance.vision/api/v3/"


def depth(symbol):
    url=API+"depth?"+urllib.parse.urlencode(dict(symbol=symbol,limit=500))
    with urllib.request.urlopen(urllib.request.Request(url,headers={"User-Agent":"Mozilla/5.0"}),timeout=15) as r:
        data=json.load(r)
    bids=[tuple(map(float,x)) for x in data["bids"]]
    asks=[tuple(map(float,x)) for x in data["asks"]]
    assert bids and asks
    assert all(math.isfinite(p) and p>0 and math.isfinite(q) and q>=0 for p,q in bids+asks)
    bid,ask=bids[0][0],asks[0][0]
    assert 0<bid<ask
    mid=(bid+ask)/2
    low,high=mid*0.995,mid*1.005
    bv=sum(p*q for p,q in bids if p>=low)
    av=sum(p*q for p,q in asks if p<=high)
    return dict(spread_pct=100*(ask-bid)/mid,bid_depth_0_5pct_usdt=bv,ask_depth_0_5pct_usdt=av,
                bid_depth_lower_bound=bids[-1][0]>low,ask_depth_lower_bound=asks[-1][0]<high,
                book_read_utc=dt.datetime.now(dt.timezone.utc).isoformat())


def main():
    end=int(time.time()*1000)//base.STEP*base.STEP
    begin=end-21*base.STEP
    with concurrent.futures.ThreadPoolExecutor(max_workers=4) as pool:
        data=dict(zip(base.SYMBOLS,pool.map(lambda s:load_flow(s,begin,end),base.SYMBOLS)))
        books=dict(zip(base.SYMBOLS,pool.map(depth,base.SYMBOLS)))
    btc=data["BTCUSDT"]
    for s,bars in data.items():
        share=buy_share(bars[-4:])
        assert share is not None
        print("SPOT_CONTEXT "+json.dumps(dict(symbol=s,venue="Binance",
              candle_end_utc=dt.datetime.fromtimestamp(end/1000,dt.timezone.utc).isoformat(),
              buy_share_1h_pct=100*share,net_taker_quote_1h=2*sum(x.buy_quote for x in bars[-4:])-sum(x.q for x in bars[-4:]),
              relative_vs_btc_4h_pct=100*relative_strength(bars,btc,len(bars)-1),**books[s])))


if __name__=="__main__":
    main()
