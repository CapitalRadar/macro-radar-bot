"""CapitalRadar stage5: bounded finalized, per-chain token and known-label balance snapshots."""
from __future__ import annotations
import argparse,collections,datetime as dt,hashlib,json,math,re,sqlite3,time,urllib.error,urllib.parse,urllib.request
from decimal import Decimal,localcontext
from pathlib import Path
UTC=dt.timezone.utc
VERSION="smallcap-onchain-shadow/0.1"
HORIZONS=(7,14,30,90)
ASSETS={"livepeer","iexec-rlc","nosana","geodnet","dia-data","pocket-network","helium"}
RPC_ALLOW={"eth_chainId","eth_getBlockByNumber","eth_call","getGenesisHash","getTokenSupply","getBlockTime","REST_SUPPLY"}
MAX_GLOBAL=41
ALLOWED_HOSTS={"ethereum-rpc.publicnode.com","arb1.arbitrum.io","polygon.drpc.org","api.mainnet.solana.com","api-pocket.blockval.io"}
def canonical(x):
    return json.dumps(x,ensure_ascii=False,sort_keys=True,separators=(",",":"),allow_nan=False)
def digest(x):
    return hashlib.sha256(canonical(x).encode()).hexdigest()
def day(t):
    return dt.datetime.fromtimestamp(t,UTC).date()
def is_evm(addr):
    return isinstance(addr,str) and bool(re.fullmatch("0x[0-9a-f]{40}",addr))
def is_sol(addr):
    return isinstance(addr,str) and bool(re.fullmatch("[1-9A-HJ-NP-Za-km-z]{32,44}",addr))
def nonnegative_integer(x):
    return isinstance(x,int) and not isinstance(x,bool) and x>=0
def decimal_integer_string(x):
    if not isinstance(x,str) or not re.fullmatch("0|[1-9][0-9]*",x) or len(x)>90:raise ValueError("invalid decimal amount")
    return int(x)
def quantity(x):
    if not isinstance(x,str) or not re.fullmatch("0x[0-9a-fA-F]+",x) or len(x)>66:raise ValueError("invalid EVM quantity")
    return int(x,16)
def abi_uint(x):
    if not isinstance(x,str) or not re.fullmatch("0x[0-9a-fA-F]{64}",x):raise ValueError("invalid ABI uint256")
    return int(x,16)
def dec_ok(d):
    return nonnegative_integer(d) and d<=36
def amount_units(raw,decimals):
    raw=int(raw);sign="-" if raw<0 else "";s=str(abs(raw))
    if decimals==0:return sign+s
    s=s.zfill(decimals+1)
    return sign+s[:-decimals]+"."+s[-decimals:]
def validate_registry(reg):
    if not reg.get("version") or not isinstance(reg.get("chains"),dict):raise ValueError("invalid registry")
    dt.date.fromisoformat(reg["checked_on"])
    seen=set()
    if sum(c.get("max_requests",999) for c in reg["chains"].values())>MAX_GLOBAL:raise ValueError("registry exceeds bounded daily budget")
    for chain,c in reg["chains"].items():
        url=urllib.parse.urlparse(c.get("rpc",""))
        if url.scheme!="https" or url.hostname not in ALLOWED_HOSTS or url.username or url.password:raise ValueError("invalid public RPC")
        if c.get("kind") not in ("evm","solana","cosmos_rest_reference"):raise ValueError("unsupported chain")
        if not isinstance(c.get("max_requests"),int) or c["max_requests"]<1:raise ValueError("invalid chain budget")
        if c["kind"]=="evm" and (not nonnegative_integer(c.get("chain_id")) or c.get("finality")!="finalized"):raise ValueError("invalid EVM chain identity")
        if c["kind"]=="solana" and (not is_sol(c.get("genesis_hash")) or c.get("finality")!="finalized"):raise ValueError("invalid Solana identity")
    for token in reg.get("tokens",[]):
        chain=token.get("chain");c=reg["chains"].get(chain)
        if c is None or token.get("asset_id") not in ASSETS or not token.get("source","").startswith("https://") or not token.get("supply_scope"):
            raise ValueError("missing token identity or scope")
        a=token.get("address")
        if (c["kind"]=="evm" and not is_evm(a)) or (c["kind"]=="solana" and not is_sol(a)) or (c["kind"]=="cosmos_rest_reference" and a!="upokt"):
            raise ValueError("invalid token/mint/denom")
        if token.get("decimals_expected") is not None and not dec_ok(token["decimals_expected"]):raise ValueError("bad expected decimals")
        if (chain,a) in seen:raise ValueError("duplicate chain token")
        seen.add((chain,a));wallets=set()
        for label in token.get("labels",[]):
            addr=label.get("address")
            if c["kind"]!="evm" or not is_evm(addr) or addr in wallets or not label.get("source","").startswith("https://") or not label.get("category") or not label.get("claim_status"):
                raise ValueError("invalid/duplicate label address")
            dt.date.fromisoformat(label["source_as_of"])
            wallets.add(addr)
def read_registry(p):
    reg=json.loads(p.read_text(encoding="utf-8"));validate_registry(reg);return reg
def init(c):
    c.executescript("""
    PRAGMA foreign_keys=ON;
    CREATE TABLE IF NOT EXISTS snapshots(day TEXT NOT NULL,version TEXT NOT NULL,digest TEXT NOT NULL UNIQUE,
          observed_at REAL NOT NULL,payload TEXT NOT NULL,PRIMARY KEY(day,version));
    CREATE TABLE IF NOT EXISTS observations(day TEXT NOT NULL,version TEXT NOT NULL,obs_key TEXT NOT NULL,payload TEXT NOT NULL,
          PRIMARY KEY(day,version,obs_key),FOREIGN KEY(day,version) REFERENCES snapshots(day,version));
    CREATE TABLE IF NOT EXISTS request_log(day TEXT NOT NULL,chain TEXT NOT NULL,requested_at REAL NOT NULL,
          method TEXT NOT NULL,status TEXT NOT NULL);
    CREATE INDEX IF NOT EXISTS request_budget ON request_log(day,chain);
    CREATE TABLE IF NOT EXISTS provider_block(day TEXT NOT NULL,chain TEXT NOT NULL,reason TEXT NOT NULL,PRIMARY KEY(day,chain));
    """)
class RpcClient:
    """Only allowlisted public read-only methods with durable day budgets; no retries."""
    def __init__(self,con,reg,transport=None,clock=time.time,deadline_seconds=300):
        self.con=con;self.reg=reg;self.transport=transport or http_transport;self.clock=clock
        self.start=clock();self.capture_day=day(self.start).isoformat();self.deadline=self.start+deadline_seconds
        self.used=collections.Counter();self.statuses=collections.Counter();self.request_id=0
    def request(self,chain,method,params=None):
        if method not in RPC_ALLOW:raise ValueError("RPC method not allowlisted")
        c=self.reg["chains"][chain];now=self.clock()
        def out(status,result=None,reason=None,observed_at=None):
            self.statuses[chain+":"+status]+=1
            return dict(status=status,result=result,reason=reason,observed_at=observed_at)
        allowed={"evm":{"eth_chainId","eth_getBlockByNumber","eth_call"},"solana":{"getGenesisHash","getTokenSupply","getBlockTime"},"cosmos_rest_reference":{"REST_SUPPLY"}}
        if method not in allowed[c["kind"]]:raise ValueError("method not allowed for chain type")
        if day(now).isoformat()!=self.capture_day:return out("UNKNOWN",reason="CAPTURE_DAY_CHANGED")
        if c.get("backoff_until_day") and self.capture_day<c["backoff_until_day"]:
            return out("UNKNOWN",reason="PRIOR_HTTP_503_BACKOFF_NO_RETRY")
        blocked=self.con.execute("SELECT reason FROM provider_block WHERE day=? AND chain=?",(self.capture_day,chain)).fetchone()
        if blocked:return out("UNKNOWN",reason="DAY_PROVIDER_BACKOFF_"+blocked[0])
        total=self.con.execute("SELECT COUNT(*) FROM request_log WHERE day=?",(self.capture_day,)).fetchone()[0]
        used=self.con.execute("SELECT COUNT(*) FROM request_log WHERE day=? AND chain=?",(self.capture_day,chain)).fetchone()[0]
        if now>=self.deadline or total>=MAX_GLOBAL or used>=c["max_requests"]:return out("UNKNOWN",reason="BUDGET_OR_DEADLINE")
        self.request_id+=1;rid=self.request_id;self.used[chain]+=1
        with self.con:
            self.con.execute("INSERT INTO request_log VALUES(?,?,?,?,?)",(self.capture_day,chain,now,method,"ATTEMPT"))
        def block(reason):
            with self.con:self.con.execute("INSERT OR IGNORE INTO provider_block VALUES(?,?,?)",(self.capture_day,chain,reason))
        try:
            code,payload=self.transport(c["rpc"],method,params or [],rid)
            if code in (403,418,429,503):
                block("HTTP_"+str(code));raise ValueError("HTTP_"+str(code))
            if code!=200:raise ValueError("HTTP_"+str(code))
            if method=="REST_SUPPLY":
                if not isinstance(payload,dict):raise ValueError("INVALID_REST_PAYLOAD")
                result=payload
            else:
                if not isinstance(payload,dict) or payload.get("jsonrpc")!="2.0" or type(payload.get("id")) is not int or payload.get("id")!=rid:
                    raise ValueError("RPC_RESPONSE_ID_OR_PROTOCOL_MISMATCH")
                if payload.get("error"):
                    e=payload["error"];errcode=e.get("code") if isinstance(e,dict) else None
                    if errcode in (429,-32005,-32016) or re.search("rate.?limit|too many requests",str(e.get("message","")) if isinstance(e,dict) else "",re.I):
                        block("RPC_RATE_LIMIT")
                    raise ValueError("RPC_ERROR_"+str(errcode))
                if "result" not in payload or payload["result"] is None:raise ValueError("RPC_RESULT_MISSING")
                result=payload["result"]
            with self.con:self.con.execute("UPDATE request_log SET status='OK' WHERE day=? AND chain=? AND requested_at=? AND method=?",(self.capture_day,chain,now,method))
            return out("OK",result=result,observed_at=self.clock())
        except (ValueError,TypeError,KeyError,OSError) as exc:
            with self.con:self.con.execute("UPDATE request_log SET status='FAILED' WHERE day=? AND chain=? AND requested_at=? AND method=?",(self.capture_day,chain,now,method))
            return out("UNKNOWN",reason=str(exc)[:96] if isinstance(exc,ValueError) else type(exc).__name__)
def http_transport(url,method,params,rid):
    if method not in RPC_ALLOW:raise ValueError("disallowed RPC")
    if urllib.parse.urlparse(url).hostname not in ALLOWED_HOSTS:raise ValueError("invalid endpoint host")
    headers={"Accept":"application/json","User-Agent":"CapitalRadarShadow/1.0"}
    body=None
    if method!="REST_SUPPLY":
        headers["Content-Type"]="application/json"
        body=canonical({"jsonrpc":"2.0","id":rid,"method":method,"params":params}).encode()
    req=urllib.request.Request(url,data=body,headers=headers)
    try:
        with urllib.request.urlopen(req,timeout=8) as response:
            if urllib.parse.urlparse(response.geturl()).hostname not in ALLOWED_HOSTS:raise ValueError("unexpected redirect")
            b=response.read(2*1024*1024+1)
            if len(b)>2*1024*1024:raise ValueError("response too large")
            return response.status,json.loads(b)
    except urllib.error.HTTPError as e:return e.code,None
def ok(x):return x.get("status")=="OK"
def token_rows(token,chain_cfg):
    common={"asset_id":token["asset_id"],"symbol":token["symbol"],"chain":token["chain"],"token":token["address"],
            "supply_scope":token["supply_scope"],"token_source":token["source"],"rpc_endpoint":chain_cfg["rpc"],
            "chain_identity":chain_cfg.get("chain_id",chain_cfg.get("genesis_hash")),"finality_required":chain_cfg["finality"]}
    rows=[]
    for label in [None,*token.get("labels",[])]:
        kind="ONCHAIN_TOTAL_SUPPLY" if label is None else "KNOWN_LABEL_BALANCE"
        key=token["chain"]+"|"+token["address"]+"|"+kind+("|"+label["address"] if label else "")
        identity={k:common[k] for k in ("asset_id","chain","token","supply_scope","chain_identity","finality_required")}
        identity.update(kind=kind,label=label)
        rows.append(dict(common,kind=kind,label=label,obs_key=key,comparison_identity=digest(identity),
                         status="UNKNOWN",reason="NOT_OBSERVED",amount_raw=None,decimals=None,amount_units=None,
                         comparable=False,context=None,observed_at=None,excluded_from_independent_whale_score=True))
    return rows
def unknown(row,reason,context=None):
    row.update(status="UNKNOWN",reason=reason,comparable=False,context=context)
def set_amount(row,raw,decimals,context,observed_at,comparable=True,status="FINALIZED_VERIFIED"):
    row.update(status=status,reason=None,amount_raw=str(raw),decimals=decimals,
               amount_units=amount_units(raw,decimals) if decimals is not None else None,
               context=context,observed_at=observed_at,comparable=comparable)
def fresh_timestamp(timestamp,now,capture_day,max_age):
    return nonnegative_integer(timestamp) and -120<=now-timestamp<=max_age and day(timestamp).isoformat()==capture_day
def block_context(payload,client,chain_cfg):
    if not isinstance(payload,dict):raise ValueError("invalid EVM block")
    n=quantity(payload.get("number"));ts=quantity(payload.get("timestamp"));h=payload.get("hash")
    if not isinstance(h,str) or not re.fullmatch("0x[0-9a-fA-F]{64}",h):raise ValueError("invalid block hash")
    if not fresh_timestamp(ts,client.clock(),client.capture_day,1800):raise ValueError("STALE_OR_FUTURE_FINALIZED_BLOCK")
    return {"finality":"finalized","chain_id":chain_cfg["chain_id"],"block_number":n,"block_hash":h.lower(),"block_timestamp":ts}
def capture_evm(client,chain,tokens,cfg):
    grouped=[(t,token_rows(t,cfg)) for t in tokens];flat=[r for _,rr in grouped for r in rr]
    cid=client.request(chain,"eth_chainId")
    try:
        if not ok(cid) or quantity(cid["result"])!=cfg["chain_id"]:raise ValueError("EVM_CHAIN_ID_MISMATCH_OR_UNAVAILABLE")
        b=client.request(chain,"eth_getBlockByNumber",["finalized",False])
        if not ok(b):raise ValueError(b["reason"] or "FINALIZED_BLOCK_UNAVAILABLE")
        ctx=block_context(b["result"],client,cfg)
    except (ValueError,TypeError,KeyError) as exc:
        for r in flat:unknown(r,str(exc))
        return flat
    block_hex=hex(ctx["block_number"])
    for token,rows in grouped:
        supply=rows[0];address=token["address"]
        dec=client.request(chain,"eth_call",[{"to":address,"data":"0x313ce567"},block_hex])
        try:
            decimals=abi_uint(dec["result"]) if ok(dec) else None
            if not dec_ok(decimals) or (token.get("decimals_expected") is not None and decimals!=token["decimals_expected"]):
                raise ValueError("DECIMALS_MISSING_OR_MISMATCH")
        except (ValueError,TypeError) as exc:
            for r in rows:unknown(r,str(exc),ctx)
            continue
        result=client.request(chain,"eth_call",[{"to":address,"data":"0x18160ddd"},block_hex])
        try:
            if not ok(result):raise ValueError(result["reason"] or "SUPPLY_UNAVAILABLE")
            value=abi_uint(result["result"])
            set_amount(supply,value,decimals,ctx,result["observed_at"])
        except (ValueError,TypeError) as exc:
            unknown(supply,str(exc),ctx);value=None
        for row in rows[1:]:
            wallet=row["label"]["address"]
            data="0x70a08231"+"0"*24+wallet[2:]
            res=client.request(chain,"eth_call",[{"to":address,"data":data},block_hex])
            try:
                if not ok(res):raise ValueError(res["reason"] or "BALANCE_UNAVAILABLE")
                raw=abi_uint(res["result"])
                if value is not None and raw>value:
                    set_amount(row,raw,decimals,ctx,res["observed_at"],False,"INCONSISTENT_BALANCE_GT_SUPPLY")
                    row["reason"]="SAME_BLOCK_BALANCE_EXCEEDS_SUPPLY"
                elif value is None:
                    set_amount(row,raw,decimals,ctx,res["observed_at"],False,"OBSERVED_BALANCE_SUPPLY_UNVERIFIED")
                    row["reason"]="SAME_BLOCK_SUPPLY_UNAVAILABLE"
                else:set_amount(row,raw,decimals,ctx,res["observed_at"])
            except (ValueError,TypeError) as exc:unknown(row,str(exc),ctx)
    check=client.request(chain,"eth_getBlockByNumber",[block_hex,False])
    try:
        if not ok(check):raise ValueError(check.get("reason") or "RECHECK_UNAVAILABLE")
        verify=block_context(check["result"],client,cfg)
        if verify["block_hash"]!=ctx["block_hash"] or verify["block_number"]!=ctx["block_number"] or verify["block_timestamp"]!=ctx["block_timestamp"]:
            raise ValueError("FINALIZED_BLOCK_RECHECK_MISMATCH")
        for r in flat:
            if r.get("context"):r["context"]=dict(r["context"],block_rechecked=True)
    except (ValueError,TypeError,KeyError) as exc:
        for r in flat:
            if r.get("context"):r["context"]=dict(r["context"],block_rechecked=False)
            if r["status"]=="FINALIZED_VERIFIED":
                r.update(status="OBSERVED_BLOCK_RECHECK_UNVERIFIED",reason=str(exc),comparable=False)
    return flat
def capture_solana(client,chain,tokens,cfg):
    grouped=[(t,token_rows(t,cfg)) for t in tokens];flat=[r for _,rr in grouped for r in rr]
    g=client.request(chain,"getGenesisHash")
    if not ok(g) or g["result"]!=cfg["genesis_hash"]:
        for r in flat:unknown(r,"SOLANA_GENESIS_MISMATCH_OR_UNAVAILABLE")
        return flat
    for t,rr in grouped:
        row=rr[0]
        result=client.request(chain,"getTokenSupply",[t["address"],{"commitment":"finalized"}])
        try:
            if not ok(result):raise ValueError(result["reason"] or "SUPPLY_UNAVAILABLE")
            data=result["result"];slot=data["context"]["slot"]
            if not nonnegative_integer(slot) or slot<=0:raise ValueError("INVALID_FINALIZED_SLOT")
            val=data["value"];decimals=val["decimals"];raw=decimal_integer_string(val["amount"])
            if raw>2**64-1:raise ValueError("SOLANA_AMOUNT_EXCEEDS_U64")
            if not dec_ok(decimals) or (t.get("decimals_expected") is not None and decimals!=t["decimals_expected"]):
                raise ValueError("DECIMALS_MISSING_OR_MISMATCH")
            ctx={"finality":"finalized","genesis_hash":cfg["genesis_hash"],"context_slot":slot,
                 "block_timestamp":None,"cross_mint_atomic":False}
            bt=client.request(chain,"getBlockTime",[slot])
            if not ok(bt) or not fresh_timestamp(bt["result"],client.clock(),client.capture_day,1200):
                set_amount(row,raw,decimals,ctx,result["observed_at"],False,"OBSERVED_SLOT_TIME_UNVERIFIED")
                row["reason"]="FINALIZED_SLOT_TIME_MISSING_STALE_OR_FUTURE"
            else:
                ctx["block_timestamp"]=bt["result"]
                set_amount(row,raw,decimals,ctx,result["observed_at"])
        except (ValueError,TypeError,KeyError) as exc:unknown(row,str(exc))
    return flat
def capture_rest(client,chain,tokens,cfg):
    rows=[]
    for t in tokens:
        row=token_rows(t,cfg)[0];rows.append(row)
        res=client.request(chain,"REST_SUPPLY")
        try:
            if not ok(res):raise ValueError(res["reason"] or "REST_UNAVAILABLE")
            a=res["result"]["amount"]
            if a["denom"]!=t["address"]:raise ValueError("DENOM_MISMATCH")
            raw=decimal_integer_string(a["amount"])
            set_amount(row,raw,t["decimals_expected"],{"finality":"UNVERIFIED_REST_CONTEXT","chain_id_claim":cfg["chain_id"]},res["observed_at"],False,"REFERENCE_ONLY_UNVERIFIED_FINALITY")
            row["reason"]="REST_NOT_PROVEN_FINALIZED_BLOCK_CONTEXT"
        except (ValueError,TypeError,KeyError) as exc:unknown(row,str(exc))
    return rows
def context_read(db,stage3,stage4,asof_day):
    context={"stage2_status":"UNKNOWN","stage2_scan_id":None,"stage3_status":"UNKNOWN","stage4_status":"UNKNOWN","prior_priority_picks_unmapped":[],"price_context":{},"price_note":"Prior Stage2 observed price, not contemporaneous onchain quote; no causal relationship."}
    if db and db.is_file() and not db.is_symlink():
        try:
            c=sqlite3.connect(db.resolve().as_uri()+"?mode=ro",uri=True,timeout=5)
            try:
                c.execute("PRAGMA query_only=ON")
                row=c.execute("SELECT scan_id,utc_date FROM scans ORDER BY observed_at DESC LIMIT 1").fetchone()
                if row and row[1]==asof_day:
                    context.update(stage2_status="CURRENT_READ_ONLY",stage2_scan_id=row[0])
                    q="SELECT id,payload FROM assets WHERE scan_id=? AND id IN ("+",".join("?" for _ in ASSETS)+")"
                    for cid,body in c.execute(q,(row[0],*sorted(ASSETS))):
                        a=json.loads(body);cg=a.get("cg") or {}
                        try:
                            price=float(cg.get("current_price"))
                            if math.isfinite(price) and price>0:
                                context["price_context"][cid]={"price_usd":price,"source_last_updated":cg.get("last_updated"),"source":"Stage2 CoinGecko observation"}
                        except (TypeError,ValueError):pass
            finally:c.close()
        except (sqlite3.Error,OSError):pass
    for path,key in ((stage3,"stage3"),(stage4,"stage4")):
        if not path or not path.is_dir() or path.is_symlink():continue
        try:
            files=[f for f in path.glob(asof_day+"-*.json") if f.is_file() and not f.is_symlink()]
            if not files:continue
            val=json.loads(max(files,key=lambda p:p.stat().st_mtime).read_text(encoding="utf-8"))
            if val.get("source_utc_date")!=asof_day or not context["stage2_scan_id"] or val.get("stage2_scan_id")!=context["stage2_scan_id"]:continue
            context[key+"_status"]="CURRENT_READ_ONLY"
            if key=="stage3":
                context["prior_priority_picks_unmapped"]=[x for x in val.get("main_research_ids",[]) if x not in ASSETS]
                context["stage3_ethics_hold_ids"]=val.get("ethics_hold_ids",[])
        except (OSError,ValueError,TypeError):continue
    return context
def change_record(con,row,capture_day,horizon):
    old_day=(dt.date.fromisoformat(capture_day)-dt.timedelta(days=horizon)).isoformat()
    result={"days":horizon,"baseline_day":old_day,"status":"UNKNOWN","amount_delta_raw":None,"amount_delta_units":None,"pct_change":None}
    if not row.get("comparable") or row.get("status")!="FINALIZED_VERIFIED":
        result["reason"]="CURRENT_NOT_COMPARABLE_FINALIZED";return result
    old=con.execute("SELECT payload FROM observations WHERE day=? AND version=? AND obs_key=?",(old_day,VERSION,row["obs_key"])).fetchone()
    if old is None:
        result["reason"]="EXACT_BASELINE_DAY_MISSING";return result
    prior=json.loads(old[0])
    if not prior.get("comparable") or prior.get("status")!="FINALIZED_VERIFIED":
        result["reason"]="BASELINE_NOT_COMPARABLE_FINALIZED";return result
    if prior.get("comparison_identity")!=row["comparison_identity"] or prior.get("decimals")!=row["decimals"]:
        result["reason"]="IDENTITY_LABEL_SCOPE_OR_DECIMALS_MISMATCH";return result
    try:
        now=decimal_integer_string(row["amount_raw"]);was=decimal_integer_string(prior["amount_raw"])
    except (ValueError,TypeError):
        result["reason"]="INVALID_RAW_AMOUNT";return result
    delta=now-was
    with localcontext() as ctx:
        ctx.prec=100
        pct=str((Decimal(delta)*100/Decimal(was)).quantize(Decimal("0.00000001"))) if was else None
    result.update(status="EXACT_COMPARABLE_DAY_CHANGE",amount_delta_raw=str(delta),amount_delta_units=amount_units(delta,row["decimals"]),
                  pct_change=pct,reason=None,baseline_raw=str(was),current_raw=str(now))
    if was==0:result["pct_reason"]="BASELINE_ZERO_PERCENT_UNDEFINED"
    return result
def capture(con,reg,client,prior_context=None):
    validate_registry(reg);rows=[]
    for chain,cfg in reg["chains"].items():
        tokens=[t for t in reg["tokens"] if t["chain"]==chain]
        if cfg["kind"]=="evm":rows+=capture_evm(client,chain,tokens,cfg)
        elif cfg["kind"]=="solana":rows+=capture_solana(client,chain,tokens,cfg)
        else:rows+=capture_rest(client,chain,tokens,cfg)
    end=client.clock()
    if day(end).isoformat()!=client.capture_day:
        for r in rows:
            if r["comparable"]:r.update(comparable=False,status="OBSERVED_CROSSED_UTC_DAY",reason="CAPTURE_DAY_CHANGED")
    for r in rows:
        r["changes"]={str(h):change_record(con,r,client.capture_day,h) for h in HORIZONS}
    have=collections.Counter(r["kind"] for r in rows if r["comparable"])
    total=collections.Counter(r["kind"] for r in rows)
    # No summing token representations, no CEX or independent whale inference from known wallets.
    return {"version":VERSION,"utc_day":client.capture_day,"observed_at":end,"started_at":client.start,"registry_version":reg["version"],
            "registry_digest":digest(reg),"registry_checked_on":reg["checked_on"],"prior_context":prior_context or {},
            "rows":rows,"coverage":{"expected":dict(total),"verified_comparable":dict(have),"status_counts":dict(collections.Counter(r["status"] for r in rows))},
            "api_requests_this_run":dict(client.used),"api_status_counts":dict(client.statuses),"unknown_scope":reg.get("unknown_scope",[]),
            "whale_accumulation":{"score":None,"status":"UNKNOWN","independent_holder_inventory":None,"exchange_netflows":None,
                                  "team_selling":None,"new_holders":None,"holder_concentration":None,
                                  "reason":"Known source-labelled infrastructure/allocation/custody balances only; no verified complete holders/CEX labels, not independent whales."},
            "global_supply":{"value":None,"status":"UNKNOWN_NOT_AGGREGATED","reason":"Separate token representations; bridges/migration may duplicate supply."}}
def preserve(con,snap):
    sid=digest(snap)
    existing=con.execute("SELECT digest FROM snapshots WHERE day=? AND version=?",(snap["utc_day"],snap["version"])).fetchone()
    if existing:
        if existing[0]==sid:return sid
        raise ValueError("immutable same-day snapshot conflict")
    with con:
        con.execute("INSERT INTO snapshots VALUES(?,?,?,?,?)",(snap["utc_day"],snap["version"],sid,snap["observed_at"],canonical(snap)))
        for r in snap["rows"]:
            con.execute("INSERT INTO observations VALUES(?,?,?,?)",(snap["utc_day"],snap["version"],r["obs_key"],canonical(r)))
    return sid
def health(con,clock=time.time):
    row=con.execute("SELECT day,digest,payload FROM snapshots ORDER BY observed_at DESC LIMIT 1").fetchone()
    if row is None:return {"status":"NO_STAGE5_SNAPSHOT"}
    d,sid,p=row;s=json.loads(p)
    return {"status":"FRESH" if d==day(clock()).isoformat() else "STALE_OR_GAP","utc_day":d,"digest":sid,
            "coverage":s["coverage"],"api_requests_this_run":s["api_requests_this_run"],"api_status_counts":s["api_status_counts"],
            "available_baseline_changes":{str(h):sum(r["changes"][str(h)]["status"]=="EXACT_COMPARABLE_DAY_CHANGE" for r in s["rows"]) for h in HORIZONS},
            "whale_score":s["whale_accumulation"]["score"],"global_supply":s["global_supply"]["value"]}
def main(argv=None):
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("--out",type=Path,required=True);p.add_argument("--registry",type=Path,default=Path(__file__).with_name("registry.json"))
    p.add_argument("--stage2",type=Path);p.add_argument("--stage3",type=Path);p.add_argument("--stage4",type=Path)
    p.add_argument("--status",action="store_true")
    args=p.parse_args(argv);db=args.out/"history.sqlite"
    if args.out.is_symlink() or db.is_symlink():p.error("output symlink refused")
    if args.status:
        if not db.is_file():print(canonical({"status":"NO_STAGE5_SNAPSHOT"}));return
        c=sqlite3.connect(db.resolve().as_uri()+"?mode=ro",uri=True)
        try:print(canonical(health(c)))
        finally:c.close()
        return
    bases=[x for x in (args.stage2.parent if args.stage2 else None,args.stage3,args.stage4) if x]
    if any(args.out.resolve().is_relative_to(x.resolve()) for x in bases):p.error("output must be separate from prior stages")
    reg=read_registry(args.registry);args.out.mkdir(parents=True,exist_ok=True)
    c=sqlite3.connect(db,timeout=5);init(c)
    try:
        today=day(time.time()).isoformat()
        if c.execute("SELECT 1 FROM snapshots WHERE day=? AND version=?",(today,VERSION)).fetchone():
            print("SMALLCAP5_ALREADY_CAPTURED");return
        ctx=context_read(args.stage2,args.stage3,args.stage4,today)
        client=RpcClient(c,reg);snap=capture(c,reg,client,ctx)
        sid=preserve(c,snap)
        print("SMALLCAP5_CAPTURED",sid,canonical(health(c)))
    finally:c.close()
if __name__=="__main__":main()
