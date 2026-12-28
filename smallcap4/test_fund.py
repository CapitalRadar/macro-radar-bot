import contextlib,datetime as dt,io,json,sqlite3,tempfile,unittest,urllib.parse
from pathlib import Path
from unittest.mock import patch
from . import fund as r
NOW=int(dt.datetime(2026,12,28,12,tzinfo=r.UTC).timestamp())
REPO={"name":"livepeer/protocol","status":"OFFICIAL_DOC_LINK","scope":"fixture","source":"https://docs.livepeer.org/network/reference/contracts"}
def registry():return r.read_registry(Path(__file__).with_name("registry.json"))
def commit(n,stamp=NOW-86400,actor=1,bot=False,merge=False,message="Implement"):
    return {"sha":format(n,"040x"),"author":{"id":actor,"login":"automation[bot]" if bot else "human","type":"Bot" if bot else "User"} if actor is not None else None,
            "commit":{"committer":{"date":r.iso(stamp),"email":"NEVER_STORE@example.invalid"},"message":message},
            "parents":[{}]*(2 if merge else 1)}
def meta(repo,branch="main"):
    return {"full_name":repo,"default_branch":branch,"archived":False,"fork":False,"pushed_at":r.iso(NOW-86400)}
def llama_payload():
    return {"protocols":[{"slug":"livepeer","name":"Livepeer","total24h":10,"total7d":70,"total30d":300,"methodologyURL":"https://example.invalid/a"},
                          {"slug":"geodnet","name":"GEODNET","total24h":20,"total7d":140,"total30d":600},
                          {"slug":"helium-network","name":"Helium","total24h":0,"total7d":0,"total30d":0},
                          {"slug":"not-mapped","name":"HNT","total24h":999}]}
class TestFund(unittest.TestCase):
    def setUp(self):
        self.con=sqlite3.connect(":memory:")
        r.init(self.con);self.now=NOW;self.calls=[];self.reg=registry()
    def client(self,transport,max_gh=24,max_ll=3,deadline=140):
        def wrapped(url,h):
            self.calls.append((url,h))
            self.assertNotIn("Authorization",h)
            return transport(url,h)
        return r.BudgetClient(self.con,wrapped,lambda:self.now,deadline,max_gh,max_ll)
    def test_exact_llama_three_distinct_metrics(self):
        c=self.client(lambda u,h:(200,{},llama_payload()))
        ll=r.llama_batch(c,self.reg)
        self.assertEqual(len(self.calls),3)
        f=r.fundamentals(self.reg["projects"]["helium"],ll)
        self.assertEqual(f["metrics"]["fees"]["status"],"OBSERVED_ZERO_ADAPTER")
        self.assertEqual(f["metrics"]["fees"]["value"]["total24h_usd"],0)
        self.assertIn("does not establish zero subscriber revenue",f["metrics"]["fees"]["adapter_scope"])
        self.assertEqual(f["audited_business_revenue"]["status"],"UNKNOWN")
        self.assertEqual(f["active_unique_users"]["count"],None)
        self.assertEqual(f["metrics"]["protocol_revenue"]["data_type"],"dailyRevenue")
        self.assertEqual(f["metrics"]["holder_revenue"]["data_type"],"dailyHoldersRevenue")
    def test_llama_unmapped_unknown_and_no_ticker_join(self):
        c=self.client(lambda u,h:(200,{},llama_payload()))
        ll=r.llama_batch(c,self.reg);f=r.fundamentals(self.reg["projects"]["nosana"],ll)
        self.assertEqual(f["metrics"]["fees"]["status"],"UNKNOWN")
        self.assertIsNone(f["metrics"]["fees"]["value"])
        self.assertIsNone(f["tvl"]["value_usd"])
    def test_partial_adapter_fields_and_trend(self):
        def transport(u,h):
            p=llama_payload();p["protocols"][0]["total24h"]=None
            return 200,{},p
        ll=r.llama_batch(self.client(transport),self.reg)
        m=r.fundamentals(self.reg["projects"]["livepeer"],ll)["metrics"]["fees"]
        self.assertEqual(m["status"],"PARTIAL_ADAPTER")
        self.assertEqual(m["field_status"]["total24h"],"UNKNOWN")
        self.assertAlmostEqual(m["value"]["last7_avg_vs_prior23_avg"],1)
    def test_duplicate_slug_ambiguity(self):
        def tr(u,h):
            p=llama_payload();p["protocols"].append(p["protocols"][0]);return 200,{},p
        ll=r.llama_batch(self.client(tr),self.reg)
        self.assertEqual(r.fundamentals(self.reg["projects"]["livepeer"],ll)["metrics"]["fees"]["status"],"UNKNOWN")
    def test_rolling_budget_persisted(self):
        c=self.client(lambda u,h:(200,{},{"ok":1}),max_gh=2)
        f=lambda p,h:p
        self.assertEqual(c.fetch("github","/x",f)["status"],"OK")
        self.assertEqual(c.fetch("github","/y",f)["status"],"OK")
        c2=self.client(lambda u,h:(200,{},{"ok":1}),max_gh=2)
        self.assertEqual(c2.fetch("github","/z",f)["status"],"UNKNOWN")
        self.assertEqual(len(self.calls),2)
        self.now+=3601
        self.assertEqual(self.client(lambda u,h:(200,{},{"ok":1}),max_gh=2).fetch("github","/z",f)["status"],"OK")
    def test_rate_limit_block_no_retry(self):
        c=self.client(lambda u,h:(429,{"Retry-After":"120"},None))
        self.assertEqual(c.fetch("github","/x",lambda p,h:p)["status"],"UNKNOWN")
        self.assertEqual(c.fetch("github","/y",lambda p,h:p)["status"],"UNKNOWN")
        self.assertEqual(len(self.calls),1)
        self.assertIsNotNone(self.con.execute("SELECT until_at FROM provider_block WHERE provider='github'").fetchone())
    def test_remaining_zero_on_success_blocks_more(self):
        c=self.client(lambda u,h:(200,{"X-RateLimit-Remaining":"0","X-RateLimit-Reset":str(NOW+500)},{"ok":1}))
        self.assertEqual(c.fetch("github","/x",lambda p,h:p)["status"],"OK")
        self.assertEqual(c.fetch("github","/y",lambda p,h:p)["status"],"UNKNOWN")
        self.assertEqual(len(self.calls),1)
    def test_etag_and_stale_cache(self):
        c=self.client(lambda u,h:(200,{"ETag":"test-tag"},{"x":1}))
        a=c.fetch("github","/x",lambda p,h:p,ttl=1)
        self.assertEqual(a["status"],"OK")
        self.assertEqual(c.fetch("github","/x",lambda p,h:p,ttl=1)["status"],"CACHE")
        self.now+=2
        c=self.client(lambda u,h:(304,{},None))
        self.assertEqual(c.fetch("github","/x",lambda p,h:p,ttl=1)["status"],"NOT_MODIFIED")
        self.assertEqual(self.calls[-1][1]["If-None-Match"],"test-tag")
        self.now+=2
        c=self.client(lambda u,h:(500,{},None));x=c.fetch("github","/x",lambda p,h:p,ttl=1)
        self.assertEqual(x["status"],"STALE_CACHE")
        self.assertEqual(x["value"],{"x":1})
    def test_deadline_no_requests(self):
        c=self.client(lambda u,h:(200,{},{}),deadline=0)
        self.assertEqual(c.fetch("llama","/x",lambda p,h:p)["status"],"UNKNOWN")
        self.assertEqual(len(self.calls),0)
    def test_commit_privacy_and_bot_merge(self):
        data=r.commit_transform([commit(1),commit(2,bot=True),commit(3,merge=True),commit(4,actor=None)],{})
        self.assertNotIn("NEVER_STORE",r.canonical(data))
        self.assertTrue(data["entries"][1]["bot"])
        self.assertTrue(data["entries"][2]["merge"])
        self.assertIsNone(data["entries"][3]["actor_id"])
    def test_file_classifier_and_truncation(self):
        def details(name):return {"files":[{"filename":name,"changes":5,"patch":"PRIVATE_NOT_STORED"}]}
        self.assertEqual(r.classify_files(details("docs/a.md"),{})["classification"],"DOCS_ONLY")
        self.assertEqual(r.classify_files(details("package-lock.json"),{})["classification"],"DEPENDENCY_GENERATED_AUTOMATION_ONLY")
        self.assertEqual(r.classify_files(details("src/main.rs"),{})["classification"],"TECHNICAL_CODE_CANDIDATE")
        self.assertEqual(r.classify_files({"files":[{"filename":"src/main.rs","changes":1}]},{})["classification"],"SMALL_CODE_CHANGE_NEEDS_REVIEW")
        self.assertEqual(r.classify_files(details("tests/test_main.py"),{})["classification"],"TEST_ONLY")
        self.assertEqual(r.classify_files(details("src/main.rs"),{"link":'<x>; rel="next"'})["classification"],"UNKNOWN")
        self.assertNotIn("PRIVATE_NOT_STORED",r.canonical(r.classify_files(details("src/main.rs"),{})))
    def test_metadata_identity_mismatch(self):
        with self.assertRaises(ValueError):r.metadata_transform("x/y")(meta("x/z"),{})
    def test_public_repo_stats_lower_bounds(self):
        def tr(u,h):
            path=urllib.parse.urlparse(u).path
            if path=="/repos/livepeer/protocol":return 200,{},meta("livepeer/protocol")
            if path.endswith("/commits"):return 200,{},[commit(1,actor=11),commit(2,actor=12,bot=True),commit(3,actor=13,merge=True),commit(4,actor=11)]
            if "/commits/" in path:
                return 200,{},{"files":[{"filename":"src/main.rs" if path.endswith(format(1,"040x")) else "docs/a.md","changes":5}]}
            if path.endswith("/releases"):return 200,{},[{"tag_name":"v1","published_at":r.iso(NOW-1000)}]
            raise AssertionError(path)
        got=r.sync_repo(self.con,self.client(tr),REPO,NOW)["activity"]["90"]
        self.assertTrue(got["time_window_complete"])
        self.assertEqual(got["observed_commits_lower_bound"],4)
        self.assertEqual(got["observed_linked_nonbot_nonmerge_accounts_lower_bound"],1)
        self.assertEqual(got["technical_file_heuristic_commits_lower_bound"],1)
        self.assertEqual(got["classification_coverage_pct"],100)
        self.assertEqual(got["status"],"OBSERVED_COMPLETE_PUBLIC_WINDOW")
    def test_partial_pagination_resume_and_no_zero(self):
        def tr(u,h):
            url=urllib.parse.urlparse(u);path=url.path
            if path=="/repos/livepeer/protocol":return 200,{},meta("livepeer/protocol")
            if path.endswith("/commits"):
                page=urllib.parse.parse_qs(url.query)["page"][0]
                return (200,{"Link":'<x>; rel="next"'},[commit(1)]) if page=="1" else (200,{},[commit(2,stamp=NOW-2*86400)])
            if path.endswith("/releases"):return 200,{},[]
            raise AssertionError(path)
        a=r.sync_repo(self.con,self.client(tr),REPO,NOW,max_pages=1,max_details=0)["activity"]["90"]
        self.assertFalse(a["time_window_complete"]);self.assertIsNone(a["technical_file_heuristic_commits_lower_bound"])
        self.now+=86400
        b=r.sync_repo(self.con,self.client(tr),REPO,NOW+86400,max_pages=1,max_details=0)["activity"]["90"]
        self.assertEqual(b["observed_commits_lower_bound"],2)
        self.assertFalse(b["time_window_complete"]) # resumed old window, not up-to-date yet
        self.assertEqual(self.con.execute("SELECT next_page FROM repo_sync").fetchone()[0],0)
    def test_incremental_dedup_and_default_branch(self):
        branch=["main"]
        def tr(u,h):
            path=urllib.parse.urlparse(u).path
            if path=="/repos/livepeer/protocol":return 200,{},meta("livepeer/protocol",branch[0])
            if path.endswith("/commits"):return 200,{},[commit(1)]
            if path.endswith("/releases"):return 200,{},[]
            raise AssertionError(path)
        r.sync_repo(self.con,self.client(tr),REPO,NOW,max_details=0)
        self.now+=86400
        r.sync_repo(self.con,self.client(tr),REPO,NOW+86400,max_details=0)
        self.assertEqual(self.con.execute("SELECT count(*) FROM commits").fetchone()[0],1)
        query=[u for u,h in self.calls if "/commits?" in u][-1]
        self.assertEqual(urllib.parse.parse_qs(urllib.parse.urlparse(query).query)["since"][0],r.iso(NOW-1))
        branch[0]="new";self.now+=8*86400
        r.sync_repo(self.con,self.client(tr),REPO,self.now,max_details=0)
        self.assertEqual(self.con.execute("SELECT count(*) FROM commits").fetchone()[0],2)
        self.assertEqual(r.activity(self.con,REPO["name"],self.now)["90"]["observed_commits_lower_bound"],1)
    def test_no_rate_limit_data_is_not_zero(self):
        a=r.sync_repo(self.con,self.client(lambda u,h:(403,{},None)),REPO,NOW)
        self.assertEqual(a["status"],"UNKNOWN_OR_STALE")
        self.assertIsNone(a["activity"]["90"]["observed_commits_lower_bound"])
        self.assertIsNone(a["activity"]["90"]["technical_file_heuristic_commits_lower_bound"])
    def test_provisional_repo_not_queried(self):
        c=self.client(lambda u,h:(_ for _ in ()).throw(AssertionError(u)))
        rr={"name":"geodnet/GEODNET_API","status":"PROVISIONAL_PUBLIC_PARTIAL"}
        self.assertEqual(r.sync_repo(self.con,c,rr,NOW)["status"],"UNKNOWN")
        self.assertEqual(self.calls,[])
    def test_full_snapshot_watch_and_unmapped_pick(self):
        def tr(u,h):
            if "api.llama.fi" in u:return 200,{},llama_payload()
            return 403,{},None
        snap={"observed_at":NOW};risk={"main_research_ids":["unmapped-current-pick"],"registry_digest":"fixture"}
        a=r.analyze(r.digest(snap),snap,risk,self.reg,self.client(tr))
        self.assertEqual(a["asset_count"],8)
        row=next(x for x in a["assets"] if x["id"]=="unmapped-current-pick")
        self.assertEqual(row["identity_status"],"UNKNOWN")
        self.assertIsNone(row["full_score"])
        self.assertEqual(a["api_requests_this_run"],{"llama":3,"github":1})
        self.assertTrue(all(x["full_score"] is None for x in a["assets"]))
    def test_actual_e2e_readonly_inputs_and_status(self):
        with tempfile.TemporaryDirectory() as name:
            root=Path(name);base=root/"stage2";base.mkdir();stage3=root/"stage3";stage3.mkdir();out=root/"stage4"
            db=base/"history.sqlite";c=sqlite3.connect(db);c.execute("CREATE TABLE scans(scan_id,payload,observed_at)")
            now=dt.datetime.now(r.UTC);snap={"observed_at":now.timestamp(),"assets":[]};sid=r.digest(snap)
            c.execute("INSERT INTO scans VALUES(?,?,?)",(sid,r.canonical(snap),now.timestamp()));c.commit();c.close()
            risk={"version":"smallcap-risk-shadow/0.1","stage2_scan_id":sid,"source_utc_date":now.date().isoformat(),"main_research_ids":[],"registry_digest":r.digest({"fixture":True})}
            p=stage3/(now.date().isoformat()+"-fixture.json");p.write_text(r.canonical(risk))
            before=(db.read_bytes(),p.read_bytes())
            def tr(u,h):
                return (200,{},llama_payload()) if "api.llama.fi" in u else (403,{},None)
            with patch.object(r,"http_get",side_effect=tr),contextlib.redirect_stdout(io.StringIO()) as output:
                r.main(["--db",str(db),"--stage3",str(stage3),"--out",str(out),"--registry",str(Path(__file__).with_name("registry.json"))])
            self.assertIn("CAPTURED",output.getvalue());self.assertEqual(before,(db.read_bytes(),p.read_bytes()))
            self.assertEqual(sorted(x.name for x in base.iterdir()),["history.sqlite"])
            with contextlib.redirect_stdout(io.StringIO()) as output:r.main(["--status","--out",str(out)])
            h=json.loads(output.getvalue());self.assertEqual(h["status"],"FRESH");self.assertEqual(h["asset_count"],7)
            with patch.object(r,"http_get",side_effect=AssertionError("repeat network")),contextlib.redirect_stdout(io.StringIO()) as output:
                r.main(["--db",str(db),"--stage3",str(stage3),"--out",str(out),"--registry",str(Path(__file__).with_name("registry.json"))])
            self.assertIn("ALREADY_CAPTURED",output.getvalue())
if __name__=="__main__":unittest.main()
