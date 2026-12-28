import contextlib,datetime as dt,io,json,sqlite3,tempfile,unittest
from pathlib import Path
from unittest.mock import patch
from . import risk as r
NOW=dt.datetime(2026,12,28,12,tzinfo=r.UTC)
def registry():
    return r.read_registry(Path(__file__).with_name("registry.json"))
def fixture_asset(cid="dia-data",decision="CANDIDATE",watch=True):
    st=r.utc_day_start(NOW.date())
    bars=[[st-i*r.DAY,1,1.3,.8,1,500,st-(i-1)*r.DAY-1,1000000] for i in range(31,0,-1)]
    return {"id":cid,"decision":decision,"reason":"FIXTURE_ONLY","watch":watch,"pair":"DIAUSDT",
            "identity":{"exchange_mapping":"PROVISIONAL_SYMBOL_PRICE"},"cg":{"market_cap":100000000,"fully_diluted_valuation":200000000,
              "circulating_supply":100000000,"total_supply":200000000,"max_supply":200000000,"current_price":1,
              "last_updated":"2026-12-28T11:59:00Z"},"market":{"status":"TRADING"},
            "history_raw":bars,"metrics":{"spread":.1,"bids":30000,"asks":35000},"source_keys":["cg1","day"]}
def fixture_snap(rows=None):
    if rows is None:rows=[fixture_asset(cid) for cid in r.WATCH]
    return {"observed_at":NOW.timestamp(),"coverage":{"comparison_ready":False,"status":"PARTIAL_OBSERVATION"},"assets":rows,"btc_bars_raw":fixture_asset()["history_raw"]}
class TestRisk(unittest.TestCase):
    def setUp(self):
        self.registry=registry();self.snap=fixture_snap()
        self.report=r.analyze(r.digest(self.snap),self.snap,self.registry,lambda:NOW.timestamp())
        self.rows={a["id"]:a for a in self.report["assets"]}
    def test_watch_and_cohort_not_modified(self):
        self.assertEqual(len(self.rows),7)
        self.assertTrue(all(x["decision"]=="CANDIDATE" for x in self.snap["assets"]))
        self.assertIn("dia-data",self.report["ethics_hold_ids"])
        self.assertNotIn("dia-data",self.report["main_research_ids"])
        self.assertEqual(self.report["stage2_coverage"]["status"],"PARTIAL_OBSERVATION")
    def test_DIA_release_exact(self):
        e=self.rows["dia-data"]["token_unlock"]["events"][0]
        self.assertEqual(e["date"],"2027-01-07")
        self.assertEqual(e["days_until"],10)
        self.assertEqual(e["gross_tokens"],9150000)
        self.assertEqual(sum(e["allocations"].values()),9150000)
        self.assertIsNone(e["immediate_circ_increase"])
        self.assertAlmostEqual(e["gross_pct_of_observed_circulating"],9.15)
        self.assertAlmostEqual(e["gross_value_to_observed_30d_avg_turnover"],9.15)
        self.assertIsNone(e["immediate_value_to_observed_30d_avg_turnover"])
        self.assertFalse(self.rows["dia-data"]["critical_exclusion"])
    def test_DIA_windows_and_nonunlock(self):
        w=self.rows["dia-data"]["token_unlock"]["windows"]
        self.assertIsNone(w["7"]["known_gross_tokens"])
        self.assertEqual(w["14"]["known_gross_tokens"],9150000)
        self.assertIsNone(w["14"]["known_immediate_tokens"])
        self.assertEqual(w["14"]["other_event_ids"],["dia-staking-cap-2027-01-07"])
        self.assertFalse(w["14"]["complete_schedule"])
    def test_GEOD_migration_not_unlock(self):
        a=self.rows["geodnet"]
        e=a["token_unlock"]["events"][0];w=a["token_unlock"]["windows"]
        self.assertEqual(e["date"],"2027-02-28")
        self.assertEqual(e["deadline_utc"],"2027-02-28T23:59:00Z")
        self.assertEqual(e["category"],"OTHER_TOKENOMICS_OR_MIGRATION_EVENT")
        self.assertNotIn(e["id"],w["60"]["other_event_ids"])
        self.assertIn(e["id"],w["90"]["other_event_ids"])
        self.assertIsNone(w["90"]["known_gross_tokens"])
        self.assertIn("CHAIN_MIGRATION",[x["code"] for x in a["risks"]])
    def test_HNT_halving_outside_horizon(self):
        self.assertEqual(self.rows["helium"]["token_unlock"]["events"][0]["category"],"OTHER_TOKENOMICS_OR_MIGRATION_EVENT")
        self.assertEqual(self.rows["helium"]["token_unlock"]["windows"]["90"]["other_event_ids"],[])
    def test_RLC_attestation_not_zero_or_score(self):
        a=self.rows["iexec-rlc"]
        self.assertEqual(a["token_unlock"]["coverage"],"NO_PENDING_ATTESTED")
        self.assertIsNone(a["token_unlock"]["windows"]["90"]["known_gross_tokens"])
        part=next(x for x in a["score"]["parts"] if x["criterion"]=="tokenomics_unlock_schedule")
        self.assertIsNone(part["earned"])
        self.assertEqual(part["status"],"PROJECT_ATTESTATION_ONLY_NOT_COMPLETE")
    def test_score_coverage_no_normalization(self):
        a=self.rows["dia-data"];s=a["score"]
        self.assertEqual(s["known_weight_of_100"],15)
        self.assertIsNone(s["full_score"])
        self.assertEqual(sum(p["weight_of_full_100"] for p in s["parts"]),100)
        tc=next(x for x in s["criteria_coverage"] if x["criterion"]=="tokenomics")
        self.assertEqual(tc["known_weight"],10)
        self.assertAlmostEqual(tc["coverage_pct"],66.67)
        self.assertTrue(all(x["coverage_pct"] in (0,100) for x in s["parts"]))
    def test_missing_data_unknown(self):
        row={"id":"unknown-id","watch":True,"decision":"UNKNOWN"}
        a=r.analyze_asset(row,{},fixture_snap([row]),NOW,"2026-12-28")
        self.assertIsNone(a["tokenomics"]["max_supply_reported"])
        self.assertEqual(a["score"]["known_weight_of_100"],0)
        self.assertIsNone(a["score"]["full_score"])
        self.assertIsNone(a["token_unlock"]["windows"]["90"]["known_gross_tokens"])
    def test_critical_supply_excluded(self):
        row=fixture_asset("broken",watch=False)
        row["cg"]["circulating_supply"]=250000000
        a=r.analyze_asset(row,{},fixture_snap([row]),NOW,"2026-12-28")
        self.assertTrue(a["critical_exclusion"]);self.assertFalse(a["eligible_for_main_research"])
    def test_thin_book_venue_exclusion(self):
        row=fixture_asset("thin",watch=False)
        row["metrics"]["asks"]=100
        a=r.analyze_asset(row,{},fixture_snap([row]),NOW,"2026-12-28")
        self.assertTrue(a["critical_exclusion"])
        flag=next(x for x in a["risks"] if x["code"]=="THIN_OBSERVED_BOOK")
        self.assertEqual(flag["scope"],"OBSERVED_BINANCE_VENUE")
    def test_break_not_delisting(self):
        row=fixture_asset("helium");row["market"]["status"]="BREAK"
        a=r.analyze_asset(row,self.registry["projects"]["helium"],fixture_snap([row]),NOW,"2026-12-28")
        self.assertFalse(a["critical_exclusion"])
        d=next(x for x in a["risks"] if x["code"]=="DELISTING")
        self.assertEqual(d["severity"],"UNKNOWN")
    def test_unknown_venue_not_global_exclusion(self):
        row=fixture_asset("nosana");row["market"]=None;row["metrics"]={}
        a=r.analyze_asset(row,self.registry["projects"]["nosana"],fixture_snap([row]),NOW,"2026-12-28")
        self.assertFalse(a["critical_exclusion"])
        self.assertTrue(any(x["code"]=="NO_OBSERVED_BINANCE_MARKET" for x in a["risks"]))
    def test_confirmed_immediate_unlock_critical(self):
        p={"unlock_coverage":"PARTIAL_SCHEDULE","events":[{"id":"test-release","type":"TOKEN_UNLOCK","date":"2027-01-04","status":"OFFICIAL_SCHEDULE_CONFIRMED","gross_tokens":20000000,"immediate_circ_increase":20000000,"source":"https://example.invalid/evidence"}]}
        a=r.analyze_asset(fixture_asset("fixture"),p,self.snap,NOW,"2026-12-28")
        self.assertTrue(a["critical_exclusion"])
        p["events"][0]["status"]="UNVERIFIED"
        a=r.analyze_asset(fixture_asset("fixture"),p,self.snap,NOW,"2026-12-28")
        self.assertFalse(a["critical_exclusion"])
    def test_event_history_confirmed_only(self):
        e={"date":"2026-12-21","status":"GOVERNANCE_APPROVED_NOT_EXECUTED"}
        self.assertEqual(r.observed_reaction(e,fixture_asset(),self.snap["btc_bars_raw"],NOW)["status"],"UNKNOWN")
        e["status"]="EXECUTED_CONFIRMED"
        result=r.observed_reaction(e,fixture_asset(),self.snap["btc_bars_raw"],NOW)
        self.assertEqual(result["status"],"OBSERVED_ASSOCIATION_ONLY")
        self.assertAlmostEqual(result["checkpoints"]["7"]["return_pct"],0)
        self.assertIn("not causal",result["method"])
    def test_calendar_after_source_date_not_future_data(self):
        self.assertEqual(self.rows["dia-data"]["token_unlock"]["events"][0]["historical_reaction"]["reason"],"FUTURE_EVENT")
    def test_registry_reject_invalid_allocations(self):
        p=json.loads(json.dumps(self.registry));p["projects"]["dia-data"]["events"][0]["gross_tokens"]=1
        with self.assertRaises(ValueError):r.validate_registry(p)
    def test_registry_staleness_explicit(self):
        a=r.analyze_asset(fixture_asset("iexec-rlc"),self.registry["projects"]["iexec-rlc"],self.snap,NOW,"2026-10-28")
        self.assertTrue(any(x["code"]=="REGISTRY_STALE" for x in a["risks"]))
    def test_readonly_connection_and_integrity(self):
        con=sqlite3.connect(":memory:")
        con.execute("CREATE TABLE scans(scan_id,payload,observed_at)")
        sid=r.digest(self.snap)
        con.execute("INSERT INTO scans VALUES(?,?,?)",(sid,r.canonical(self.snap),NOW.timestamp()))
        with patch.object(r.sqlite3,"connect",return_value=con) as conn,patch.object(Path,"is_file",return_value=True),patch.object(Path,"is_symlink",return_value=False):
            result=r.read_latest(Path("/no-write-stage2.db"))
            self.assertEqual(result[0],sid)
            self.assertTrue(conn.call_args.args[0].endswith("mode=ro"))
            self.assertTrue(conn.call_args.kwargs["uri"])
    def test_cli_stale_does_not_save(self):
        old=fixture_snap();old["observed_at"]=0+3600
        with patch.object(r,"read_latest",return_value=(r.digest(old),old)),patch.object(r,"save") as save,contextlib.redirect_stdout(io.StringIO()) as output:
            r.main(["--db","/stage2/fake.sqlite","--out","/different/stage3"])
        self.assertIn("SKIPPED_STALE_STAGE2",output.getvalue());save.assert_not_called()
    def test_disk_immutable_and_status(self):
        with tempfile.TemporaryDirectory() as d:
            out=Path(d)/"shadow"
            path,first=r.save(self.report,out);original=path.read_bytes()
            self.assertEqual(first,"CAPTURED")
            later=dict(self.report,generated_at=NOW.timestamp()+1)
            second_path,second=r.save(later,out)
            self.assertEqual(second,"ALREADY_CAPTURED")
            self.assertEqual(path,second_path);self.assertEqual(original,path.read_bytes())
            with contextlib.redirect_stdout(io.StringIO()) as output:
                r.main(["--status","--out",str(out)])
            self.assertEqual(json.loads(output.getvalue())["asset_count"],7)
    def test_real_cli_stage2_readonly(self):
        with tempfile.TemporaryDirectory() as d:
            base=Path(d)/"stage2";base.mkdir()
            db=base/"history.sqlite";out=Path(d)/"stage3"
            c=sqlite3.connect(db)
            c.execute("CREATE TABLE scans(scan_id,payload,observed_at)")
            snap=fixture_snap()
            snap["observed_at"]=dt.datetime.now(r.UTC).timestamp()
            sid=r.digest(snap)
            c.execute("INSERT INTO scans VALUES(?,?,?)",(sid,r.canonical(snap),snap["observed_at"]))
            c.commit();c.close()
            before=db.read_bytes()
            with contextlib.redirect_stdout(io.StringIO()) as output:
                r.main(["--db",str(db),"--out",str(out),"--registry",str(Path(__file__).with_name("registry.json"))])
            self.assertIn("CAPTURED",output.getvalue())
            self.assertEqual(before,db.read_bytes())
            self.assertEqual(sorted(p.name for p in base.iterdir()),["history.sqlite"])
            with contextlib.redirect_stdout(io.StringIO()) as output:
                r.main(["--status","--out",str(out)])
            health=json.loads(output.getvalue())
            self.assertEqual(health["status"],"FRESH")
            self.assertEqual(health["stage2_scan_id"],sid)
            self.assertEqual(health["asset_count"],7)
            self.assertEqual(before,db.read_bytes())
    def test_cli_same_directory_rejected(self):
        with patch.object(r,"read_latest") as read,contextlib.redirect_stderr(io.StringIO()):
            with self.assertRaises(SystemExit):r.main(["--db","/stage2/history.sqlite","--out","/stage2"])
        read.assert_not_called()
if __name__=="__main__":unittest.main()
