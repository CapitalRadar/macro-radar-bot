"""Offline deterministic fixtures for Stage7; run python -m unittest smallcap7.test_exchanges."""
import datetime as dt
import urllib.error
import unittest
from . import exchanges as e
UTC=dt.timezone.utc
NOW=dt.datetime(2026,12,28,6,6,tzinfo=UTC)
def start(n):
    return int((NOW.replace(hour=0,minute=0)-dt.timedelta(days=n)).timestamp())
def gatebar(n=1,closed="true"):
    return [str(start(n)),"1000","2","3","1","2","500",closed]
def okbar(n=1,closed="1"):
    return [str(start(n)*1000),"2","3","1","2","500","1000","1000",closed]
def gatecurr(asset,disable=False):
    pid,name,chain,addr,source=e.IDENTITIES[asset]
    return {"currency":asset,"name":name,"trade_disabled":False,"delisted":False,
            "chains":[{"name":chain,"addr":addr or "","deposit_disabled":disable,"withdraw_disabled":disable,"withdraw_delayed":False}]}
def book(full=True,cross=False):
    ms=int(NOW.timestamp()*1000)
    return {"bids":[["100","3"],["97" if full else "99","1"]],"asks":[["99" if cross else "101","4"],["104" if full else "102","1"]],"update":ms,"current":ms,"ts":str(ms)}
class Tests(unittest.TestCase):
    def test_gate_contiguous(self):
        x=e.parse_gate_candles([gatebar(n) for n in range(1,181)]+[gatebar(0,"false")],NOW)
        self.assertEqual(x["closed_count"],180);self.assertEqual(x["status"],"VALID");self.assertTrue(x["coverage"]["180"])
    def test_okx_closed(self):
        x=e.parse_okx_candles([okbar(1),okbar(0,"1"),okbar(2,"0")],NOW)
        self.assertEqual(x["closed_count"],1);self.assertEqual(x["unclosed_or_future_count"],2);self.assertFalse(x["coverage"]["31"])
    def test_gap(self):
        x=e.parse_gate_candles([gatebar(1),gatebar(3)],NOW);self.assertEqual(x["gaps"],1);self.assertEqual(x["status"],"PARTIAL_OR_UNKNOWN")
    def test_duplicate(self):
        x=e.parse_gate_candles([gatebar(1),gatebar(1)],NOW);self.assertEqual(x["invalid_count"],1);self.assertFalse(x["coverage"]["31"])
    def test_bad_values(self):
        r=gatebar();r[2]="NaN";x=e.parse_gate_candles([r],NOW);self.assertEqual(x["closed_count"],0)
    def test_unknown_confirmation(self):
        self.assertEqual(e.parse_gate_candles([gatebar(1,"yes")],NOW)["invalid_count"],1)
    def test_depth(self):
        x=e.depth_metrics(book(),"gate",NOW);self.assertEqual(x["status"],"VALID");self.assertEqual(x["bid_depth_quote_2pct_observed"],"300");self.assertEqual(x["ask_depth_quote_2pct_observed"],"404")
    def test_depth_lower_bound(self):
        self.assertEqual(e.depth_metrics(book(False),"gate",NOW)["status"],"LOWER_BOUND_OR_STALE")
    def test_crossed(self):
        with self.assertRaises(ValueError):e.depth_metrics(book(cross=True),"gate",NOW)
    def test_stale(self):
        self.assertFalse(e.depth_metrics(book(),"gate",NOW+dt.timedelta(seconds=121))["fresh"])
    def test_identity(self):
        self.assertEqual(e.gate_identity("LPT",gatecurr("LPT"))["status"],"VERIFIED_CONTRACT_MATCH")
        self.assertEqual(e.gate_identity("POKT",gatecurr("POKT"))["status"],"PROVISIONAL_NATIVE_NETWORK")
        self.assertEqual(e.gate_identity("GEOD",gatecurr("GEOD",True))["transfer_status"],"GEOD_MIGRATION_HOLD")
    def test_geod_sol(self):
        d=gatecurr("GEOD",True);d["chains"].append({"name":"SOL","addr":"7JA5eZdCzztSfQbJvS8aVVxMFfd81Rs9VvwnocV1mKHu","deposit_disabled":False,"withdraw_disabled":False,"withdraw_delayed":False})
        self.assertEqual(e.gate_identity("GEOD",d)["transfer_status"],"VERIFIED_ENABLED")
    def test_wrong_mint(self):
        d=gatecurr("NOS");d["chains"][0]["addr"]=d["chains"][0]["addr"].upper()
        self.assertEqual(e.gate_identity("NOS",d)["status"],"UNKNOWN_OR_MISMATCH")
    def test_collect_fixture(self):
        def f(url):
            from urllib.parse import urlparse,parse_qs
            p=urlparse(url);q=parse_qs(p.query);s=p.path
            if s.endswith("/spot/tickers"):return [{"currency_pair":a+"_USDT","quote_volume":"8"} for a in e.IDENTITIES],NOW
            if "/currency_pairs/" in s:
                pair=s.rsplit("/",1)[1]
                return {"id":pair,"base":pair.split("_")[0],"quote":"USDT","trade_status":"tradable","delisting_time":None},NOW
            if "/currencies/" in s:return gatecurr(s.rsplit("/",1)[1]),NOW
            if "/spot/order_book" in s:return book(),NOW
            if "/spot/candlesticks" in s:return [gatebar()],NOW
            if "/public/instruments" in s:return {"code":"0","data":[{"instId":"LPT-USDT","instType":"SPOT","baseCcy":"LPT","quoteCcy":"USDT","state":"live"}]},NOW
            if "/market/ticker" in s:return {"code":"0","data":[{"instId":"LPT-USDT","volCcy24h":"123","ts":str(int(NOW.timestamp()*1000))}]},NOW
            if "/market/books" in s:return {"code":"0","data":[book()]},NOW
            if "/market/history-candles" in s:return {"code":"0","data":[okbar()]},NOW
            raise AssertionError(url)
        result=e.collect(NOW,f)
        self.assertEqual(result["request_count"],33);self.assertEqual(len(result["observations"]),14)
        geod=next(x for x in result["observations"] if x["asset"]=="GEOD" and x["exchange"]=="gate")
        self.assertFalse(geod["identity_eligible_for_same_exchange_research"])
        ok=next(x for x in result["observations"] if x["asset"]=="LPT" and x["exchange"]=="okx")
        self.assertEqual(ok["quote_volume_24h"],"123");self.assertFalse(ok["identity_eligible_for_same_exchange_research"])
    def test_blocked(self):
        calls=[]
        def f(url):
            calls.append(url);raise urllib.error.HTTPError(url,429,"rate",{},None)
        x=e.collect(NOW,f);self.assertEqual(x["request_count"],2);self.assertEqual(x["blocked_providers"],["gate","okx"]);self.assertEqual(len(calls),2)
    def test_no_live_backdate(self):
        with self.assertRaises(ValueError):e.collect(dt.datetime(2000,1,1,tzinfo=UTC))
    def test_bad_route(self):
        with self.assertRaises(ValueError):e.public_fetch("https://api.gateio.ws/api/v4/spot/orders")
if __name__=="__main__":unittest.main()
