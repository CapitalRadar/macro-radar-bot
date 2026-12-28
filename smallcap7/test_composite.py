import contextlib,datetime as dt,io,json,sqlite3,tempfile,time,unittest,urllib.error,urllib.parse
from pathlib import Path
from unittest.mock import patch
from . import compose as r,venue_runner as v,exchanges as ex
from .test_exchanges import gatecurr,gatebar,okbar,book
UTC=dt.timezone.utc
NOW=int(dt.datetime(2026,12,28,12,tzinfo=UTC).timestamp())
def make_snapshot(now=NOW):
    t=int(now*1000)//86400000*86400000
    bars=[[t-i*86400000,1,1.05,.95,1,100,t-(i-1)*86400000-1,1000000] for i in range(31,0,-1)]
    row={"id":"geodnet","pair":"GEODUSDT","decision":"CANDIDATE","reason":"PASSED","identity":{"exchange_mapping":"PROVISIONAL_SYMBOL_PRICE"},"market":{"status":"TRADING"},"history_raw":bars,"cg":{"market_cap":32000000,"current_price":.2}}
    ctrl={"id":"control","decision":"REJECT","reason":"NO_SPOT","cg":{"market_cap":1000000},"identity":{"exchange_mapping":"UNKNOWN"}}
    return {"observed_at":now,"entry_bar_open_ms":t+86400000,"assets":[row,ctrl],"btc_bars_raw":bars,"coverage":{"comparison_ready":False},"counts":{"pairs":1}}
def stage3(sid,snap):
    parts=[{"criterion":"tokenomics_circulation_ratio","weight_of_full_100":5,"earned":2},{"criterion":"tokenomics_fdv_dilution","weight_of_full_100":5,"earned":3},{"criterion":"tokenomics_unlock_schedule","weight_of_full_100":5,"earned":None},{"criterion":"liquidity_observed_binance_book","weight_of_full_100":5,"earned":4}]
    return {"version":"smallcap-risk-shadow/0.1","stage2_scan_id":sid,"source_observed_at":snap["observed_at"],"registry_digest":"a"*64,"assets":[{"id":"geodnet","critical_exclusion":False,"ethics_hold":False,"risks":[],"ethics":{"status":"REVIEW_REQUIRED"},"score":{"parts":parts},"token_unlock":{"events":[]}}]}
def stage4(sid,snap):
    return {"version":"smallcap-fundamentals-shadow/0.1","stage2_scan_id":sid,"source_observed_at":snap["observed_at"],"stage3_registry_digest":"a"*64,"registry_digest":"b"*64,
            "assets":[{"id":"geodnet","fundamentals":{"metrics":{"fees":{"status":"OBSERVED_ADAPTER","adapter_scope":"paid service","value":{"last7_avg_vs_prior23_avg":1.1}},"protocol_revenue":{"status":"OBSERVED_ADAPTER","value":{"last7_avg_vs_prior23_avg":1.1}}}},"public_development":{"activity":{"30":{"status":"OBSERVED_COMPLETE_PUBLIC_WINDOW","technical_file_heuristic_commits_lower_bound":5,"technical_linked_accounts_lower_bound":2},"90":{"status":"OBSERVED_COMPLETE_PUBLIC_WINDOW","technical_file_heuristic_commits_lower_bound":15}},"releases":{"status":"OK","value":{"releases":[{"published_at":"2026-12-27T00:00:00Z","prerelease":False}],"has_next":False}}}}]}
def fixture_sources(now=NOW):
    s=make_snapshot(now);sid=r.digest(s);s3=stage3(sid,s);s4=stage4(sid,s)
    return {"stage2_scan_id":sid,"stage2":s,"stage3":s3,"stage4":s4,"states":{"stage2":"CURRENT_DIGEST_VERIFIED","stage3":"MATCHED_STAGE2","stage4":"MATCHED_STAGE2_STAGE3","stage5":"UNKNOWN","stage6":"UNKNOWN","venues":"UNKNOWN"},"digests":{}}
def event(date="2027-02-28",source="https://geodnet.com/news/migration",event_id="migration"):
    return {"id":event_id,"type":"CHAIN_MIGRATION_DEADLINE","date":date,"deadline_utc":date+"T23:59:00Z","status":"DOCUMENTED","source":source}
def set_event(s,e):
    a=s["stage3"]["assets"][0];a["risks"]=[{"code":"CHAIN_MIGRATION","severity":"HIGH","source":e["source"]}]
    a["token_unlock"]["events"]=[e]
class TestComposite(unittest.TestCase):
    def setUp(self):
        self.con=sqlite3.connect(":memory:");r.init(self.con)
    def test_exact_weights_lower_bound_not_normalized(self):
        s=r.compose(fixture_sources(),lambda:NOW+60);x=s["rows"][0]
        self.assertEqual(sum(c["weight"] for c in x["criteria"]),100)
        self.assertLess(x["coverage_pct"],85);self.assertIsNone(x["full_score"])
        self.assertFalse(x["eligible_for_ranked_research"])
        self.assertEqual(x["classification"],"UNRANKED_INSUFFICIENT_EVIDENCE_OR_IDENTITY")
        whale=next(c for c in x["criteria"] if c["criterion"]=="whale_accumulation")
        self.assertEqual(whale["covered_weight"],0);self.assertEqual(whale["status"],"UNKNOWN")
        self.assertLessEqual(x["earned_verified_lower_bound"],x["covered_weight_of_100"])
        self.assertLess(x["evidence_confidence_index_not_probability"],x["coverage_pct"])
    def test_control_cohort_preserved(self):
        s=r.compose(fixture_sources(),lambda:NOW+60);sid=r.preserve(self.con,s)
        rows=self.con.execute("SELECT asset_id,cohort FROM score_records ORDER BY asset_id").fetchall()
        self.assertEqual(rows,[("control","CONTROL_OR_REJECTED_OR_UNKNOWN"),("geodnet","CANDIDATE")])
        self.assertEqual(self.con.execute("SELECT digest FROM snapshots").fetchone()[0],sid)
    def test_risk_hard_hold_and_dual_use_pending(self):
        x=fixture_sources();x["stage3"]["assets"][0]["critical_exclusion"]=True
        x["stage6"]={"project_relative_price":[{"id":"geodnet","ethics_review":{"status":"ETHICS_DUAL_USE_REVIEW"}}]}
        row=r.compose(x,lambda:NOW+60)["rows"][0]
        self.assertEqual(row["classification"],"EXCLUDED_OR_REVIEW_HOLD");self.assertIn("STAGE3_CRITICAL_RISK",row["holds"])
        self.assertIn("ETHICS_DUAL_USE_REVIEW_PENDING_NO_HARD_EXCLUSION",row["review_pending"])
    def test_no_lookahead(self):
        s=fixture_sources()
        with self.assertRaises(ValueError):r.compose(s,lambda:s["stage2"]["entry_bar_open_ms"]/1000)
    def test_alternate_venue_no_binance_identity_promotion(self):
        s=fixture_sources()
        s["venues"]={"results":{"candle_cutoff_utc":dt.datetime.fromtimestamp(NOW,UTC).isoformat(),"observations":[{"project_id":"geodnet","exchange":"gate","pair":"GEOD_USDT","identity":{"status":"VERIFIED_CONTRACT_MATCH","transfer_status":"VERIFIED_ENABLED"},"market_status":"TRADABLE","identity_eligible_for_same_exchange_research":True,"quote_volume_24h":"500000","book":{"status":"VALID","spread_pct":".1","bid_depth_quote_2pct_observed":"7000","ask_depth_quote_2pct_observed":"7000"},"history":None}]}}
        a=r.compose(s,lambda:NOW+60)["rows"][0]
        self.assertTrue(a["alternative_venues"][0]["liquidity_gate_pass"]);self.assertFalse(a["identity_verified_for_binance"])
        self.assertFalse(a["eligible_for_ranked_research"])
    def test_helium_adapter_zero_not_score(self):
        f={"id":"helium","fundamentals":{"metrics":{"fees":{"status":"OBSERVED_ZERO_ADAPTER","value":{"last7_avg_vs_prior23_avg":None}}}}}
        self.assertEqual(r.fundamentals_component(f)["covered_weight"],0)
    def test_weekly_plan_sunday_supplement(self):
        sunday=int(dt.datetime(2026,12,27,18,tzinfo=UTC).timestamp());s=r.compose(fixture_sources(sunday-60),lambda:sunday)
        r.preserve(self.con,s)
        plan=self.con.execute("SELECT plan_id,kind,payload_text,status FROM notification_plans").fetchone()
        self.assertEqual(plan[0],"weekly:2026-12-27");self.assertEqual(plan[1],"WEEKLY_RESEARCH_SUPPLEMENT")
        self.assertEqual(plan[2],s["research_report_ru"]);self.assertIn("Нет кандидатов",plan[2]);self.assertEqual(plan[3],"PENDING")
        with self.assertRaises(ValueError):r.preserve(self.con,s)
    def test_risk_first_baseline_and_new_exact_event(self):
        f=fixture_sources();set_event(f,event());s=r.compose(f,lambda:NOW+60);r.preserve(self.con,s)
        self.assertFalse(s["risk_baseline_previously_initialized"]);self.assertEqual(s["notification_plan_ids_created"],[])
        t=NOW+86400;f2=fixture_sources(t);set_event(f2,event(date="2027-02-27"));b=r.compose(f2,lambda:t+60);r.preserve(self.con,b)
        self.assertTrue(b["risk_baseline_previously_initialized"]);self.assertEqual(len(b["notification_plan_ids_created"]),1)
        pid=b["notification_plan_ids_created"][0];plan=self.con.execute("SELECT kind,payload_text FROM notification_plans WHERE plan_id=?",(pid,)).fetchone()
        self.assertEqual(plan[0],"VERIFIED_MATERIAL_RISK");self.assertIn("не разблокировка",plan[1]);self.assertIn("https://geodnet.com/news/migration",plan[1])
        t+=86400;f3=fixture_sources(t);set_event(f3,event(date="2027-02-27"));c=r.compose(f3,lambda:t+60);r.preserve(self.con,c)
        self.assertEqual(c["notification_plan_ids_created"],[])
    def test_known_nonmaterial_event_crossing_proxy_not_alert(self):
        def release(f,material):
            ev={"id":"release","type":"TREASURY_RELEASE","date":"2027-01-07","status":"GOVERNANCE_APPROVED_NOT_EXECUTED","gross_tokens":9150000,"immediate_circ_increase":None,
                "gross_pct_of_observed_circulating":7 if material else 1,"source":"https://forum.diadata.org/verified"}
            a=f["stage3"]["assets"][0];a["token_unlock"]["events"]=[ev];a["risks"]=[{"code":"GROSS_RELEASE_MATERIAL","severity":"HIGH","source":ev["source"]}] if material else []
        f=fixture_sources();release(f,False);s=r.compose(f,lambda:NOW+60);r.preserve(self.con,s)
        self.assertEqual(s["material_events"],[]);self.assertEqual(len(s["risk_events_catalog"]),1)
        t=NOW+86400;f=fixture_sources(t);release(f,True);s=r.compose(f,lambda:t+60);r.preserve(self.con,s)
        self.assertEqual(len(s["material_events"]),1);self.assertEqual(s["notification_plan_ids_created"],[])
    def test_missing_stage3_does_not_initialize_risk(self):
        f=fixture_sources();f.pop("stage3");f["states"]["stage3"]="STALE_OR_MISMATCH"
        s=r.compose(f,lambda:NOW+60);r.preserve(self.con,s)
        self.assertIsNone(s["risk_events_catalog"]);self.assertIsNone(self.con.execute("SELECT value FROM meta WHERE key='risk_baseline_initialized'").fetchone())
    def test_bounded_validation_keeps_censored_outcome(self):
        s=r.compose(fixture_sources(),lambda:NOW+60);r.preserve(self.con,s)
        with tempfile.TemporaryDirectory() as name:
            db=Path(name)/"stage2.sqlite";c=sqlite3.connect(db);c.execute("CREATE TABLE checkpoint(scan_id,id,days,payload,measured_at,attempt_id)")
            c.execute("INSERT INTO checkpoint VALUES(?,?,?,?,?,?)",(s["stage2_scan_id"],"geodnet",1,r.canonical({"status":"DELISTED","capture_comparison_ready":False}),NOW+172800,"x"))
            c.execute("INSERT INTO checkpoint VALUES(?,?,?,?,?,?)",(s["stage2_scan_id"],"control",1,r.canonical({"status":"OK","return_pct":2,"hit":{"25":False},"capture_comparison_ready":False}),NOW+172800,"y"))
            c.commit();c.close();before=db.read_bytes()
            result=r.validate_outcomes(self.con,db,lambda:NOW+3*86400)
            self.assertEqual(result["processed"],1);self.assertEqual(before,db.read_bytes())
            saved=json.loads(self.con.execute("SELECT payload FROM validation_results").fetchone()[0])
            self.assertTrue(any(g["statuses"].get("DELISTED")==1 and g["mean_return_pct"] is None for g in saved["groups"]))
            self.assertTrue(all(not g["original_stage2_comparison_ready"] for g in saved["groups"]))
    def test_actual_e2e_readonly_source_digests_and_status(self):
        with tempfile.TemporaryDirectory() as d:
            base=Path(d);stage2=base/"2";stage2.mkdir();stage3=base/"3";stage3.mkdir();stage4=base/"4";stage4.mkdir();out=base/"7"
            now=int(time.time());snap=make_snapshot(now-30);today=r.day(now);sid=r.digest(snap)
            db=stage2/"history.sqlite";c=sqlite3.connect(db);c.execute("CREATE TABLE scans(scan_id,payload,utc_date,version,observed_at)")
            c.execute("INSERT INTO scans VALUES(?,?,?,?,?)",(sid,r.canonical(snap),today,"smallcap-history-shadow/0.1",snap["observed_at"]));c.commit();c.close()
            p3=stage3/(today+"-fixture.json");p3.write_text(r.canonical(stage3_fn(sid,snap)))
            p4=stage4/(today+"-fixture.json");p4.write_text(r.canonical(stage4_fn(sid,snap)))
            dir5=base/"5";dir5.mkdir();db5=dir5/"history.sqlite";p5={"version":"smallcap-onchain-shadow/0.1","prior_context":{"stage2_scan_id":sid},"utc_day":today};d5=r.digest(p5)
            c=sqlite3.connect(db5);c.execute("CREATE TABLE snapshots(day,version,digest,payload)");c.execute("INSERT INTO snapshots VALUES(?,?,?,?)",(today,p5["version"],d5,r.canonical(p5)));c.commit();c.close()
            dir6=base/"6";dir6.mkdir();db6=dir6/"history.sqlite";p6={"version":"smallcap-narrative-shadow/0.1","context":{"stage2_scan_id":sid,"stage3_registry_digest":"a"*64,"stage4_registry_digest":"b"*64,"stage5_snapshot_digest":d5},"project_relative_price":[]};d6=r.digest(p6)
            c=sqlite3.connect(db6);c.execute("CREATE TABLE snapshots(day,version,digest,payload)");c.execute("INSERT INTO snapshots VALUES(?,?,?,?)",(today,p6["version"],d6,r.canonical(p6)));c.commit();c.close()
            before=[p.read_bytes() for p in (db,p3,p4,db5,db6)]
            with contextlib.redirect_stdout(io.StringIO()) as output:r.main(["--out",str(out),"--stage2",str(db),"--stage3",str(stage3),"--stage4",str(stage4),"--stage5",str(db5),"--stage6",str(db6)])
            self.assertIn("CAPTURED",output.getvalue());self.assertEqual(before,[p.read_bytes() for p in (db,p3,p4,db5,db6)])
            with contextlib.redirect_stdout(io.StringIO()) as output:r.main(["--status","--out",str(out)])
            h=json.loads(output.getvalue());self.assertEqual(h["status"],"FRESH");self.assertEqual(h["source_states"]["stage6"],"MATCHED_PRIOR_DIGESTS")
            changed=stage4_fn(sid,snap);changed["stage3_registry_digest"]="wrong";p4.write_text(r.canonical(changed))
            inp=r.read_sources({"stage2":db,"stage3":stage3,"stage4":stage4,"stage5":db5,"stage6":db6},today)
            self.assertEqual(inp["states"]["stage4"],"STALE_OR_MISMATCH");self.assertEqual(inp["states"]["stage6"],"STALE_OR_MISMATCH")
# Avoid local names shadowing fixture constructors.
stage3_fn=stage3;stage4_fn=stage4
class TestVenueRunner(unittest.TestCase):
    def test_durable_budget_and_denial(self):
        c=sqlite3.connect(":memory:");v.init(c);calls=[]
        def fetch(url):
            calls.append(url);raise urllib.error.HTTPError(url,429,"rate",{},None)
        x=v.BudgetFetch(c,fetch,lambda:NOW,sleep=lambda n:None)
        url=ex.GATE+"/spot/tickers"
        with self.assertRaises(urllib.error.HTTPError):x(url)
        y=v.BudgetFetch(c,fetch,lambda:NOW,sleep=lambda n:None)
        with self.assertRaises(ValueError):y(url)
        self.assertEqual(len(calls),1)
    def test_venue_immutable_and_separate_records(self):
        c=sqlite3.connect(":memory:");v.init(c)
        now=dt.datetime.fromtimestamp(NOW,UTC)
        def f(url):
            path=urllib.parse.urlparse(url).path
            if path.endswith("/spot/tickers"):return [{"currency_pair":a+"_USDT","quote_volume":"8"} for a in ex.IDENTITIES],now
            if "/currency_pairs/" in path:
                p=path.rsplit("/",1)[1];return {"id":p,"base":p.split("_")[0],"quote":"USDT","trade_status":"tradable","delisting_time":None},now
            if "/currencies/" in path:return gatecurr(path.rsplit("/",1)[1]),now
            if "/spot/order_book" in path:return book(),now
            if "/spot/candlesticks" in path:return [],now
            if "/public/instruments" in path:return {"code":"0","data":[]},now
            raise AssertionError(path)
        x=v.BudgetFetch(c,f,lambda:NOW,sleep=lambda n:None);s=v.capture(c,x,"a"*64)
        self.assertEqual(len(s["results"]["observations"]),14)
        self.assertLessEqual(s["actual_http_requests"],51)
        sid=v.preserve(c,s);self.assertEqual(v.preserve(c,s),sid)
        altered=dict(s,observed_at=NOW+1)
        with self.assertRaises(ValueError):v.preserve(c,altered)
if __name__=="__main__":unittest.main()
