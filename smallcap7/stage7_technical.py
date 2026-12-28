"""SmallCap2 stage 7 technical evidence only: read-only, deterministic, no network/credentials.
Potential accumulation is an observable heuristic, not evidence of whale activity or future price.
"""
from __future__ import annotations
from dataclasses import dataclass,asdict
from typing import Any
import math,statistics,sqlite3,json,hashlib
from pathlib import Path

DAY=86_400_000
VERSION="smallcap7-technical-v1"
STAGE2_PIN="a5ee9833ade2cf925f6a437d175b14844a12b7c4"
MAX_ROWS=512
FEATURES=("consolidation","volatility_contraction","quote_volume","higher_lows","relative_btc")

@dataclass(frozen=True)
class Config:
    consolidation_weight:float=4
    contraction_weight:float=3
    volume_weight:float=3
    higher_lows_weight:float=2
    relative_btc_weight:float=3
    range_days:int=10
    range_full:float=.15
    range_partial:float=.22
    vol_recent:int=7
    vol_prior:int=14
    contraction_full:float=.75
    contraction_partial:float=.95
    volume_recent:int=5
    volume_prior:int=20
    volume_full:float=1.20
    volume_partial:float=1.0
    volume_extreme:float=3.0
    lows_days:int=5
    lows_full:float=.01
    rs_days:int=14
    rs_full:float=.05
    accumulation_min_score:float=10.
    impulse_3d:float=.12
    impulse_7d:float=.20
    overheat_3d:float=.25
    overheat_7d:float=.40
    overheat_above_median:float=.20
    accumulation_7d_min:float=-.05
    accumulation_7d_max:float=.12

    def weights(self):
        return dict(zip(FEATURES,(self.consolidation_weight,self.contraction_weight,self.volume_weight,self.higher_lows_weight,self.relative_btc_weight)))
    def validate(self):
        w=self.weights()
        if not all(type(v) in (int,float) and math.isfinite(v) and v>0 for v in w.values()) or not math.isclose(sum(w.values()),15):raise ValueError("weights must be positive and sum exactly 15")
        for name in ("range_days","vol_recent","vol_prior","volume_recent","volume_prior","lows_days","rs_days"):
            v=getattr(self,name)
            if type(v)!=int or not 2<=v<=60:raise ValueError("invalid bounded window")
        if not 0<self.range_full<self.range_partial or not 0<self.contraction_full<self.contraction_partial<=1:raise ValueError("invalid contraction/range")
        if not 0<self.volume_partial<=self.volume_full<self.volume_extreme:raise ValueError("invalid volume thresholds")
        if not 0<self.lows_full or not 0<self.rs_full or not 0<=self.accumulation_min_score<=15:raise ValueError("invalid score thresholds")
        if not 0<self.impulse_3d<self.overheat_3d or not 0<self.impulse_7d<self.overheat_7d or self.overheat_above_median<=0:raise ValueError("invalid phase thresholds")
        if not self.accumulation_7d_min<self.accumulation_7d_max:raise ValueError("invalid accumulation range")
        for k,v in asdict(self).items():
            if type(v) not in (int,float) or not math.isfinite(v):raise ValueError("nonfinite config")
        return self

@dataclass(frozen=True)
class Bar:
    start:int; end:int; o:float; h:float; l:float; c:float; q:float|None

def finite_positive(x):
    if isinstance(x,bool):raise ValueError("boolean")
    v=float(x)
    if not math.isfinite(v) or v<=0:raise ValueError("nonpositive")
    return v

def quote_volume(x):
    try:
        if isinstance(x,bool):return None
        v=float(x)
        return v if math.isfinite(v) and v>=0 else None
    except (ValueError,TypeError,OverflowError):return None

def decode_times(raw):
    # Stage2 raw Binance format uses integer milliseconds and inclusive close timestamp.
    if isinstance(raw,dict):start,end=raw["open_time"],raw["close_time"]
    elif isinstance(raw,(list,tuple)) and len(raw)>=7:start,end=raw[0],raw[6]
    else:raise ValueError("bad candle shape")
    if type(start)!=int or type(end)!=int or start<0 or start%DAY or end!=start+DAY-1:raise ValueError("invalid UTC daily candle clock")
    return start,end+1

def decode_row(raw,start,end):
    if isinstance(raw,dict):
        vals=[raw[k] for k in ("open","high","low","close")]
        q=raw.get("quote_volume")
    else:
        vals=raw[1:5];q=raw[7] if len(raw)>7 else None
    o,h,l,c=map(finite_positive,vals)
    if not l<=min(o,c)<=max(o,c)<=h:raise ValueError("bad OHLC")
    return Bar(start,end,o,h,l,c,quote_volume(q))

def normalize(rows,asof):
    if type(asof)!=int or asof<=0:raise ValueError("asof_ms integer required")
    if not isinstance(rows,(list,tuple)) or len(rows)>MAX_ROWS:return [],"MISSING_OR_UNBOUNDED_ROWS",0
    end_expected=asof//DAY*DAY
    parsed={};future=0
    try:
        for raw in rows:
            start,end=decode_times(raw)
            if end>asof:
                future+=1;continue # never read OHLCV of a current/future candle
            if start in parsed:raise ValueError("duplicate closed candle")
            parsed[start]=decode_row(raw,start,end)
    except (ValueError,KeyError,TypeError,IndexError,OverflowError):
        return [],"INVALID_OR_DUPLICATE_CLOSED_BAR",future
    if end_expected-DAY not in parsed:return [],"STALE_OR_NO_LATEST_CLOSED_BAR",future
    # Contiguous trailing history only. An older gap does not invent data or fill forward.
    out=[];t=end_expected-DAY
    while t in parsed:
        out.append(parsed[t]);t-=DAY
    out.reverse()
    status="OK" if len(out)==len(parsed) else "OLDER_GAP_TRUNCATED"
    return out,status,future

def median(x):return statistics.median(x)

def score_feature(name,weight,value=None,points=0,reason=""):
    ok=value is not None
    return {"status":"OK" if ok else "UNKNOWN","value":value,"points":round(float(points),6) if ok else 0.0,"max_points":float(weight),"reason":reason}

def lower_good(v,full,partial):
    return 1.0 if v<=full else .5 if v<=partial else 0.0

def upper_good(v,full,partial):
    return 1.0 if v>=full else .5 if v>=partial else 0.0

def technical_score(daily_rows, btc_daily_rows, asof_ms, config=None):
    """No future daily candles. Return fixed denominator 15, with field-level missing coverage."""
    cfg=(Config() if config is None else Config(**config) if isinstance(config,dict) else config).validate()
    a,ast,afuture=normalize(daily_rows,asof_ms)
    b,bst,bfuture=normalize(btc_daily_rows,asof_ms)
    w=cfg.weights()
    f={n:score_feature(n,wt,reason="insufficient contiguous closed history") for n,wt in w.items()}
    def put(n,v,frac,reason):
        if not math.isfinite(v):
            f[n]["reason"]="nonfinite derived metric";return
        f[n]=score_feature(n,w[n],v,w[n]*frac,reason)
    if len(a)>=cfg.range_days:
        tail=a[-cfg.range_days:]
        v=max(x.h for x in tail)/min(x.l for x in tail)-1
        put("consolidation",v,lower_good(v,cfg.range_full,cfg.range_partial),"high/low range over closed window; narrow range does not prove accumulation")
    if len(a)>=cfg.vol_recent+cfg.vol_prior+1:
        tr=[max(x.h-x.l,abs(x.h-p.c),abs(x.l-p.c))/p.c for p,x in zip(a,a[1:])]
        recent=median(tr[-cfg.vol_recent:])
        prior=median(tr[-cfg.vol_recent-cfg.vol_prior:-cfg.vol_recent])
        if prior>0:
            v=recent/prior
            put("volatility_contraction",v,lower_good(v,cfg.contraction_full,cfg.contraction_partial),"median true range / prior close; recent vs disjoint prior window")
        else:f["volatility_contraction"]["reason"]="zero prior true range"
    if len(a)>=cfg.volume_recent+cfg.volume_prior:
        q=[x.q for x in a[-cfg.volume_recent-cfg.volume_prior:]]
        if all(x is not None for x in q):
            prior=median(q[:-cfg.volume_recent])
            if prior>0:
                v=median(q[-cfg.volume_recent:])/prior
                frac=upper_good(v,cfg.volume_full,cfg.volume_partial) if v<=cfg.volume_extreme else 0.0
                put("quote_volume",v,frac,"quote turnover recent median / disjoint prior median; no buy/sell or CVD inference")
            else:f["quote_volume"]["reason"]="zero prior quote-volume median"
        else:f["quote_volume"]["reason"]="missing or invalid quote volume"
    if len(a)>=2*cfg.lows_days:
        n=cfg.lows_days
        v=min(x.l for x in a[-n:])/min(x.l for x in a[-2*n:-n])-1
        put("higher_lows",v,1.0 if v>=cfg.lows_full else .5 if v>0 else 0.0,"recent minimum low vs disjoint prior minimum low")
    if len(a)>=cfg.rs_days+1 and len(b)>=cfg.rs_days+1:
        aa=a[-cfg.rs_days-1:];bb=b[-cfg.rs_days-1:]
        if [x.end for x in aa]==[x.end for x in bb]:
            try:v=math.expm1((math.log(aa[-1].c)-math.log(aa[0].c))-(math.log(bb[-1].c)-math.log(bb[0].c)))
            except OverflowError:v=float("inf")
            put("relative_btc",v,upper_good(v,cfg.rs_full,0.0),"synchronized asset/BTC closed-price relative return ratio")
        else:f["relative_btc"]["reason"]="asset/BTC date mismatch"
    covered=sum(x["max_points"] for x in f.values() if x["status"]=="OK")
    score=sum(x["points"] for x in f.values())
    def safe_ratio(x,y):
        v=x/y-1
        return v if math.isfinite(v) else None
    returns={str(n)+"d":safe_ratio(a[-1].c,a[-n-1].c) if len(a)>=n+1 else None for n in (3,7,14)}
    dist_median=safe_ratio(a[-1].c,median([x.c for x in a[-20:]])) if len(a)>=20 else None
    # Labels require complete coverage. Explicitly do NOT renormalize an incomplete score.
    label="insufficient"
    why=["missing required technical evidence"]
    if math.isclose(covered,15) and returns["3d"] is not None and returns["7d"] is not None and dist_median is not None:
        r3,r7=returns["3d"],returns["7d"]
        if r3>=cfg.overheat_3d or r7>=cfg.overheat_7d or dist_median>=cfg.overheat_above_median:
            label="overheat";why=["rapid recent return or distance above 20-day median; risk of chasing"]
        elif r3>=cfg.impulse_3d or r7>=cfg.impulse_7d:
            label="impulse";why=["recent price expansion; not an early base"]
        elif (score>=cfg.accumulation_min_score and f["consolidation"]["value"]<=cfg.range_full
             and f["volatility_contraction"]["value"]<=cfg.contraction_partial
             and cfg.volume_full<=f["quote_volume"]["value"]<=cfg.volume_extreme
             and f["higher_lows"]["value"]>0 and f["relative_btc"]["value"]>0
             and cfg.accumulation_7d_min<=r7<=cfg.accumulation_7d_max):
            label="potential_accumulation";why=["narrow range, lower realized range, rising quote turnover, higher lows and positive BTC-relative return; heuristic only"]
        else:label="neutral";why=["not enough simultaneous early-base features"]
    elif returns["3d"] is not None and returns["7d"] is not None and (returns["3d"]>=cfg.overheat_3d or returns["7d"]>=cfg.overheat_7d or (dist_median is not None and dist_median>=cfg.overheat_above_median)):
        why.append("observed overheat condition despite incomplete evidence; do not rank as accumulation")
    return {"version":VERSION,"score":round(min(15,score),6),"max_score":15,"covered_points":round(min(15,covered),6),"coverage":round(min(1,covered/15),6),
            "status":"OK" if math.isclose(covered,15) else "PARTIAL" if covered>0 else "UNKNOWN",
            "label":label,"features":f,"reasons":why,"asof_ms":asof_ms,"last_closed_end_ms":a[-1].end if a else None,
            "returns":returns,"distance_above_median20":dist_median,
            "phase_flags":{"overheat_observed":any(x is not None and x>=threshold for x,threshold in ((returns["3d"],cfg.overheat_3d),(returns["7d"],cfg.overheat_7d),(dist_median,cfg.overheat_above_median))),
                           "impulse_observed":any(x is not None and x>=threshold for x,threshold in ((returns["3d"],cfg.impulse_3d),(returns["7d"],cfg.impulse_7d)))},
            "diagnostics":{"asset_status":ast,"btc_status":bst,"asset_closed_rows":len(a),"btc_closed_rows":len(b),"asset_excluded_unclosed":afuture,"btc_excluded_unclosed":bfuture},
            "config":asdict(cfg),"source":"closed Binance-like UTC daily OHLCV; no directional flow", "predictive_validity":"NOT_ESTABLISHED"}

def score_snapshot_asset(snapshot,row,config=None):
    """Stage2 source pin: snapshot observed_at seconds; history_raw and btc_bars_raw 1D.
    Caller supplies immutable Stage2 snapshot + row from that exact snapshot, not latest data.
    """
    t=snapshot.get("observed_at")
    if type(t) not in (int,float) or not math.isfinite(t) or t<=0:raise ValueError("invalid snapshot timestamp")
    asof=int(t*1000)
    # Reject an asset row from a newer/different observation rather than silently join it.
    if not isinstance(snapshot.get("assets"),list) or not any(x.get("id")==row.get("id") and x==row for x in snapshot["assets"] if isinstance(x,dict)):
        raise ValueError("asset row not in snapshot")
    identity=(row.get("identity") or {}).get("exchange_mapping","UNKNOWN")
    daily=row.get("history_raw") if identity=="PROVISIONAL_SYMBOL_PRICE" else None
    out=technical_score(daily,snapshot.get("btc_bars_raw"),asof,config)
    out.update({"asset_id":row.get("id"),"pair":row.get("pair"),"identity_status":identity,
                "stage2_source_pin":STAGE2_PIN,"snapshot_observed_at":t})
    if identity!="PROVISIONAL_SYMBOL_PRICE":out["reasons"].append("unknown exchange mapping; no technical credit")
    return out

def read_snapshot(db_path,scan_id):
    """Read only one immutable Stage2 scan by ID; never query or write live outcome caches."""
    p=Path(db_path).resolve()
    if not p.is_file():raise ValueError("missing database")
    if not isinstance(scan_id,str) or not scan_id:raise ValueError("scan ID required")
    con=sqlite3.connect(p.as_uri()+"?mode=ro",uri=True,timeout=10)
    try:
        con.execute("PRAGMA query_only=ON")
        row=con.execute("SELECT payload FROM scans WHERE scan_id=?",(scan_id,)).fetchone()
        if row is None:raise ValueError("unknown scan ID")
        if len(row[0])>50_000_000:raise ValueError("snapshot too large")
        snap=json.loads(row[0])
        canonical=json.dumps(snap,ensure_ascii=False,sort_keys=True,separators=(",",":"),allow_nan=False)
        # Exact Stage2 canonical digest, check implementation separately.
        if hashlib.sha256(canonical.encode()).hexdigest()!=scan_id:raise ValueError("snapshot digest mismatch")
        return snap
    finally:con.close()
