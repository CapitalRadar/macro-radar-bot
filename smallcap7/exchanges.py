"""Stage 7: read-only, bounded spot exchange evidence. No trades, alerts or DB writes."""
from __future__ import annotations
import datetime as dt
import json
import time
import urllib.parse
import urllib.request
import urllib.error
from decimal import Decimal, InvalidOperation

UTC=dt.timezone.utc
VERSION="smallcap-exchange-shadow/0.1"
GATE="https://api.gateio.ws/api/v4"
OKX="https://www.okx.com/api/v5"
IDENTITIES={
 "LPT":("livepeer","Livepeer","ETH","0x58b6a8a3302369daec383334672404ee733ab239","https://docs.livepeer.org/network/reference/contracts"),
 "RLC":("iexec-rlc","iExec","ETH","0x607f4c5bb672230e8672085532f7e901544a7375","https://medium.com/iex-ec/how-to-handle-your-rlc-tokens-177cf3643a2f"),
 "NOS":("nosana","Nosana","SOL","nosXBVoaCTtYdLvKY6Csb4AC8JCdQKKAaWYtx2ZMoo7","https://learn.nosana.com/programs/token.html"),
 "GEOD":("geodnet","GEODNET","MATIC","0xac0f66379a6d7801d7726d5a943356a172549adb","https://docs.geodnet.com/geod-token/geod-token-introduction"),
 "DIA":("dia-data","DIA","ETH","0x84ca8bc7997272c7cfb4d0cd3d55cd942b3c9419","https://www.diadata.org/app/price/asset/Ethereum/0x84cA8bc7997272c7CfB4D0Cd3D55cd942B3c9419/"),
 "POKT":("pocket-network","Pocket Network","POKT",None,"https://docs.pocket.network/get-started/networks/"),
 "HNT":("helium","Helium","SOL","hntyVP6YFm1Hg25TN9WGLqM12b8TQmcknKrdu1oxWux","https://docs.helium.com/tokens/hnt-token/"),
}
MAX_REQUESTS=51 # Gate ticker+4*7; OKX instruments+3*7
BAR_LIMIT=181
MAX_BODY=3_000_000

def iso(value):
    return value.astimezone(UTC).isoformat()

def num(value, positive=False):
    if isinstance(value,bool):raise ValueError("boolean numeric")
    try:d=Decimal(str(value))
    except (InvalidOperation,ValueError):raise ValueError("invalid decimal")
    if not d.is_finite() or d<0 or (positive and d==0):raise ValueError("invalid numeric range")
    return d

def integer(value):
    d=num(value)
    if d!=d.to_integral_value():raise ValueError("noninteger timestamp")
    return int(d)

def stamp(value, scale=1):
    return dt.datetime.fromtimestamp(integer(value)/scale,UTC)

def utc(value):
    if not isinstance(value,dt.datetime) or value.tzinfo is None:raise ValueError("timezone-aware datetime required")
    return value.astimezone(UTC)

def addr_equal(a,b,chain):
    if not isinstance(a,str) or not a or not b:return False
    return a.casefold()==b.casefold() if chain in {"ETH","MATIC"} else a==b

def gate_identity(asset, data):
    pid,name,chain,addr,source=IDENTITIES[asset]
    if not isinstance(data,dict) or data.get("currency")!=asset:
        return {"status":"UNKNOWN","source":source,"matches":[],"transfer_status":"UNKNOWN"}
    matched=[]
    chains=data.get("chains")
    if not isinstance(chains,list):chains=[]
    for c in chains:
        if not isinstance(c,dict):continue
        if asset=="GEOD" and c.get("name")=="SOL":
            if addr_equal(c.get("addr"),"7JA5eZdCzztSfQbJvS8aVVxMFfd81Rs9VvwnocV1mKHu","SOL"):matched.append(c)
        elif c.get("name")==chain and addr_equal(c.get("addr"),addr,chain):matched.append(c)
    if matched:status="VERIFIED_CONTRACT_MATCH"
    elif asset=="POKT" and isinstance(data.get("name"),str) and data["name"].casefold()==name.casefold() and any(c.get("name")=="POKT" and not c.get("addr") for c in chains if isinstance(c,dict)):
        status="PROVISIONAL_NATIVE_NETWORK"
    else:status="UNKNOWN_OR_MISMATCH"
    enabled=any(c.get("deposit_disabled") is False and c.get("withdraw_disabled") is False and c.get("withdraw_delayed") is False for c in matched)
    transfer=("VERIFIED_ENABLED" if enabled else "RESTRICTED_OR_UNKNOWN") if matched else "UNKNOWN"
    # Migration risk of old chain remains even if Gate restores Polygon operations.
    if asset=="GEOD" and not any(c.get("name")=="SOL" and c.get("deposit_disabled") is False and c.get("withdraw_disabled") is False and c.get("withdraw_delayed") is False for c in matched):transfer="GEOD_MIGRATION_HOLD"
    return {"status":status,"source":source,"registry_checked_on":"2026-12-28","matches":matched,"transfer_status":transfer,
            "currency_tradable":data.get("trade_disabled") is False and data.get("delisted") is False}

def parse_candles(rows,exchange,as_of):
    cutoff=utc(as_of)
    if not isinstance(rows,list) or len(rows)>BAR_LIMIT:raise ValueError("invalid candle response")
    found={};invalid=0;pending=0
    for r in rows:
        try:
            if exchange=="gate":
                ts,qv,c,h,l,o,bv,confirm=r
                t=stamp(ts);closed=confirm=="true" or confirm is True
                recognized=confirm is True or confirm is False or isinstance(confirm,str) and confirm in ("true","false")
            elif exchange=="okx":
                ts,o,h,l,c,bv,_,qv,confirm=r
                t=stamp(ts,1000);closed=confirm=="1";recognized=confirm in ("0","1")
            else:raise ValueError("unsupported exchange")
            if not recognized:raise ValueError("unknown confirmation")
            if t.hour or t.minute or t.second or t.microsecond:raise ValueError("not UTC midnight")
            if not closed or t+dt.timedelta(days=1)>cutoff:pending+=1;continue
            o,h,l,c=(num(x,True) for x in (o,h,l,c));qv,bv=(num(x) for x in (qv,bv))
            if l>min(o,c) or h<max(o,c) or l>h:raise ValueError("invalid OHLC")
            bar={"open_utc":iso(t),"close_utc":iso(t+dt.timedelta(days=1)),"open":str(o),"high":str(h),"low":str(l),"close":str(c),"quote_volume":str(qv),"base_volume":str(bv)}
            if t in found:raise ValueError("duplicate candle")
            found[t]=bar
        except (ValueError,TypeError,OverflowError,InvalidOperation):invalid+=1
    dates=sorted(found)
    gaps=sum((b-a)!=dt.timedelta(days=1) for a,b in zip(dates,dates[1:]))
    last_expected=cutoff.replace(hour=0,minute=0,second=0,microsecond=0)-dt.timedelta(days=1)
    fresh=bool(dates and dates[-1]==last_expected)
    return {"status":"VALID" if dates and not invalid and not gaps and fresh else "PARTIAL_OR_UNKNOWN",
           "closed_count":len(dates),"invalid_count":invalid,"unclosed_or_future_count":pending,"gaps":gaps,"latest_closed_current":fresh,
           "coverage":{str(n):bool(len(dates)>=n and not invalid and not gaps and fresh) for n in (31,90,180)},
           "bars":[found[t] for t in dates]}

def parse_gate_candles(rows,as_of):return parse_candles(rows,"gate",as_of)
def parse_okx_candles(rows,as_of):return parse_candles(rows,"okx",as_of)

def depth_metrics(data,exchange,observed_at):
    # Return quote notional; if a side never crosses the 2% boundary,
    # its observed depth is only a lower bound (do not promote).
    def side(key,reverse):
        rows=data.get(key)
        if not isinstance(rows,list) or not rows or len(rows)>400:raise ValueError("invalid book")
        result=[(num(r[0],True),num(r[1],True)) for r in rows]
        if len(set(p for p,q in result))!=len(result):raise ValueError("duplicate book level")
        return sorted(result,reverse=reverse)
    bids=side("bids",True);asks=side("asks",False)
    bid,ask=bids[0][0],asks[0][0]
    if bid>=ask:raise ValueError("empty/crossed book")
    mid=(bid+ask)/2;lo=mid*Decimal(".98");hi=mid*Decimal("1.02")
    observed_at=utc(observed_at)
    update=stamp(data["update"] if exchange=="gate" else data["ts"],1000)
    current=stamp(data["current"],1000) if exchange=="gate" else update
    lag=(current-update).total_seconds();age=(observed_at-current).total_seconds()
    fresh=(0<=lag<=120 and -10<=age<=120)
    bid_full=bids[-1][0]<=lo;ask_full=asks[-1][0]>=hi
    return {"timestamp_utc":iso(update),"exchange_current_utc":iso(current),"observed_utc":iso(observed_at),
            "fresh":fresh,"best_bid":str(bid),"best_ask":str(ask),"spread_pct":str((ask-bid)/mid*100),
            "bid_depth_quote_2pct_observed":str(sum((p*q for p,q in bids if p>=lo),Decimal(0))),
            "ask_depth_quote_2pct_observed":str(sum((p*q for p,q in asks if p<=hi),Decimal(0))),
            "bid_band_complete":bid_full,"ask_band_complete":ask_full,
            "status":"VALID" if fresh and bid_full and ask_full else "LOWER_BOUND_OR_STALE"}

class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self,*args,**kwargs):return None

def public_fetch(url):
    split=urllib.parse.urlsplit(url)
    if split.scheme!="https" or split.netloc not in {"api.gateio.ws","www.okx.com"}:raise ValueError("unsupported endpoint")
    # Callers use only fixed URLs in collect, no credentials. Restrict explicit routes.
    allowed=("/api/v4/spot/tickers","/api/v4/spot/currency_pairs/","/api/v4/spot/currencies/","/api/v4/spot/order_book","/api/v4/spot/candlesticks","/api/v5/public/instruments","/api/v5/market/ticker","/api/v5/market/books","/api/v5/market/history-candles")
    if not any(split.path==p or p.endswith("/") and split.path.startswith(p) for p in allowed):raise ValueError("route denied")
    request=urllib.request.Request(url,headers={"Accept":"application/json","User-Agent":"CapitalRadar-public-research/0.1"})
    with urllib.request.build_opener(NoRedirect).open(request,timeout=10) as r:
        content=r.read(MAX_BODY+1)
        if len(content)>MAX_BODY:raise ValueError("response too large")
        result=json.loads(content)
    return result,dt.datetime.now(UTC)

def collect(as_of=None,fetch=None):
    """Live snapshot or fixture transport fetch(url)->(decoded_json, observed_datetime).
    Bars are cut at as_of; observation timestamps never backdated. No cohort assignment.
    """
    as_of=utc(as_of or dt.datetime.now(UTC));live=fetch is None
    if live and abs((dt.datetime.now(UTC)-as_of).total_seconds())>120:raise ValueError("live snapshots cannot be backdated")
    fetch=fetch or public_fetch
    count=0;blocked=set();errors=[]
    def req(provider,path):
        nonlocal count
        if provider in blocked:return None,None
        if count>=MAX_REQUESTS:raise RuntimeError("request budget exhausted")
        count+=1
        if live and count>1:time.sleep(.35)
        url=(GATE if provider=="gate" else OKX)+path
        try:
            data,observed=fetch(url);observed=utc(observed)
            if provider=="okx":
                if not isinstance(data,dict) or data.get("code")!="0" or not isinstance(data.get("data"),list):
                    raise ValueError("OKX API error")
                data=data["data"]
            return data,observed
        except urllib.error.HTTPError as e:
            errors.append({"exchange":provider,"path":path,"status":e.code})
            if e.code in (403,429):blocked.add(provider)
        except (ValueError,TypeError,KeyError,OSError) as e:
            errors.append({"exchange":provider,"path":path,"status":"UNKNOWN", "error_type":type(e).__name__})
        return None,None
    records=[]
    tickers,tt=req("gate","/spot/tickers")
    tickers={x.get("currency_pair"):x for x in tickers if isinstance(x,dict)} if isinstance(tickers,list) else {}
    for asset,(pid,*_) in IDENTITIES.items():
        pair=asset+"_USDT";record={"project_id":pid,"asset":asset,"exchange":"gate","pair":pair,"identity":{"status":"UNKNOWN"},"market_status":"UNKNOWN","quote_volume_24h":None,"book":None,"history":None}
        pair_data,pt=req("gate","/spot/currency_pairs/"+pair)
        curr,ct=req("gate","/spot/currencies/"+asset)
        record["identity"]=gate_identity(asset,curr)
        record["identity_observed_utc"]=iso(ct) if ct else None
        record["market_status"]="TRADABLE" if isinstance(pair_data,dict) and pair_data.get("id")==pair and pair_data.get("base")==asset and pair_data.get("quote")=="USDT" and pair_data.get("trade_status")=="tradable" and pair_data.get("delisting_time") in (None,0,"0") else "UNKNOWN_OR_RESTRICTED"
        record["market_observed_utc"]=iso(pt) if pt else None
        try:
            v=tickers[pair]["quote_volume"]
            record["quote_volume_24h"]=str(num(v));record["ticker_observed_utc"]=iso(tt)
        except (KeyError,ValueError,TypeError):pass
        b,bt=req("gate","/spot/order_book?currency_pair="+pair+"&limit=100")
        try:record["book"]=depth_metrics(b,"gate",bt) if b is not None else None
        except (KeyError,ValueError,TypeError,IndexError):pass
        c,ct=req("gate","/spot/candlesticks?currency_pair="+pair+"&interval=1d&limit=181")
        try:record["history"]=parse_gate_candles(c,as_of) if c is not None else None
        except (ValueError,TypeError):pass
        record["history_observed_utc"]=iso(ct) if ct else None
        records.append(record)
    instruments,it=req("okx","/public/instruments?instType=SPOT")
    inst={x.get("instId"):x for x in instruments if isinstance(x,dict)} if isinstance(instruments,list) else {}
    for asset,(pid,*_) in IDENTITIES.items():
        pair=asset+"-USDT";x=inst.get(pair)
        record={"project_id":pid,"asset":asset,"exchange":"okx","pair":pair,"identity":{"status":"PROVISIONAL_SYMBOL_NETWORK_UNVERIFIED"},"market_observed_utc":iso(it) if it else None,"quote_volume_24h":None,"book":None,"history":None}
        valid=isinstance(x,dict) and x.get("instType")=="SPOT" and x.get("baseCcy")==asset and x.get("quoteCcy")=="USDT" and x.get("state")=="live"
        record["market_status"]="TRADABLE" if valid else ("NOT_LISTED_OR_RESTRICTED" if isinstance(instruments,list) else "UNKNOWN")
        if valid:
            t,tt=req("okx","/market/ticker?instId="+pair)
            try:
                if t[0]["instId"]==pair:
                    record["quote_volume_24h"]=str(num(t[0]["volCcy24h"]));record["ticker_timestamp_utc"]=iso(stamp(t[0]["ts"],1000));record["ticker_observed_utc"]=iso(tt)
            except (KeyError,IndexError,ValueError,TypeError):pass
            b,bt=req("okx","/market/books?instId="+pair+"&sz=400")
            try:record["book"]=depth_metrics(b[0],"okx",bt) if b else None
            except (KeyError,ValueError,TypeError,IndexError):pass
            c,ct=req("okx","/market/history-candles?instId="+pair+"&bar=1Dutc&limit=181")
            try:record["history"]=parse_okx_candles(c,as_of) if c is not None else None
            except (ValueError,TypeError):pass
            record["history_observed_utc"]=iso(ct) if ct else None
        records.append(record)
    for r in records:
        # Observations never become actionable or join Binance history merely by symbol.
        r["identity_eligible_for_same_exchange_research"]=r["market_status"]=="TRADABLE" and r["identity"].get("status")=="VERIFIED_CONTRACT_MATCH" and r["identity"].get("transfer_status")=="VERIFIED_ENABLED" and r["identity"].get("currency_tradable") is True
        r["usage"]="SHADOW_RESEARCH_ONLY"
    return {"schema":VERSION,"candle_cutoff_utc":iso(as_of),"observations":records,"request_count":count,"blocked_providers":sorted(blocked),"errors":errors,"cohort_policy":"EXCHANGE_PAIR_SEPARATE_NO_RETROACTIVE_SELECTION"}
