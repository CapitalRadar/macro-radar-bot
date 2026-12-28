"""Exploratory independent December time slice on existing public archives.
No historical SmallCap market-cap universe, not a discovery backtest or predictive claim.
No network, no orders, no Telegram. Fixed model; no tuning.
"""
import json,sys,statistics,hashlib
from pathlib import Path
import pandas as pd
try:
    from .stage7_technical import technical_score,DAY,VERSION
except ImportError:
    from stage7_technical import technical_score,DAY,VERSION
ROOT=Path(__file__).parent
RESEARCH=ROOT.parent/'event_alert_research_2026-12-28'
sys.path.insert(0,str(RESEARCH))
import replay as r
from oos import load_oos
def raw_daily(frame):
    d=r.aggregate(frame,'1D')
    return [[int(t.value//1_000_000)-DAY,float(x.o),float(x.h),float(x.l),float(x.c),0,int(t.value//1_000_000)-1,float(x.v)] for t,x in d.iterrows()]
def summarize(rows):
    if not rows:return {"n":0,"mean_7d":None,"median_7d":None,"mean_excess_btc":None,"mfe25_hits":0,"assets":0}
    return {"n":len(rows),"mean_7d":statistics.mean(x['return_7d'] for x in rows),"median_7d":statistics.median(x['return_7d'] for x in rows),
            "mean_excess_btc":statistics.mean(x['excess_btc_7d'] for x in rows),"mfe25_hits":sum(x['mfe_7d']>=.25 for x in rows),
            "assets":len({x['asset'] for x in rows})}
if __name__=='__main__':
    hist={(x['symbol'],x['month']):x for x in json.loads((RESEARCH/'manifest.json').read_text())}
    oos={(x['symbol'],x['start']):x for x in json.loads((RESEARCH/'oos_manifest.json').read_text())}
    data={s:raw_daily(pd.concat([r.load(s,hist),load_oos(s,oos)])) for s in r.SYMBOLS}
    rows=[]
    for date in pd.date_range('2026-12-01','2026-12-20',freq='1D',tz='UTC'):
        day=int(date.value//1_000_000);asof=day+18*3_600_000;anchor=day+DAY;end=anchor+7*DAY
        def past(s):return [x for x in data[s] if x[6]<asof][-31:]
        def future(s):
            d=[x for x in data[s] if anchor<=x[0]<end]
            if [x[0] for x in d]!=list(range(anchor,end,DAY)):raise ValueError("not complete future")
            return d
        btc_past=past('BTCUSDT');bf=future('BTCUSDT');btc_return=bf[-1][4]/bf[0][1]
        for s in r.SYMBOLS:
            if s=='BTCUSDT':continue
            tech=technical_score(past(s),btc_past,asof)
            f=future(s);ret=f[-1][4]/f[0][1]
            rows.append(dict(asset=s,asof_ms=asof,anchor_ms=anchor,label=tech['label'],score=tech['score'],coverage=tech['coverage'],
                             return_7d=ret-1,excess_btc_7d=ret/btc_return-1,mfe_7d=max(x[2] for x in f)/f[0][1]-1))
    by_label={lab:summarize([x for x in rows if x['label']==lab]) for lab in ('potential_accumulation','impulse','overheat','neutral','insufficient')}
    buckets={k:summarize([x for x in rows if lo<=x['score']<hi]) for k,(lo,hi) in {'0-<5':(0,5),'5-<10':(5,10),'10-15':(10,15.000001)}.items()}
    report={"scope":"9 non-BTC core coins selected previously; not a historical SmallCap universe; overlapping 7d windows, no independent trade sample, no statistical or predictive claim",
            "model_sha256":hashlib.sha256((ROOT/'stage7_technical.py').read_bytes()).hexdigest(),"observation_window":"2026-12-01..20 at 18:00 UTC","outcome":"next full UTC daily open, terminal close after 7 days, benchmark same anchor",
            "source":"local Binance public OHLCV archives July-Nov + Dec public API batches; validated original manifests; 31 closed prior daily candles each observation","observations":len(rows),"all":summarize(rows),"labels":by_label,"score_buckets":buckets,"rows":rows}
    (ROOT/'oos_technical_results.json').write_text(json.dumps(report,indent=2,allow_nan=False))
    print(json.dumps({k:v for k,v in report.items() if k!='rows'},indent=2))
