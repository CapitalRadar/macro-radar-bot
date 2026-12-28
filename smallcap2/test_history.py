import contextlib,io,json,sqlite3,unittest
from unittest.mock import patch
from pathlib import Path
from smallcap.test_radar import fake, NOW
from smallcap2 import history as h
def snapshot():
    return h.capture(fake,lambda:NOW)
def bars(start,n,price=100):
    return [[start+i*h.DAY,price,price*1.28,price*.95,price*1.1,50,start+(i+1)*h.DAY-1,500] for i in range(n)]
class TestHistory(unittest.TestCase):
    def setUp(self):
        self.snap=snapshot()
        self.con=sqlite3.connect(":memory:")
        h.init(self.con)
    def test_full_ranked_universe_and_controls(self):
        self.assertEqual(self.snap["ranked_count"],1000)
        self.assertEqual(len(self.snap["assets"]),1007)
        got={x["id"]:x for x in self.snap["assets"]}
        self.assertEqual(got["project150"]["decision"],"CANDIDATE")
        self.assertEqual(got["project149"]["reason"],"OUTSIDE_CAP_RANK")
        self.assertEqual(got["project151"]["reason"],"NO_TRADING_SPOT_PAIR")
        self.assertEqual(got["livepeer"]["reason"],"MISSING_CG_OBSERVATION")
        self.assertEqual(got["project150"]["identity"]["exchange_mapping"],"PROVISIONAL_SYMBOL_PRICE")
        self.assertIsNone(got["project150"]["identity"]["contract"])
    def test_immutable_repeat(self):
        sid=h.preserve(self.con,self.snap)
        self.assertEqual(h.preserve(self.con,self.snap),sid)
        self.snap["btc"]["ratio"]=3
        with self.assertRaises(ValueError):h.preserve(self.con,self.snap)
        self.assertEqual(self.con.execute("SELECT COUNT(*) FROM scans").fetchone()[0],1)
        self.assertEqual(self.con.execute("SELECT COUNT(*) FROM assets").fetchone()[0],1007)
    def test_first_seen_and_candidate_date(self):
        sid=h.preserve(self.con,self.snap)
        got=self.con.execute("SELECT first_seen,first_candidate_at FROM assets WHERE scan_id=? AND id='project150'",(sid,)).fetchone()
        self.assertEqual(got,(NOW,NOW))
        got=self.con.execute("SELECT first_seen,first_candidate_at FROM assets WHERE scan_id=? AND id='livepeer'",(sid,)).fetchone()
        self.assertEqual(got,(None,None))
    def test_prior_absent_asset(self):
        snap=h.capture(fake,lambda:NOW,previous_pairs={"delisted-project":"OLDUSDT"})
        found=next(x for x in snap["assets"] if x["id"]=="delisted-project")
        self.assertEqual(found["market_presence"],"ABSENT_FROM_EXCHANGEINFO")
        self.assertEqual(found["decision"],"UNKNOWN")
    def test_no_future_anchor(self):
        self.assertGreater(self.snap["entry_bar_open_ms"],NOW*1000)
        self.snap["entry_bar_open_ms"]=int(NOW*1000)
        with self.assertRaises(ValueError):h.preserve(self.con,self.snap)
    def test_source_data_and_age(self):
        got=next(x for x in self.snap["assets"] if x["id"]=="project150")
        self.assertIn("cg1",got["source_keys"])
        self.assertIn("data/T150USDT",self.snap["sources"])
        self.assertEqual(got["source_times"]["ticker"],NOW)
        self.assertIn("history_raw",got)
    def test_not_lookahead(self):
        entry=self.snap["entry_bar_open_ms"];b=bars(entry,3)
        self.assertEqual(h.metrics_from_bars(b,entry,3,entry+3*h.DAY-1)["status"],"PENDING")
        m=h.metrics_from_bars(b,entry,1,entry+h.DAY)
        self.assertAlmostEqual(m["mfe_pct"],28)
        self.assertAlmostEqual(m["mae_pct"],-5)
        self.assertTrue(m["hit"]["25"]);self.assertFalse(m["hit"]["50"])
    def test_missing_and_duplicate_bars(self):
        entry=self.snap["entry_bar_open_ms"];b=bars(entry,3)
        m=h.metrics_from_bars(b[1:],entry,3,entry+3*h.DAY)
        self.assertEqual(m["status"],"UNKNOWN")
        self.assertEqual(m["covered"],2);self.assertNotIn("return_pct",m)
        self.assertEqual(h.metrics_from_bars(b+b[:1],entry,3,entry+3*h.DAY)["status"],"UNKNOWN")
    def test_delisted_not_zero(self):
        entry=self.snap["entry_bar_open_ms"]
        m=h.evaluate_snapshot(self.snap,{"BTCUSDT":bars(entry,1)},entry+h.DAY,["T150USDT"])
        g=next(x for x in m if x["id"]=="project150")
        self.assertEqual(g["status"],"DELISTED")
        self.assertNotIn("return_pct",g)
    def test_checkpoints_and_btc(self):
        entry=self.snap["entry_bar_open_ms"]
        m=h.evaluate_snapshot(self.snap,{"BTCUSDT":bars(entry,180),"T150USDT":bars(entry,180)},entry+180*h.DAY)
        found=[x for x in m if x["id"]=="project150"]
        self.assertEqual([x["days"] for x in found],list(h.CHECKPOINTS))
        self.assertTrue(all(x["status"]=="OK" and abs(x["excess_btc_pct"])<1e-8 for x in found))
    def test_cohort(self):
        template=next(x for x in self.snap["assets"] if x["id"]=="project150")
        for i in range(3):
            r=json.loads(json.dumps(template));r.update(id="control"+str(i),pair="CONTROL"+str(i)+"USDT",decision="REJECT")
            self.snap["assets"].append(r)
        entry=self.snap["entry_bar_open_ms"]
        data={"BTCUSDT":bars(entry,1),"T150USDT":bars(entry,1),**{f"CONTROL{i}USDT":bars(entry,1) for i in range(3)}}
        found=next(x for x in h.evaluate_snapshot(self.snap,data,entry+h.DAY) if x["id"]=="project150")
        self.assertEqual(found["covered_controls"],3)
        self.assertAlmostEqual(found["excess_cohort_pct"],0)
    def test_append_outcome_attempt(self):
        sid=h.preserve(self.con,self.snap)
        entry=self.snap["entry_bar_open_ms"]
        first=h.evaluate_snapshot(self.snap,{},entry+h.DAY)
        h.save_checkpoints(self.con,sid,first,entry/1000+86400)
        n=self.con.execute("SELECT COUNT(*) FROM checkpoint").fetchone()[0]
        h.save_checkpoints(self.con,sid,first,entry/1000+90000)
        self.assertEqual(self.con.execute("SELECT COUNT(*) FROM checkpoint").fetchone()[0],n)
        second=h.evaluate_snapshot(self.snap,{"BTCUSDT":bars(entry,1),"T150USDT":bars(entry,1)},entry+h.DAY)
        h.save_checkpoints(self.con,sid,second,entry/1000+90001)
        self.assertEqual(self.con.execute("SELECT COUNT(*) FROM checkpoint").fetchone()[0],n+1)
    def test_automatic_checkpoint_batch_and_cache(self):
        sid=h.preserve(self.con,self.snap)
        entry=self.snap["entry_bar_open_ms"]
        t=(entry+2*h.DAY)/1000
        calls=[]
        def read(pair,start,end):
            calls.append((pair,start,end));return bars(start,(end-start)//h.DAY)
        a=h.advance(self.con,read,lambda:t,max_requests=1)
        self.assertEqual(a["status"],"BATCH_IN_PROGRESS")
        self.assertEqual(a["requests"],1)
        b=h.advance(self.con,read,lambda:t,max_requests=1)
        self.assertEqual(b["status"],"COMPLETE")
        self.assertEqual(b["requests"],1)
        self.assertEqual(len(calls),2)
        self.assertEqual(h.advance(self.con,read,lambda:t)["status"],"NO_DUE_JOB")
        self.assertEqual(self.con.execute("SELECT status FROM jobs WHERE scan_id=? AND days=1",(sid,)).fetchone()[0],"COMPLETE")
    def test_no_due_before_checkpoint(self):
        h.preserve(self.con,self.snap)
        def blocked(*args):raise AssertionError("no network")
        self.assertEqual(h.advance(self.con,blocked,lambda:NOW)["status"],"NO_DUE_JOB")
    def test_unknown_retry_after_day(self):
        h.preserve(self.con,self.snap)
        entry=self.snap["entry_bar_open_ms"];t=(entry+h.DAY)/1000
        result=h.advance(self.con,lambda *a:[],lambda:t)
        self.assertEqual(result["status"],"WAIT_DATA")
        self.assertEqual(h.advance(self.con,lambda *a:[],lambda:t+1)["status"],"NO_DUE_JOB")
    def test_immutable_candle_conflict(self):
        entry=self.snap["entry_bar_open_ms"];t=(entry+h.DAY)/1000
        b=bars(entry,1)
        self.assertEqual(h.cache_outcome(self.con,"T150USDT",b,entry,entry+h.DAY,t),1)
        b[0][4]=111
        with self.assertRaises(ValueError):h.cache_outcome(self.con,"T150USDT",b,entry,entry+h.DAY,t)
        self.assertEqual(h.cached(self.con,"T150USDT",entry,entry+h.DAY)[0][4],110.00000000000001)
    def test_safe_partial_collection_and_health(self):
        def read(k):
            data=fake(k)
            if k=="cg2":data[-1]=fake("cg1")[0]
            return data
        snap=h.capture(read,lambda:NOW)
        self.assertEqual(snap["coverage"]["ranked_observed"],999)
        self.assertTrue(snap["coverage"]["collection_ready"])
        self.assertFalse(snap["coverage"]["comparison_ready"])
        h.preserve(self.con,snap)
        health=h.health(self.con,lambda:NOW)
        self.assertEqual(health["status"],"FRESH")
        self.assertEqual(health["coverage"]["status"],"PARTIAL_OBSERVATION")
        self.assertEqual(health["decisions"]["CANDIDATE"],1)
    def test_partial_capture_never_compares_as_complete(self):
        def read(k):
            if k=="data/T150USDT":return []
            return fake(k)
        snap=h.capture(read,lambda:NOW)
        self.assertEqual(snap["coverage"]["status"],"PARTIAL_OBSERVATION")
        self.assertFalse(snap["coverage"]["comparison_ready"])
        self.assertFalse(snap["coverage"]["collection_ready"])
        self.assertEqual(snap["coverage"]["history_required"],1)
        self.assertEqual(snap["coverage"]["history_valid"],0)
    def test_rate_limit_stops_capture(self):
        import urllib.error
        calls=[]
        def read(k):
            calls.append(k)
            if k=="data/T150USDT":
                raise urllib.error.HTTPError("https://example.invalid",429,"rate",{},None)
            return fake(k)
        snap=h.capture(read,lambda:NOW)
        self.assertEqual(snap["coverage"]["status"],"PARTIAL_OBSERVATION")
        self.assertTrue(snap["coverage"]["request_limit_or_deadline"])
        self.assertEqual(calls[-1],"data/T150USDT")
        self.assertNotIn("books/T150USDT",calls)
    def test_base_rate_limit_no_snapshot(self):
        import urllib.error
        def read(k):
            if k=="cg2":raise urllib.error.HTTPError("https://example.invalid",429,"rate",{},None)
            return fake(k)
        with self.assertRaises(h.UpstreamLimit):h.capture(read,lambda:NOW)
    def test_summary_unknown_counts_not_zero_return(self):
        sid=h.preserve(self.con,self.snap);entry=self.snap["entry_bar_open_ms"]
        h.save_checkpoints(self.con,sid,h.evaluate_snapshot(self.snap,{},entry+h.DAY),entry/1000+86400)
        candidate=next(x for x in h.summary(self.con)["groups"] if x["group"]=="candidate")
        self.assertEqual(candidate["complete"],0)
        self.assertIsNone(candidate["median_return_pct"])
        self.assertIsNone(candidate["hit_fraction_observed"]["25"])
    def test_cli_fixture_entry_no_writes(self):
        with patch.object(h.sqlite3,"connect",return_value=self.con),patch.object(Path,"read_text",return_value=json.dumps(self.snap)),contextlib.redirect_stdout(io.StringIO()) as out:
            h.main(["--db","/never-created-smallcap2-db","--fixture","/unwritten-fixture"])
        self.assertIn("SMALLCAP2_SHADOW_SNAPSHOT",out.getvalue())
if __name__=="__main__":unittest.main()
