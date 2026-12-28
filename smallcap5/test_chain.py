import contextlib,datetime as dt,io,json,sqlite3,tempfile,time,unittest
from pathlib import Path
from unittest.mock import patch
from . import chain as r
NOW=int(dt.datetime(2026,12,28,12,tzinfo=r.UTC).timestamp())
def registry():return r.read_registry(Path(__file__).with_name("registry.json"))
def abi(n):return "0x"+format(n,"064x")
class TestOnchain(unittest.TestCase):
    def setUp(self):
        self.con=sqlite3.connect(":memory:");r.init(self.con);self.reg=registry()
        self.now=NOW;self.calls=[];self.supply=10**24;self.balance=10**22
        self.chain_by_url={v["rpc"]:k for k,v in self.reg["chains"].items()}
    def fake(self,url,method,params,rid):
        chain=self.chain_by_url[url];cfg=self.reg["chains"][chain]
        self.calls.append((chain,method,params))
        def reply(x):return 200,{"jsonrpc":"2.0","id":rid,"result":x}
        if method=="eth_chainId":return reply(hex(cfg["chain_id"]))
        if method=="eth_getBlockByNumber":
            return reply({"number":"0x100","hash":"0x"+format(cfg["chain_id"],"064x"),"timestamp":hex(self.now-30)})
        if method=="eth_call":
            self.assertEqual(params[1],"0x100")
            sel=params[0]["data"]
            if sel=="0x313ce567":return reply(abi(18))
            if sel=="0x18160ddd":return reply(abi(self.supply))
            if sel.startswith("0x70a08231"):return reply(abi(self.balance))
            raise AssertionError(sel)
        if method=="getGenesisHash":return reply(cfg["genesis_hash"])
        if method=="getTokenSupply":
            t=next(t for t in self.reg["tokens"] if t["chain"]=="solana" and t["address"]==params[0])
            self.assertEqual(params[1]["commitment"],"finalized")
            return reply({"context":{"slot":1234},"value":{"amount":"123456789012","decimals":t["decimals_expected"]}})
        if method=="getBlockTime":return reply(self.now-30)
        if method=="REST_SUPPLY":return 200,{"amount":{"denom":"upokt","amount":"1234567"}}
        raise AssertionError(method)
    def client(self,transport=None,deadline=300):
        return r.RpcClient(self.con,self.reg,transport or self.fake,lambda:self.now,deadline)
    def capture(self,transport=None,deadline=300):
        return r.capture(self.con,self.reg,self.client(transport,deadline))
    def test_registry_counts_and_duplicate_rejected(self):
        self.assertEqual(len(self.reg["tokens"]),9)
        self.assertEqual(sum(len(t["labels"]) for t in self.reg["tokens"]),14)
        self.assertEqual(sum(c["max_requests"] for c in self.reg["chains"].values()),41)
        dup=json.loads(json.dumps(self.reg));dup["tokens"][0]["labels"].append(dup["tokens"][0]["labels"][0])
        with self.assertRaises(ValueError):r.validate_registry(dup)
    def test_fully_verified_scope_except_pokt(self):
        s=self.capture()
        self.assertEqual(len(s["rows"]),23)
        self.assertEqual(s["coverage"]["verified_comparable"],{"ONCHAIN_TOTAL_SUPPLY":8,"KNOWN_LABEL_BALANCE":14})
        self.assertEqual(sum(s["api_requests_this_run"].values()),40)
        self.assertEqual(s["api_requests_this_run"],{"ethereum":13,"arbitrum":8,"polygon":12,"solana":7})
        self.assertTrue(all(x["excluded_from_independent_whale_score"] for x in s["rows"]))
        self.assertIsNone(s["global_supply"]["value"]);self.assertIsNone(s["whale_accumulation"]["score"])
        p=next(x for x in s["rows"] if x["asset_id"]=="pocket-network")
        self.assertEqual(p["reason"],"PRIOR_HTTP_503_BACKOFF_NO_RETRY")
        self.assertNotIn("getTokenLargestAccounts",[x[1] for x in self.calls])
    def test_evm_block_anchored_and_rechecked(self):
        s=self.capture()
        rows=[x for x in s["rows"] if x["chain"]=="ethereum"]
        self.assertTrue(all(x["context"]["block_number"]==256 and x["context"]["block_rechecked"] for x in rows))
        eth_blocks=[x[2][0] for x in self.calls if x[0]=="ethereum" and x[1]=="eth_getBlockByNumber"]
        self.assertEqual(eth_blocks,["finalized","0x100"])
    def test_chain_mismatch_no_eth_call(self):
        def tr(url,m,p,rid):
            if self.chain_by_url[url]=="ethereum" and m=="eth_chainId":
                self.calls.append(("ethereum",m,p));return 200,{"jsonrpc":"2.0","id":rid,"result":"0x2"}
            return self.fake(url,m,p,rid)
        s=self.capture(tr);eth=[x for x in s["rows"] if x["chain"]=="ethereum"]
        self.assertTrue(all(x["status"]=="UNKNOWN" for x in eth))
        self.assertEqual([x[1] for x in self.calls if x[0]=="ethereum"],["eth_chainId"])
        self.assertTrue(any(x["chain"]=="solana" and x["comparable"] for x in s["rows"]))
    def test_finalized_recheck_mismatch_retains_raw_not_comparable(self):
        def tr(url,m,p,rid):
            if self.chain_by_url[url]=="polygon" and m=="eth_getBlockByNumber" and p[0]!="finalized":
                return 200,{"jsonrpc":"2.0","id":rid,"result":{"number":"0x100","hash":"0x"+"f"*64,"timestamp":hex(self.now-30)}}
            return self.fake(url,m,p,rid)
        s=self.capture(tr);rows=[x for x in s["rows"] if x["chain"]=="polygon"]
        self.assertTrue(all(x["amount_raw"] is not None and not x["comparable"] for x in rows))
        self.assertTrue(all(x["status"]=="OBSERVED_BLOCK_RECHECK_UNVERIFIED" for x in rows))
    def test_stale_or_future_block_no_supply(self):
        def tr(url,m,p,rid):
            if self.chain_by_url[url]=="arbitrum" and m=="eth_getBlockByNumber":
                return 200,{"jsonrpc":"2.0","id":rid,"result":{"number":"0x100","hash":"0x"+"a"*64,"timestamp":hex(self.now-4000)}}
            return self.fake(url,m,p,rid)
        s=self.capture(tr);a=[x for x in s["rows"] if x["chain"]=="arbitrum"]
        self.assertTrue(all(x["reason"]=="STALE_OR_FUTURE_FINALIZED_BLOCK" for x in a))
        self.assertFalse(any(x[0]=="arbitrum" and x[1]=="eth_call" for x in self.calls))
    def test_decimals_mismatch(self):
        t=next(t for t in self.reg["tokens"] if t["asset_id"]=="iexec-rlc");t["decimals_expected"]=9
        s=self.capture();a=next(x for x in s["rows"] if x["asset_id"]=="iexec-rlc")
        self.assertEqual(a["reason"],"DECIMALS_MISSING_OR_MISMATCH")
        self.assertIsNone(a["amount_raw"])
    def test_abi_mismatch_not_zero(self):
        def tr(url,m,p,rid):
            if m=="eth_call" and p[0]["to"].endswith("419") and p[0]["data"]=="0x18160ddd":
                return 200,{"jsonrpc":"2.0","id":rid,"result":"0x1"}
            return self.fake(url,m,p,rid)
        s=self.capture(tr);a=next(x for x in s["rows"] if x["asset_id"]=="dia-data" and x["kind"]=="ONCHAIN_TOTAL_SUPPLY")
        self.assertIsNone(a["amount_raw"]);self.assertEqual(a["status"],"UNKNOWN")
    def test_inconsistent_balance_and_zero_valid(self):
        self.balance=self.supply+1;s=self.capture()
        a=next(x for x in s["rows"] if x["kind"]=="KNOWN_LABEL_BALANCE")
        self.assertEqual(a["status"],"INCONSISTENT_BALANCE_GT_SUPPLY");self.assertFalse(a["comparable"])
        self.now+=86400;self.balance=0;s=self.capture()
        a=next(x for x in s["rows"] if x["kind"]=="KNOWN_LABEL_BALANCE")
        self.assertEqual(a["amount_raw"],"0");self.assertTrue(a["comparable"])
    def test_solana_genesis_mismatch(self):
        def tr(url,m,p,rid):
            if m=="getGenesisHash":return 200,{"jsonrpc":"2.0","id":rid,"result":"wrong"}
            return self.fake(url,m,p,rid)
        s=self.capture(tr);a=[x for x in s["rows"] if x["chain"]=="solana"]
        self.assertTrue(all(x["reason"]=="SOLANA_GENESIS_MISMATCH_OR_UNAVAILABLE" for x in a))
        self.assertFalse(any(x[1]=="getTokenSupply" for x in self.calls))
    def test_solana_slot_time_unverified(self):
        def tr(url,m,p,rid):
            if m=="getBlockTime":return 200,{"jsonrpc":"2.0","id":rid,"result":self.now-5000}
            return self.fake(url,m,p,rid)
        s=self.capture(tr);a=[x for x in s["rows"] if x["chain"]=="solana"]
        self.assertTrue(all(x["status"]=="OBSERVED_SLOT_TIME_UNVERIFIED" and x["amount_raw"] is not None and not x["comparable"] for x in a))
    def test_solana_decimals_and_overflow(self):
        def tr(url,m,p,rid):
            if m=="getTokenSupply":return 200,{"jsonrpc":"2.0","id":rid,"result":{"context":{"slot":1234},"value":{"amount":str(2**64),"decimals":9}}}
            return self.fake(url,m,p,rid)
        s=self.capture(tr)
        self.assertTrue(all(x["reason"]=="SOLANA_AMOUNT_EXCEEDS_U64" for x in s["rows"] if x["chain"]=="solana"))
    def test_pokt_reference_not_finalized(self):
        self.now+=86400;s=self.capture();p=next(x for x in s["rows"] if x["asset_id"]=="pocket-network")
        self.assertEqual(p["status"],"REFERENCE_ONLY_UNVERIFIED_FINALITY");self.assertFalse(p["comparable"])
        self.assertEqual(sum(s["api_requests_this_run"].values()),41)
    def test_pokt_503_and_day_budget(self):
        self.now+=86400
        def tr(url,m,p,rid):
            if m=="REST_SUPPLY":return 503,None
            return self.fake(url,m,p,rid)
        c=self.client(tr);res=c.request("pocket","REST_SUPPLY")
        self.assertEqual(res["reason"],"HTTP_503")
        c2=self.client(tr);self.assertEqual(c2.request("pocket","REST_SUPPLY")["reason"],"DAY_PROVIDER_BACKOFF_HTTP_503")
        self.assertEqual(self.con.execute("SELECT COUNT(*) FROM request_log WHERE chain='pocket'").fetchone()[0],1)
    def test_rate_limit_stops_chain_no_bypass(self):
        def tr(url,m,p,rid):
            if self.chain_by_url[url]=="ethereum":return 429,None
            return self.fake(url,m,p,rid)
        s=self.capture(tr)
        self.assertEqual(s["api_requests_this_run"]["ethereum"],1)
        self.assertEqual(self.client(tr).request("ethereum","eth_chainId")["reason"],"DAY_PROVIDER_BACKOFF_HTTP_429")
        self.assertTrue(any(x["chain"]=="arbitrum" and x["comparable"] for x in s["rows"]))
    def test_method_allowlist_and_rpc_id_mismatch(self):
        c=self.client()
        for method in ("getTokenLargestAccounts","eth_sendRawTransaction"):
            with self.assertRaises(ValueError):c.request("solana",method)
        with self.assertRaises(ValueError):c.request("ethereum","getTokenSupply")
        c=self.client(lambda u,m,p,i:(200,{"jsonrpc":"2.0","id":False,"result":"0x1"}))
        self.assertEqual(c.request("ethereum","eth_chainId")["reason"],"RPC_RESPONSE_ID_OR_PROTOCOL_MISMATCH")
    def test_deadline_no_calls_no_fake_zeros(self):
        s=self.capture(deadline=0)
        self.assertEqual(self.calls,[])
        self.assertTrue(all(x["amount_raw"] is None and not x["comparable"] for x in s["rows"]))
    def test_cross_day_capture_never_comparable(self):
        self.now=int(dt.datetime(2026,12,28,23,59,59,tzinfo=r.UTC).timestamp())
        first=True
        def tr(url,m,p,rid):
            nonlocal first
            result=self.fake(url,m,p,rid)
            if first:self.now+=2;first=False
            return result
        data=self.capture(tr)
        self.assertEqual(data["utc_day"],"2026-12-28")
        self.assertTrue(all(not x["comparable"] for x in data["rows"]))
    def test_exact_all_horizons(self):
        original=self.now
        for h in (90,30,14,7):
            self.now=original-h*86400;self.balance=(100-h)*10**18
            r.preserve(self.con,self.capture())
        self.now=original;self.balance=100*10**18;s=self.capture()
        a=next(x for x in s["rows"] if x["kind"]=="KNOWN_LABEL_BALANCE")
        for h in (7,14,30,90):
            self.assertEqual(a["changes"][str(h)]["status"],"EXACT_COMPARABLE_DAY_CHANGE")
            self.assertEqual(a["changes"][str(h)]["amount_delta_raw"],str(h*10**18))
    def test_durable_chain_budget_no_repeat(self):
        s=self.capture()
        c=self.client()
        self.assertEqual(c.request("ethereum","eth_chainId")["reason"],"BUDGET_OR_DEADLINE")
        self.assertEqual(self.con.execute("SELECT COUNT(*) FROM request_log").fetchone()[0],sum(s["api_requests_this_run"].values()))
    def test_exact_7d_delta_and_no_interpolation(self):
        old_now=self.now;self.now-=7*86400;old=self.capture();r.preserve(self.con,old)
        self.now=old_now;self.balance+=10**21;s=self.capture()
        a=next(x for x in s["rows"] if x["kind"]=="KNOWN_LABEL_BALANCE")
        self.assertEqual(a["changes"]["7"]["status"],"EXACT_COMPARABLE_DAY_CHANGE")
        self.assertEqual(a["changes"]["7"]["amount_delta_raw"],str(10**21))
        self.assertEqual(a["changes"]["7"]["amount_delta_units"],"1000.000000000000000000")
        self.assertEqual(a["changes"]["7"]["pct_change"],"10.00000000")
        self.assertEqual(a["changes"]["14"]["reason"],"EXACT_BASELINE_DAY_MISSING")
    def test_label_mismatch_no_delta(self):
        original=self.now;self.now-=7*86400;old=self.capture();r.preserve(self.con,old)
        self.now=original;self.reg["tokens"][0]["labels"][0]["category"]="CHANGED_LABEL"
        now=self.capture();a=next(x for x in now["rows"] if x.get("label") and x["label"]["category"]=="CHANGED_LABEL")
        self.assertEqual(a["changes"]["7"]["reason"],"IDENTITY_LABEL_SCOPE_OR_DECIMALS_MISMATCH")
    def test_zero_baseline_ratio_undefined(self):
        original=self.now;self.now-=7*86400;self.balance=0;r.preserve(self.con,self.capture())
        self.now=original;self.balance=10**18;now=self.capture()
        a=next(x for x in now["rows"] if x["kind"]=="KNOWN_LABEL_BALANCE")
        self.assertEqual(a["changes"]["7"]["amount_delta_raw"],str(10**18))
        self.assertIsNone(a["changes"]["7"]["pct_change"])
        self.assertEqual(a["changes"]["7"]["pct_reason"],"BASELINE_ZERO_PERCENT_UNDEFINED")
    def test_immutable_same_day(self):
        s=self.capture();sid=r.preserve(self.con,s)
        self.assertEqual(r.preserve(self.con,s),sid)
        altered=dict(s,observed_at=self.now+1)
        with self.assertRaises(ValueError):r.preserve(self.con,altered)
    def test_e2e_readonly_inputs_disk_status(self):
        with tempfile.TemporaryDirectory() as d:
            base=Path(d)/"stage2";base.mkdir();stage3=Path(d)/"stage3";stage3.mkdir();stage4=Path(d)/"stage4";stage4.mkdir();out=Path(d)/"stage5"
            db=base/"history.sqlite";c=sqlite3.connect(db);c.execute("CREATE TABLE scans(scan_id,utc_date,observed_at)");c.execute("CREATE TABLE assets(scan_id,id,payload)")
            self.now=int(time.time());today=r.day(self.now).isoformat();sid="a"*64
            c.execute("INSERT INTO scans VALUES(?,?,?)",(sid,today,self.now))
            c.execute("INSERT INTO assets VALUES(?,?,?)",(sid,"helium",r.canonical({"cg":{"current_price":1.23,"last_updated":today+"T00:00:00Z"}})))
            c.commit();c.close()
            p3=stage3/(today+"-fixture.json");p3.write_text(r.canonical({"source_utc_date":today,"stage2_scan_id":sid,"main_research_ids":["unmapped"],"ethics_hold_ids":["dia-data"]}))
            p4=stage4/(today+"-fixture.json");p4.write_text(r.canonical({"source_utc_date":today,"stage2_scan_id":sid}))
            before=(db.read_bytes(),p3.read_bytes(),p4.read_bytes())
            with patch.object(r,"http_transport",side_effect=self.fake),contextlib.redirect_stdout(io.StringIO()) as output:
                r.main(["--out",str(out),"--stage2",str(db),"--stage3",str(stage3),"--stage4",str(stage4),"--registry",str(Path(__file__).with_name("registry.json"))])
            self.assertIn("CAPTURED",output.getvalue())
            self.assertEqual(before,(db.read_bytes(),p3.read_bytes(),p4.read_bytes()))
            read=sqlite3.connect(out/"history.sqlite");snap=json.loads(read.execute("SELECT payload FROM snapshots").fetchone()[0]);read.close()
            self.assertEqual(snap["prior_context"]["price_context"]["helium"]["price_usd"],1.23)
            self.assertEqual(snap["prior_context"]["prior_priority_picks_unmapped"],["unmapped"])
            with contextlib.redirect_stdout(io.StringIO()) as output:r.main(["--status","--out",str(out)])
            h=json.loads(output.getvalue());self.assertEqual(h["status"],"FRESH");self.assertIsNone(h["whale_score"])
            with patch.object(r,"http_transport",side_effect=AssertionError("repeat network")),contextlib.redirect_stdout(io.StringIO()) as output:
                r.main(["--out",str(out),"--registry",str(Path(__file__).with_name("registry.json"))])
            self.assertIn("ALREADY_CAPTURED",output.getvalue())
if __name__=="__main__":unittest.main()
