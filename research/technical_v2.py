"""Read-only, causal technical research. No trading or Telegram calls.
All dates UTC; source Binance spot. Scores are heuristic, not probabilities.
"""
import argparse, bisect, concurrent.futures as cf, datetime as dt, json, math, statistics as st, time
from dataclasses import dataclass
import spot_backtest as old
STEP=old.STEP; DAY=old.DAY
UNIVERSE="BTC ETH BNB SOL HYPE ZEC XRP LINK AVAX SUI TAO AAVE NEAR RENDER INJ".split()
CORE="BTC ETH BNB SOL ZEC NEAR".split()
END=int(dt.datetime(2026,12,25,tzinfo=dt.timezone.utc).timestamp()*1000)

@dataclass(frozen=True)
class Bar(old.Bar):
    v:float
    buy:float

def page(symbol, interval, start, end):
    import urllib.request, urllib.parse
    url=old.BASE+"?"+urllib.parse.urlencode(dict(symbol=symbol,interval=interval,startTime=start,endTime=end-1,limit=1000))
    for attempt in range(3):
        try:
            with urllib.request.urlopen(urllib.request.Request(url,headers={"User-Agent":"Mozilla/5.0"}),timeout=20) as r:
                return json.load(r)
        except Exception:
            if attempt==2: raise
            time.sleep(2**attempt)

def load(symbol, interval, start, end, allow_late=False):
    span={"5m":300000,"15m":STEP,"1d":DAY}[interval]
    assert start%span==end%span==0
    out=[]; cursor=start
    while cursor<end:
        raw=page(symbol,interval,cursor,end)
        if not isinstance(raw,list) or not raw: raise ValueError(f"{symbol} missing {interval} candle")
        for x in raw:
            t=int(x[0])
            if not cursor<=t<end or int(x[6])!=t+span-1: raise ValueError("invalid timestamps")
            b=Bar(t,*[float(x[k]) for k in (1,2,3,4,7,5,10)])
            if not all(math.isfinite(z) for z in (b.o,b.h,b.l,b.c,b.q,b.v,b.buy)) or not (0<b.l<=min(b.o,b.c)<=max(b.o,b.c)<=b.h and 0<=b.buy<=b.q*1.000001 and b.v>=0): raise ValueError("invalid OHLCV")
            if out and t!=out[-1].t+span: raise ValueError("gap")
            out.append(b)
        cursor=out[-1].t+span
    if not out or out[-1].t!=end-span or (not allow_late and out[0].t!=start): raise ValueError("incomplete coverage")
    return out

def aggregate(bars,size):
    span=size*STEP; out=[]
    for i,b in enumerate(bars):
        if b.t%span or i+size>len(bars): continue
        a=bars[i:i+size]
        if a[-1].t+STEP!=b.t+span: continue
        out.append(Bar(b.t,b.o,max(x.h for x in a),min(x.l for x in a),a[-1].c,sum(x.q for x in a),sum(x.v for x in a),sum(x.buy for x in a)))
    return out

def wilder(xs,n):
    out=[None]*len(xs)
    if len(xs)<n:return out
    out[n-1]=st.mean(xs[:n])
    for i in range(n,len(xs)):out[i]=(out[i-1]*(n-1)+xs[i])/n
    return out

def vwap(bars):
    v=sum(b.v for b in bars)
    return sum(b.q for b in bars)/v if v>0 else None

def profile(bars,bins=32):
    """Candle approximation using base volume at average execution price; not tick profile."""
    lo=min(x.l for x in bars);hi=max(x.h for x in bars)
    if hi==lo:return [lo,lo,hi]
    width=(hi-lo)/bins; weights=[0.0]*bins
    for b in bars:
        if b.v>0:
            k=min(bins-1,max(0,int((b.q/b.v-lo)/width)));weights[k]+=b.v
    if sum(weights)<=0:return [None]*3
    k=max(range(bins),key=lambda j:weights[j]);a=z=k;total=weights[k]
    while total<.7*sum(weights):
        if z+1<bins and (a==0 or weights[z+1]>weights[a-1]):z+=1;total+=weights[z]
        elif a>0:a-=1;total+=weights[a]
        else:break
    return [lo+(k+.5)*width,lo+a*width,lo+(z+1)*width]

class Features:
    def __init__(self,bars,span):
        self.b=bars;self.ends=[b.t+span for b in bars]
        c=[b.c for b in bars];self.e={n:old.ema(c,n) for n in (20,50,100,200)}
        self.macd=[a-b for a,b in zip(old.ema(c,12),old.ema(c,26))]
        self.macds=old.ema(self.macd,9)
        dif=[0]+[b.c-a.c for a,b in zip(bars,bars[1:])]
        gain=wilder([max(0,x) for x in dif],14);loss=wilder([max(0,-x) for x in dif],14)
        self.rsi=[None if g is None else 50 if g==l==0 else 100 if l==0 else 100-100/(1+g/l) for g,l in zip(gain,loss)]
        tr=[bars[0].h-bars[0].l];plus=[0];minus=[0];self.obv=[0.]
        for a,b in zip(bars,bars[1:]):
            tr.append(max(b.h-b.l,abs(b.h-a.c),abs(b.l-a.c)))
            up=b.h-a.h;down=a.l-b.l;plus.append(up if up>max(0,down) else 0);minus.append(down if down>max(0,up) else 0)
            self.obv.append(self.obv[-1]+(b.v if b.c>a.c else -b.v if b.c<a.c else 0))
        self.atr=wilder(tr,14);p=wilder(plus,14);m=wilder(minus,14)
        self.di=[(100*x/a,100*y/a) if a and a>0 else (0,0) for x,y,a in zip(p,m,self.atr)]
        dx=[100*abs(x-y)/(x+y) if x+y else 0 for x,y in self.di]
        self.adx=[None]*13+wilder(dx[13:],14)
        self.high=[];self.low=[];self.structure=[];self.sweep=[];self.fvg=[]
        hs=[];ls=[];direction=0
        for i,b in enumerate(bars):
            j=i-2
            if j>=2:
                window=bars[j-2:j+3]
                if all(bars[j].h>x.h for k,x in enumerate(window) if k!=2):hs.append(j)
                if all(bars[j].l<x.l for k,x in enumerate(window) if k!=2):ls.append(j)
            h=bars[hs[-1]].h if hs else None;l=bars[ls[-1]].l if ls else None
            event=None;sweep=None
            if i:
                # only a close crossing a confirmed pivot, never a future pivot
                if h and bars[i-1].c<=h<b.c:
                    event="CHoCH_UP" if direction<0 else "BOS_UP";direction=1
                elif l and bars[i-1].c>=l>b.c:
                    event="CHoCH_DOWN" if direction>0 else "BOS_DOWN";direction=-1
                if h and b.h>h>b.c:sweep="HIGH_SWEEP"
                elif l and b.l<l<b.c:sweep="LOW_SWEEP"
            self.high.append(tuple(hs[-12:]));self.low.append(tuple(ls[-12:]));self.structure.append(event);self.sweep.append(sweep)
            self.fvg.append("UP" if i>=2 and b.l>bars[i-2].h else "DOWN" if i>=2 and b.h<bars[i-2].l else None)
    def ix(self,at):return bisect.bisect_right(self.ends,at)-1
    def trend(self,i,n=20):
        if i<max(n*2,3):return False
        return self.b[i].c>self.e[n][i]>self.e[n][i-3]
    def summary(self,i):
        b=self.b[i];hs=self.high[i];ls=self.low[i]
        div=None
        if len(ls)>=2:
            a,z=ls[-2:];ra,rz=self.rsi[a],self.rsi[z]
            if ra is not None and rz is not None and self.b[z].l<self.b[a].l and rz>ra:div="BULL"
        if len(hs)>=2:
            a,z=hs[-2:];ra,rz=self.rsi[a],self.rsi[z]
            if ra is not None and rz is not None and self.b[z].h>self.b[a].h and rz<ra:div="BEAR" if div is None else "MIXED"
        anchor=ls[-1] if ls else None
        recent=self.b[max(0,i-20):i]
        med=st.median(x.q for x in recent) if recent else 0
        # Diagnostic proxies, not proof of institutional buying/selling.
        block=None
        for j in range(i,max(0,i-48),-1):
            if self.structure[j] in ("BOS_UP","CHoCH_UP","BOS_DOWN","CHoCH_DOWN"):
                up=self.structure[j].endswith("UP")
                for k in range(j-1,max(-1,j-9),-1):
                    x=self.b[k]
                    if (up and x.c<x.o) or (not up and x.c>x.o):
                        valid=all(y.c>=x.l for y in self.b[j:i+1]) if up else all(y.c<=x.h for y in self.b[j:i+1])
                        if valid:block=dict(direction="UP" if up else "DOWN",low=x.l,high=x.h,origin=x.t)
                        break
                break
        range_pct=100*(max(x.h for x in recent)-min(x.l for x in recent))/b.c if recent else None
        flow_bias="unclassified"
        if range_pct is not None and self.atr[i] and range_pct<100*self.atr[i]/b.c*4:
            flow_bias="compressed range with positive OBV" if self.obv[i]>self.obv[max(0,i-20)] else "compressed range with negative OBV"
        return dict(close=b.c,ema={str(n):self.e[n][i] if i>=n-1 else None for n in self.e},rsi=self.rsi[i],divergence=div,
                    macd_hist=self.macd[i]-self.macds[i],atr=self.atr[i],adx=self.adx[i],obv_delta=self.obv[i]-self.obv[max(0,i-10)],
                    structure=self.structure[i],sweep=self.sweep[i],fvg=self.fvg[i],order_block_proxy=block,range_flow_proxy=flow_bias,relative_volume=b.q/med if med else None,
                    support=self.b[ls[-1]].l if ls else None,resistance=self.b[hs[-1]].h if hs else None,
                    anchored_vwap=vwap(self.b[anchor:i+1]) if anchor is not None else None)

def features(bars,daily):
    return {15:Features(bars,STEP),60:Features(aggregate(bars,4),4*STEP),240:Features(aggregate(bars,16),16*STEP),1440:Features(daily,DAY)}

def candidate(sym, f, btc, i, variant):
    a=f[15];b=a.b[i];at=b.t+STEP
    h=f[60];k=h.ix(at);four=f[240];j=four.ix(at)
    d=f[1440];z=d.ix(at);m=btc[240];u=m.ix(at);bm=btc[15];bi=bm.ix(at)
    if i<100 or k<100 or j<100 or u<100 or bi<16 or z<40:return None
    # hard veto: rapid BTC drawdown, descending 4H market and local trend
    if bm.b[bi].c/bm.b[bi-4].c-1<-.018 or bm.b[bi].c/bm.b[bi-16].c-1<-.035:return None
    if not m.trend(u) or not four.trend(j) or not h.trend(k):return None
    if not h.e[20][k]>h.e[50][k]:return None
    prev=a.b[i-20:i];vol=st.median(x.q for x in prev)
    if vol<=0 or b.q<1.2*vol:return None
    # confirmed pivot breakout or break/retest; recent BOS must remain intact
    event=a.structure[i] in ("BOS_UP","CHoCH_UP")
    levels=a.high[i-1]
    level=a.b[levels[-1]].h if levels else None
    retest=False
    if level:
        for t in range(i-6,i):
            if a.structure[t] in ("BOS_UP","CHoCH_UP") and a.b[t].c>level and min(x.c for x in a.b[t+1:i+1])>=level*.998:
                retest=b.l<=level*1.003 and b.c>level and b.c>b.o
                if retest:break
    if not(event or retest):return None
    atr=a.atr[i];stop=min(x.l for x in a.b[i-7:i+1])-.15*atr
    risk=(b.c-stop)/b.c
    if not .006<=risk<=.025 or b.c-h.e[20][k]>4*atr:return None
    # Targets from known 4H pivots, with a volatility projection only if no overhead pivot.
    resist=sorted(set(four.b[p].h for p in four.high[j] if four.b[p].h>b.c))
    if resist and resist[0]<b.c+max(.02*b.c,2*(b.c-stop)):return None
    targets=[]
    for target in resist:
        if target<=b.c*1.12:targets.append(target)
    daily_atr=d.atr[z]
    if not targets and daily_atr:
        target=b.c+daily_atr
        if target>=b.c+max(.02*b.c,2*(b.c-stop)) and target<=b.c*1.12:targets.append(target)
    if not targets:return None
    target=targets[0]
    # independent-ish families, not a probability; no duplicate points for MACD/EMA.
    # score only from closed bars, score threshold fixed before test
    utc_start=b.t//DAY*DAY;start=bisect.bisect_left(a.ends,utc_start+STEP)
    vw=vwap(a.b[start:i+1]);pp,mm=h.di[k]
    delta=2*sum(x.buy for x in a.b[i-3:i+1])-sum(x.q for x in a.b[i-3:i+1])
    rel=b.c/a.b[i-16].c-bm.b[bi].c/bm.b[bi-16].c if sym!="BTCUSDT" else 0
    components=dict(market=20,trend=20,structure=15,volume=10,
                    momentum=10 if h.adx[k] is not None and h.adx[k]>=20 and pp>mm and 50<=h.rsi[k]<=72 else 0,
                    value=10 if vw and b.c>vw and d.trend(z) else 0,
                    demand=10 if delta>0 and h.obv[k]>h.obv[k-5] else 0,
                    relative=5 if rel>0 or sym=="BTCUSDT" else 0)
    score=sum(components.values())
    if variant=="v2" and score<80:return None
    if variant=="v2_90" and score<90:return None
    return dict(reference=b.c,stop=stop,target=target,targets=targets[:3],score=score,components=components,kind="retest" if retest else "breakout",target_source="confirmed 4H resistance" if resist else "daily ATR projection",entry_low=b.c*.998,entry_high=b.c*1.002)

def statistics(trades,days):
    if not trades:return dict(trades=0,days=days)
    nets=[t["net"] for t in trades];win=[x for x in nets if x>0];loss=[-x for x in nets if x<0];eq=peak=1.;dd=0;streak=worst=0
    # one position; 1% equity at initial stop, capped at 100% notional (no leverage)
    for t in trades:
        eq*=1+t["net"]*min(1,.01/t["risk"]);peak=max(peak,eq);dd=max(dd,1-eq/peak)
        streak=streak+1 if t["net"]<0 else 0;worst=max(streak,worst)
    return dict(trades=len(trades),days=days,win_pct=100*len(win)/len(trades),profit_factor=sum(win)/sum(loss) if loss else None,
                avg_net_pct=100*st.mean(nets),avg_win_pct=100*st.mean(win) if win else None,avg_loss_pct=-100*st.mean(loss) if loss else None,
                max_drawdown_pct=100*dd,total_equity_pct=100*(eq-1),max_loss_streak=worst,avg_hours=st.mean(t["hours"] for t in trades),
                by_symbol={s:{"n":len(q),"avg":100*st.mean(t["net"] for t in q)} for s in set(t["symbol"] for t in trades) if (q:=[t for t in trades if t["symbol"]==s])},
                by_regime={s:{"n":len(q),"avg":100*st.mean(t["net"] for t in q)} for s in ("up","down","sideways") if (q:=[t for t in trades if t.get("regime")==s])})

def simulate(data,ff,start,end,variant,maxbars=192,fee=.001,slip=.0005,force_end=True,allow_week=False):
    btc=ff["BTCUSDT"];market=old.Trend(data["BTCUSDT"],16)
    ones={s:old.Trend(b,4) for s,b in data.items()};fours={s:old.Trend(b,16) for s,b in data.items()}
    from collections import Counter
    pending=position=None;trades=[];counts=Counter();stats=Counter();journal=[]
    timeline=data["BTCUSDT"]
    for i in range(max(0,(start-timeline[0].t)//STEP),min(len(timeline),(end-timeline[0].t)//STEP)):
        b=timeline[i];day=old.local_day(b.t)
        if pending:
            sym,c=pending;entry=data[sym][i].o*(1+slip);stop,target=c["stop"],c["target"]
            risk=(entry-stop)/entry
            if counts[day]<2 and abs(entry/c["reference"]-1)<=.0025 and stop<entry<target and ((target-entry)/entry-2*(fee+slip))/(risk+2*(fee+slip))>=1.5:
                daily=btc[1440];di=daily.ix(b.t);change=daily.b[di].c/daily.b[di-20].c-1 if di>=20 else None
                regime="unknown" if change is None else "up" if change>.1 else "down" if change<-.1 else "sideways"
                position=dict(symbol=sym,entry=entry,stop=stop,target=target,index=i,time=b.t,risk=risk,score=c.get("score"),regime=regime)
                counts[day]+=1;journal.append(dict(event="VIRTUAL_ENTRY",symbol=sym,time=b.t,entry=entry,stop=stop,target=target,score=c.get("score")))
            pending=None
        if position:
            x=data[position["symbol"]][i];stop,target=position["stop"],position["target"];why=price=None
            if x.o<=stop:price=x.o;why="stop_gap"
            elif x.l<=stop:price=stop;why="stop"
            elif x.h>=target:price=target;why="target"
            elif i-position["index"]+1>=maxbars or (force_end and b.t+STEP>=end):
                f=ff[position["symbol"]][240];j=f.ix(b.t+STEP);age=i-position["index"]+1
                extend=allow_week and age<672 and f.trend(j) and f.adx[j] is not None and f.adx[j]>=25 and f.di[j][0]>f.di[j][1]
                if not extend or (force_end and b.t+STEP>=end):price=x.c;why="timeout"
            if why:
                net=(price*(1-slip)*(1-fee)-position["entry"]*(1+fee))/(position["entry"]*(1+fee))
                t=dict(symbol=position["symbol"],net=net,risk=position["risk"],hours=(i-position["index"]+1)/4,why=why,time=position["time"],exit_time=b.t+STEP,score=position["score"],regime=position["regime"])
                trades.append(t);journal.append(dict(event="VIRTUAL_EXIT",**t));position=None
        if not position and b.t+STEP<end and counts[old.local_day(b.t+STEP)]<2:
            cs=[]
            for sym,bars in data.items():
                c=old.candidate(bars,i,ones[sym],fours[sym],market,"breakout",stats) if variant in ("old","old_guard") else candidate(sym,ff[sym],btc,i,variant)
                if c and variant=="old_guard":
                    cb=timeline[i].c
                    # fixed defensive regime: BTC momentum veto + majority 4H breadth.
                    if i<16 or cb/timeline[i-4].c-1<-.018 or cb/timeline[i-16].c-1<-.035 or sum(g[240].trend(g[240].ix(b.t+STEP)) for g in ff.values())<math.ceil(len(ff)*.6):
                        c=None
                if c:cs.append((c["score"],sym,c))
            if cs:
                _,sym,c=max(cs,key=lambda x:(x[0],x[1]));pending=(sym,c)
                journal.append(dict(event="VIRTUAL_SETUP",symbol=sym,time=b.t+STEP,**c))
    return trades,journal,position

def load_window(start,end,assets):
    def one(a):
        s=a+"USDT";bars=load(s,"15m",start,end);daily=load(s,"1d",(start//DAY-300)*DAY,end//DAY*DAY,allow_late=True)
        return s,bars,features(bars,daily)
    with cf.ThreadPoolExecutor(max_workers=4) as p:rows=list(p.map(one,assets))
    return {s:b for s,b,f in rows},{s:f for s,b,f in rows}

def backtest(end=END):
    # fixed contiguous 12-month study; recent six common listing assets, not survivor-free
    start=end-365*DAY;data,ff=load_window(start-35*DAY,end,CORE)
    cuts=[start,start+91*DAY,start+182*DAY,start+273*DAY,end]
    for mode in ("old","old_guard","v2","v2_90","structure_only"):
        for i,(l,r) in enumerate(zip(cuts,cuts[1:])):
            trades,_,_=simulate(data,ff,l,r,mode)
            print("TECH_RESULT "+json.dumps(dict(mode=mode,period=i+1,from_utc=dt.datetime.fromtimestamp(l/1000,dt.timezone.utc).isoformat(),to_utc=dt.datetime.fromtimestamp(r/1000,dt.timezone.utc).isoformat(),**statistics(trades,(r-l)//DAY))),flush=True)
        trades,_,_=simulate(data,ff,start,end,mode)
        print("TECH_ANNUAL "+json.dumps(dict(mode=mode,**statistics(trades,365))),flush=True)
        if mode=="old":
            for label,kwargs in [("old_72h",dict(maxbars=288)),("old_adaptive_week",dict(maxbars=288,allow_week=True))]:
                extended,_,_=simulate(data,ff,start,end,"old",**kwargs)
                print("TECH_DURATION "+json.dumps(dict(mode=label,**statistics(extended,365))),flush=True)
        if mode in ("old","old_guard","v2"):
            trades,_,_=simulate(data,ff,start,END,mode,fee=.002,slip=.001)
            print("TECH_STRESS "+json.dumps(dict(mode=mode,**statistics(trades,365))),flush=True)

def self_test():
    bars=[Bar(i*STEP,100+i,102+i,99+i,101+i,1000,10,600) for i in range(300)]
    f=Features(bars,STEP)
    assert f.ix(STEP-1)==-1 and f.ix(STEP)==0
    assert f.rsi[-1]==100 and f.di[-1][0]>f.di[-1][1] and f.adx[-1]>95
    assert abs(vwap(bars)-100)<1e-8
    assert aggregate(bars,4)[0].v==40
    a=Features(bars[:100],STEP);assert a.structure==f.structure[:100] and a.high==f.high[:100]
    poc,val,vah=profile(bars[-96:]);assert val<=poc<=vah
    old.self_test();print("TECH_SELF_TEST passed",flush=True)

if __name__=="__main__":
    p=argparse.ArgumentParser();p.add_argument("--backtest",action="store_true");p.add_argument("--prior-year",action="store_true");args=p.parse_args()
    self_test()
    if args.backtest:backtest(END-365*DAY if args.prior_year else END)
