import contextlib,datetime as dt,io,json,sqlite3,tempfile,time,unittest
from pathlib import Path
from unittest.mock import patch
from . import news as r
NOW=int(dt.datetime(2026,12,28,12,tzinfo=r.UTC).timestamp())
def registry():return r.read_registry(Path(__file__).with_name("registry.json"))
def source(sid="lpt",typ="RSS",host="livepeer.org"):
    return {"id":sid,"asset_id":"livepeer","type":typ,"url":"https://"+host+"/blog/feed.xml" if typ=="RSS" else "https://"+host+"/blog","allowed_hosts":[host],"scope":"OFFICIAL_PROJECT","path_prefix":"/blog/"}
RSS=b"""<rss><channel><item><title>Official infrastructure integration update</title><link>https://livepeer.org/blog/a/?utm_source=test</link><guid>abc</guid><pubDate>Sun, 27 Dec 2026 10:00:00 GMT</pubDate><description>first</description></item><item><title>External misleading link</title><link>https://bad.invalid/a</link></item></channel></rss>"""
ATOM=b"""<feed xmlns="http://www.w3.org/2005/Atom"><entry><title>Official governance release update</title><link href="https://livepeer.org/blog/b"/><id>xyz</id><updated>2026-12-28T10:00:00Z</updated></entry></feed>"""
HTML=b"""<html><script type="application/ld+json">{"@graph":[{"@type":"BlogPosting","headline":"Official documented migration update","url":"https://livepeer.org/blog/migration","datePublished":"2026-12-27"}]}</script><article><h2>Official article headline for infrastructure</h2><a href="/blog/article">Read</a><time datetime="2026-12-28T09:00:00Z">Today</time></article><a href="/blog/undated"><h3>Undated official product reference</h3></a><a href="/blog"><h2>Generic blog link</h2></a></html>"""
class TestNews(unittest.TestCase):
    def setUp(self):
        self.con=sqlite3.connect(":memory:");r.init(self.con);self.reg=registry();self.now=NOW;self.calls=[]
    def client(self,tr,deadline=180):
        def wrap(url,headers,hosts):
            self.calls.append(url);self.assertNotIn("Authorization",headers);return tr(url,headers,hosts)
        return r.Client(self.con,self.reg,wrap,lambda:self.now,deadline)
    def test_rss_normalized_url_and_age(self):
        val=r.parse_feed(source())(RSS)
        self.assertEqual(val["observed_entries"],2);self.assertEqual(val["accepted_entries"],1)
        item=val["items"][0]
        self.assertEqual(item["url"],"https://livepeer.org/blog/a")
        self.assertEqual(r.age(item["published"],NOW)["status"],"RECENT_48H")
        self.assertIn("content_revision_digest",item);self.assertNotIn("first",r.canonical(item))
    def test_atom_updated_not_publication(self):
        item=r.parse_feed(source())(ATOM)["items"][0]
        self.assertIsNone(item["published"]["timestamp"])
        self.assertEqual(r.age(item["updated"],NOW)["status"],"RECENT_48H")
        self.assertEqual(r.age(item["published"],NOW)["status"],"UNDATED_OR_UNVERIFIED")
    def test_xml_dtd_refused(self):
        with self.assertRaises(ValueError):r.parse_feed(source())(b"<!DOCTYPE rss [<!ENTITY x 'boom'>]><rss/>")
    def test_html_conservative_and_date_precision(self):
        parsed=r.parse_html(source(typ="HTML"))(HTML)
        found={x["url"].rsplit("/",1)[-1]:x for x in parsed["items"]}
        self.assertEqual(set(found),{"migration","article","undated"})
        self.assertEqual(found["migration"]["published"]["precision"],"DAY")
        self.assertEqual(r.age(found["migration"]["published"],NOW)["status"],"RECENT_DAY_PRECISION")
        self.assertEqual(r.age(found["undated"]["published"],NOW)["status"],"UNDATED_OR_UNVERIFIED")
        self.assertEqual(found["article"]["published"]["precision"],"SECOND")
    def test_future_and_naive_dates_unknown(self):
        self.assertEqual(r.age(r.parse_date("2026-12-29T00:00:00Z"),NOW)["status"],"FUTURE_DATE_UNVERIFIED")
        self.assertEqual(r.parse_date("2026-12-28T11:00:00")["precision"],"UNKNOWN")
    def test_robots_disallowed_never_fetch_html(self):
        s=next(x for x in self.reg["sources"] if x["type"]=="HTML")
        def tr(url,h,hosts):return 200,{},b"User-agent: *\nDisallow: /blog",url
        result=r.source_fetch(self.client(tr),s)
        self.assertEqual(result["status"],"ROBOTS_DISALLOWED")
        self.assertEqual(len(self.calls),1)
    def test_robots_allow_and_html(self):
        s=source(typ="HTML")
        def tr(url,h,hosts):
            return 200,{},b"User-agent: *\nDisallow:" if url.endswith("/robots.txt") else HTML,url
        result=r.source_fetch(self.client(tr),s)
        self.assertEqual(result["status"],"OK")
        self.assertEqual(result["value"]["accepted_entries"],3)
        self.assertEqual(len(self.calls),2)
    def test_robots_403_no_page_and_no_retry(self):
        s=source(typ="HTML")
        c=self.client(lambda u,h,hosts:(403,{},b"",u))
        self.assertEqual(r.source_fetch(c,s)["status"],"UNKNOWN_ROBOTS")
        self.assertEqual(r.source_fetch(c,s)["status"],"UNKNOWN_ROBOTS")
        self.assertEqual(len(self.calls),1)
    def test_robots_404_standard_no_rules(self):
        s=source(typ="HTML")
        c=self.client(lambda u,h,hosts:(404,{},b"",u) if u.endswith("/robots.txt") else (200,{},HTML,u))
        self.assertEqual(r.source_fetch(c,s)["value"]["accepted_entries"],3)
    def test_dedup_title_url_guid_revision(self):
        a=r.parse_feed(source())(RSS)["items"][0]
        x=r.store_story(self.con,a,"2026-12-28",NOW,[])
        self.assertTrue(x["new_story"]);self.assertTrue(x["new_revision"])
        same=r.store_story(self.con,a,"2026-12-28",NOW+1,[])
        self.assertFalse(same["new_story"]);self.assertFalse(same["new_revision"])
        rev=r.parse_feed(source())(RSS.replace(b"first",b"edited"))["items"][0]
        y=r.store_story(self.con,rev,"2026-12-28",NOW+2,[])
        self.assertEqual(x["story_id"],y["story_id"]);self.assertFalse(y["new_story"]);self.assertTrue(y["new_revision"])
        b=r.entry(source("other",host="diadata.org"),a["headline"],"https://diadata.org/blog/related","2026-12-27T10:00:00Z")
        z=r.store_story(self.con,b,"2026-12-28",NOW+3,[])
        self.assertEqual(x["story_id"],z["story_id"])
        self.assertEqual(self.con.execute("SELECT COUNT(*) FROM story_observations").fetchone()[0],3)
    def test_partner_requires_two_official_sources(self):
        a=r.parse_feed(source())(RSS)["items"][0]
        self.assertEqual(r.store_story(self.con,a,"2026-12-28",NOW,[])["partner_claim"]["status"],"CLAIM_REQUIRES_INDEPENDENT_VERIFICATION")
        e={"claim_id":"fixture-only","party_a_url":a["url"],"party_b_url":"https://diadata.org/blog/related","official_both_sides_verified":True}
        self.assertEqual(r.store_story(self.con,a,"2026-12-28",NOW,[e])["partner_claim"]["status"],"VERIFIED_TWO_OFFICIAL_SIDES")
        e["party_b_url"]=a["url"];reg=dict(self.reg,partner_evidence=[e])
        with self.assertRaises(ValueError):r.validate_registry(reg)
    def test_category_mapping_stale_duplicate_outlier(self):
        p=[{"id":"depin","name":"DePIN","market_cap":100,"volume_24h":20,"market_cap_change_24h":2,"updated_at":"2026-12-28T11:59:00Z"},
           {"id":"ai-agents","name":"AI agents","market_cap":100,"volume_24h":500,"market_cap_change_24h":3,"updated_at":"2026-12-28T11:59:00Z"},
           {"id":"oracle","name":"Oracle","market_cap":100,"volume_24h":1,"updated_at":"2026-12-28T05:00:00Z"},
           {"id":"storage","market_cap":100,"volume_24h":1,"updated_at":"2026-12-28T11:59:00Z"}]
        p.append(dict(p[-1]));value=r.category_transform(self.reg)(json.dumps(p).encode())
        rows={x["id"]:x for x in r.category_rows(self.reg,{"status":"OK","observed_at":NOW,"value":value},NOW)}
        self.assertEqual(rows["depin"]["turnover_vol_to_cap_pct"],20)
        self.assertEqual(rows["ai-agents"]["status"],"OUTLIER_REVIEW")
        self.assertEqual(rows["oracle"]["status"],"UNKNOWN_OR_STALE")
        self.assertEqual(rows["storage"]["status"],"UNKNOWN")
        self.assertIn("INTEREST",rows["tokenized-credit"]["ethics_review"])
    def test_category_exact_history_no_flow_claim(self):
        identity="same";old_day="2026-12-21"
        old={"utc_day":old_day,"version":r.VERSION,"observed_at":NOW-7*86400,"categories":[{"id":"depin","comparison_identity":identity,"status":"OBSERVED_CAP_VOLUME_PROXY","market_cap_usd":100,"turnover_vol_to_cap_pct":10}],"btc_anchor":{"price_usd":50}}
        r.preserve(self.con,old)
        rows=[{"id":"depin","comparison_identity":identity,"status":"OBSERVED_CAP_VOLUME_PROXY","market_cap_usd":125,"turnover_vol_to_cap_pct":15}]
        r.category_history(self.con,rows,{"price_usd":55},"2026-12-28")
        x=rows[0]["changes"]["7"]
        self.assertAlmostEqual(x["cap_change_pct"],25);self.assertEqual(x["turnover_change_pp"],5)
        self.assertAlmostEqual(x["btc_relative_cap_proxy_pct"],(1.25/1.1-1)*100)
        self.assertEqual(x["status"],"OBSERVED_CAP_PROXY_NOT_FLOW");self.assertEqual(rows[0]["changes"]["30"]["status"],"UNKNOWN")
    def test_project_relative_and_curated_peers(self):
        ids=["bitcoin","livepeer","nosana","geodnet","pocket-network","helium"]
        now={x:{"price_usd":120 if x!="bitcoin" else 110} for x in ids}
        old={x:{"price_usd":100} for x in ids}
        ctx={"prices_by_day":{"2026-12-28":now,"2026-12-21":old}}
        rows=r.project_returns(self.reg,ctx,"2026-12-28")
        a=next(x for x in rows if x["id"]=="livepeer");v=a["price_changes"]["7"]
        self.assertAlmostEqual(v["btc_relative_pct"],(1.2/1.1-1)*100)
        peer=next(x for x in v["peer_comparison"] if x["theme"]=="depin")
        self.assertEqual(peer["covered_peer_count"],4)
        self.assertAlmostEqual(peer["relative_to_peer_median_pct"],0)
        self.assertFalse(a["sector_membership_verified"])
        self.assertEqual(a["price_changes"]["30"]["status"],"UNKNOWN")
    def test_budget_etag_and_no_retry(self):
        c=self.client(lambda u,h,hosts:(200,{"ETag":"x"},b"{}",u))
        f=lambda b:json.loads(b)
        x=c.fetch(r.CG_URL,f,ttl=1);self.assertEqual(x["status"],"OK")
        self.now+=2
        c=self.client(lambda u,h,hosts:(304,{},b"",u))
        self.assertEqual(c.fetch(r.CG_URL,f,ttl=1)["status"],"NOT_MODIFIED")
        self.now+=2
        c=self.client(lambda u,h,hosts:(429,{},b"",u))
        self.assertEqual(c.fetch(r.CG_URL,f,ttl=1)["status"],"STALE_CACHE")
        before=len(self.calls)
        c=self.client(lambda u,h,hosts:(200,{},b"{}",u))
        self.assertEqual(c.fetch(r.CG_URL,f,ttl=1)["status"],"STALE_CACHE")
        self.assertEqual(len(self.calls),before)
    def test_daily_cap_and_deadline(self):
        c=self.client(lambda u,h,hosts:(200,{},b"{}",u))
        for i in range(20):c.fetch(r.CG_URL+"?test="+str(i),lambda b:json.loads(b))
        self.assertEqual(len(self.calls),16)
        self.now+=86400
        c=self.client(lambda u,h,hosts:(200,{},b"{}",u),deadline=0)
        self.assertEqual(c.fetch(r.CG_URL+"?new",lambda b:json.loads(b))["status"],"UNKNOWN")
    def test_registry_ethics_not_hard_exclusion(self):
        e=self.reg["ethics_review"]["iexec-rlc"]
        self.assertEqual(e["decision"],"REVIEW_PENDING_NO_HARD_EXCLUSION")
    def fake_fetch(self,u,h,hosts):
        if "coingecko" in u:
            data=[{"id":"depin","name":"DePIN","market_cap":100,"volume_24h":10,"market_cap_change_24h":2,"updated_at":r.dt.datetime.fromtimestamp(self.now-10,r.UTC).isoformat()}]
            return 200,{},json.dumps(data).encode(),u
        if u.endswith("/robots.txt"):return 200,{},b"User-agent: *\nDisallow:",u
        # All hosts respond distinct, official nodes. A source may be parseable but has no accepted article from fixture.
        return 200,{},RSS if "feed" in u or u.endswith(".rss") or u.endswith(".xml") else HTML,u
    def test_capture_no_fake_social_and_budget(self):
        s=r.capture(self.con,self.reg,self.client(self.fake_fetch))
        self.assertLessEqual(s["api_requests_this_run"],16)
        self.assertIsNone(s["full_score"]);self.assertIsNone(s["social"]["overall_social_score"]);self.assertIsNone(s["capital_flow_claim"])
        self.assertTrue(any(x["id"]=="depin" for x in s["categories"]))
        self.assertEqual(len(s["project_relative_price"]),7)
    def test_immutable_same_day(self):
        s=r.capture(self.con,self.reg,self.client(self.fake_fetch));sid=r.preserve(self.con,s)
        self.assertEqual(r.preserve(self.con,s),sid)
        altered=dict(s,observed_at=self.now+1)
        with self.assertRaises(ValueError):r.preserve(self.con,altered)
    def test_actual_e2e_readonly_inputs_and_status(self):
        with tempfile.TemporaryDirectory() as name:
            root=Path(name);base=root/"stage2";base.mkdir();stage3=root/"stage3";stage3.mkdir();stage4=root/"stage4";stage4.mkdir();stage5=root/"stage5";stage5.mkdir();out=root/"stage6"
            db=base/"history.sqlite";c=sqlite3.connect(db);c.execute("CREATE TABLE scans(scan_id,observed_at,utc_date,version)")
            c.execute("CREATE TABLE assets(scan_id,id,payload)");self.now=int(time.time());today=r.day(self.now).isoformat();sid="a"*64
            c.execute("INSERT INTO scans VALUES(?,?,?,?)",(sid,self.now,today,"smallcap-history-shadow/0.1"))
            for cid in ("bitcoin","helium"):
                c.execute("INSERT INTO assets VALUES(?,?,?)",(sid,cid,r.canonical({"cg":{"current_price":1.2,"last_updated":dt.datetime.fromtimestamp(self.now-10,r.UTC).isoformat()}})))
            c.commit();c.close()
            p3=stage3/(today+"-fixture.json");p3.write_text(r.canonical({"source_utc_date":today,"stage2_scan_id":sid,"registry_digest":"fixture3","main_research_ids":["unmapped"],"ethics_hold_ids":["dia-data"]}))
            p4=stage4/(today+"-fixture.json");p4.write_text(r.canonical({"source_utc_date":today,"stage2_scan_id":sid,"stage3_registry_digest":"fixture3","registry_digest":"fixture4"}))
            p5=stage5/"history.sqlite";c5=sqlite3.connect(p5);c5.execute("CREATE TABLE snapshots(day,version,digest,payload)");c5.execute("INSERT INTO snapshots VALUES(?,?,?,?)",(today,"smallcap-onchain-shadow/0.1","fixture5",r.canonical({"prior_context":{"stage2_scan_id":sid}})));c5.commit();c5.close()
            before=(db.read_bytes(),p3.read_bytes(),p4.read_bytes(),p5.read_bytes())
            with patch.object(r,"http_get",side_effect=self.fake_fetch),contextlib.redirect_stdout(io.StringIO()) as output:
                r.main(["--out",str(out),"--stage2",str(db),"--stage3",str(stage3),"--stage4",str(stage4),"--stage5",str(stage5),"--registry",str(Path(__file__).with_name("registry.json"))])
            self.assertIn("CAPTURED",output.getvalue());self.assertEqual(before,(db.read_bytes(),p3.read_bytes(),p4.read_bytes(),p5.read_bytes()))
            read=sqlite3.connect(out/"history.sqlite");snap=json.loads(read.execute("SELECT payload FROM snapshots").fetchone()[0]);read.close()
            self.assertEqual(snap["context"]["stage5_status"],"CURRENT_READ_ONLY");self.assertEqual(snap["btc_anchor"]["price_usd"],1.2)
            with contextlib.redirect_stdout(io.StringIO()) as output:r.main(["--status","--out",str(out)])
            h=json.loads(output.getvalue());self.assertEqual(h["status"],"FRESH");self.assertIsNone(h["social_score"])
            with patch.object(r,"http_get",side_effect=AssertionError("repeat network")),contextlib.redirect_stdout(io.StringIO()) as output:
                r.main(["--out",str(out),"--registry",str(Path(__file__).with_name("registry.json"))])
            self.assertIn("ALREADY_CAPTURED",output.getvalue())
if __name__=="__main__":unittest.main()
