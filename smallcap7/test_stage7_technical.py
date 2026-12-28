import unittest,sqlite3,tempfile,json,hashlib
from pathlib import Path
from dataclasses import replace
try:
    from .stage7_technical import *
except ImportError:
    from stage7_technical import *
T=1800000000000;T-=T%DAY
def rows(n=32,start=None,close_fn=None,width_fn=None,volume_fn=None):
    if start is None:start=T-n*DAY
    close_fn=close_fn or (lambda i:100)
    width_fn=width_fn or (lambda i:.02)
    volume_fn=volume_fn or (lambda i:10000)
    out=[]
    for i in range(n):
        c=close_fn(i);w=width_fn(i);o=c
        out.append([start+i*DAY,o,c*(1+w),c*(1-w),c,0,start+(i+1)*DAY-1,volume_fn(i),0,0,0,"0"])
    return out
def accumulation():
    # Early base with narrow late range, disjoint range contraction, quote-turnover expansion,
    # modest higher lows and asset relative to declining benchmark.
    a=rows(close_fn=lambda i:100+i*.2,width_fn=lambda i:.038 if i<25 else .008,volume_fn=lambda i:15000 if i>=27 else 10000)
    b=rows(close_fn=lambda i:100-i*.3)
    return a,b

class TechnicalTests(unittest.TestCase):
    def test_accumulation_fixture(self):
        a,b=accumulation();x=technical_score(a,b,T)
        self.assertEqual(x['label'],'potential_accumulation')
        self.assertEqual(x['covered_points'],15);self.assertEqual(x['coverage'],1)
        self.assertGreaterEqual(x['score'],10)
        self.assertEqual(x['predictive_validity'],'NOT_ESTABLISHED')
    def test_missing_no_renormalize(self):
        a,b=accumulation()
        for row in a:row[7]=None
        x=technical_score(a,[],T)
        self.assertEqual(x['coverage'],9/15)
        self.assertLessEqual(x['score'],9)
        self.assertEqual(x['label'],'insufficient')
        self.assertEqual(x['features']['quote_volume']['status'],'UNKNOWN')
        self.assertEqual(x['features']['relative_btc']['points'],0)
    def test_partial_high_score_cannot_label_accumulation(self):
        a,b=accumulation()
        for row in a:row[7]=None
        x=technical_score(a,b,T)
        self.assertEqual(x['covered_points'],12)
        self.assertGreaterEqual(x['score'],9)
        self.assertEqual(x['label'],'insufficient')
    def test_future_and_unclosed_not_used(self):
        a,b=accumulation()
        x=technical_score(a,b,T+DAY//2)
        future=rows(2,start=T,close_fn=lambda i:1e6,volume_fn=lambda i:1e12)
        y=technical_score(a+future,b+future,T+DAY//2)
        for k in ('score','coverage','label','features','returns'):self.assertEqual(x[k],y[k])
        self.assertEqual(y['diagnostics']['asset_excluded_unclosed'],2)
    def test_stale_duplicate_invalid(self):
        a,b=accumulation()
        for bad in (a[:-1],a+[a[-1]],a[:-1]+[[*a[-1][:2],-5,*a[-1][3:]]]):
            x=technical_score(bad,b,T)
            self.assertEqual(x['coverage'],0);self.assertEqual(x['score'],0)
    def test_older_gap_truncates(self):
        a,b=accumulation();x=technical_score(a[:10]+a[11:],b,T)
        self.assertEqual(x['diagnostics']['asset_status'],'OLDER_GAP_TRUNCATED')
        self.assertEqual(x['diagnostics']['asset_closed_rows'],21)
        self.assertEqual(x['features']['quote_volume']['status'],'UNKNOWN')
        self.assertEqual(x['features']['volatility_contraction']['status'],'UNKNOWN')
    def test_short_history_no_credit_missing(self):
        a,b=accumulation();x=technical_score(a[-10:],b,T)
        self.assertEqual(x['covered_points'],6)
        self.assertLessEqual(x['score'],6)
        self.assertEqual(x['status'],'PARTIAL')
    def test_quote_volume_zero_and_invalid(self):
        a,b=accumulation()
        for row in a:row[7]=0
        x=technical_score(a,b,T)
        self.assertEqual(x['covered_points'],12)
        self.assertEqual(x['features']['quote_volume']['points'],0)
    def test_phase_overheat_not_accumulation(self):
        a=rows(close_fn=lambda i:100 if i<29 else 100+20*(i-28),volume_fn=lambda i:20000 if i>=27 else 10000)
        x=technical_score(a,rows(),T)
        self.assertEqual(x['label'],'overheat');self.assertTrue(x['phase_flags']['overheat_observed'])
        z=technical_score(a,[],T)
        self.assertEqual(z['label'],'insufficient');self.assertTrue(z['phase_flags']['overheat_observed'])
    def test_impulse(self):
        a=rows(close_fn=lambda i:100 if i<29 else 100+5*(i-28),volume_fn=lambda i:15000 if i>=27 else 10000)
        x=technical_score(a,rows(),T)
        self.assertEqual(x['label'],'impulse')
    def test_neutral_flat(self):
        x=technical_score(rows(),rows(),T)
        self.assertEqual(x['label'],'neutral')
    def test_dict_rows(self):
        a,b=accumulation()
        d=lambda q:[dict(open_time=x[0],close_time=x[6],open=x[1],high=x[2],low=x[3],close=x[4],quote_volume=x[7]) for x in q]
        self.assertEqual(technical_score(a,b,T)['features'],technical_score(d(a),d(b),T)['features'])
        bad=d(a);bad[-1]['close_time']+=1
        self.assertEqual(technical_score(bad,d(b),T)['coverage'],0)
    def test_config_weights_and_thresholds(self):
        a,b=accumulation()
        with self.assertRaises(ValueError):technical_score(a,b,T,{'consolidation_weight':5})
        with self.assertRaises(ValueError):technical_score(a,b,T,{'volume_prior':1000})
        c=replace(Config(),consolidation_weight=3.5,contraction_weight=3.5)
        x=technical_score(a,b,T,c);self.assertEqual(x['max_score'],15);self.assertEqual(x['coverage'],1)
    def test_snapshot_schema_and_no_cross_snapshot(self):
        a,b=accumulation()
        r={'id':'fixture','pair':'FIXUSDT','identity':{'exchange_mapping':'PROVISIONAL_SYMBOL_PRICE'},'history_raw':a}
        snap={'observed_at':T/1000,'btc_bars_raw':b,'assets':[r]}
        x=score_snapshot_asset(snap,r)
        self.assertEqual(x['identity_status'],'PROVISIONAL_SYMBOL_PRICE')
        with self.assertRaises(ValueError):score_snapshot_asset(snap,{**r,'history_raw':a[:-1]})
        unk={**r,'identity':{'exchange_mapping':'UNKNOWN'}}
        self.assertEqual(score_snapshot_asset({**snap,'assets':[unk]},unk)['score'],0)
    def test_read_only_snapshot_digest(self):
        a,b=accumulation();r={'id':'fixture','pair':'FIXUSDT','identity':{'exchange_mapping':'PROVISIONAL_SYMBOL_PRICE'},'history_raw':a}
        snap={'observed_at':T/1000,'btc_bars_raw':b,'assets':[r]}
        raw=json.dumps(snap,ensure_ascii=False,sort_keys=True,separators=(',',':'),allow_nan=False)
        sid=hashlib.sha256(raw.encode()).hexdigest()
        with tempfile.TemporaryDirectory() as d:
            p=Path(d)/'history.sqlite'
            con=sqlite3.connect(p);con.execute('CREATE TABLE scans(scan_id TEXT PRIMARY KEY,payload TEXT NOT NULL)')
            con.execute('INSERT INTO scans VALUES (?,?)',(sid,raw));con.execute('INSERT INTO scans VALUES (?,?)',('bad',raw));con.commit();con.close()
            before=p.read_bytes()
            self.assertEqual(read_snapshot(p,sid),snap)
            with self.assertRaises(ValueError):read_snapshot(p,'bad')
            self.assertEqual(before,p.read_bytes())
