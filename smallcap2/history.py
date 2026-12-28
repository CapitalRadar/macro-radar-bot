"""Shadow history engine; research only. Never imports or writes v1 output."""
from __future__ import annotations
import argparse, collections, concurrent.futures, datetime as dt, hashlib, json, math, sqlite3, statistics, threading, time, urllib.parse
from pathlib import Path
from smallcap import radar as legacy

UTC=dt.timezone.utc
DAY=86400000
VERSION="smallcap-history-shadow/0.1"
CHECKPOINTS=(1,3,7,14,30,60,90,180)
WATCH=("livepeer","iexec-rlc","nosana","geodnet","dia-data","pocket-network","helium")
# Documented chain claims from stage-1 official project sources; not verified addresses.
WATCH_DOCS={
 "livepeer":(["Arbitrum One","Ethereum legacy"],"https://docs.livepeer.org/network/reference/contracts"),
 "iexec-rlc":(["Ethereum","Arbitrum"],"https://docs.iex.ec/get-started/overview/rlc"),
 "nosana":(["Solana"],"https://nosana.com/token/"),
 "geodnet":(["Polygon","Solana"],"https://docs.geodnet.com/geod-token/geod-token-introduction"),
 "dia-data":(["Ethereum","Lasernet"],"https://www.diadata.org/token/"),
 "pocket-network":(["Shannon Cosmos","wrapped assets on other chains"],"https://docs.pocket.network/protocol/"),
 "helium":(["Solana"],"https://docs.helium.com/tokens/hnt-token/")}
class UpstreamLimit(RuntimeError):
    pass
def canonical(x):
    return json.dumps(x,ensure_ascii=False,sort_keys=True,separators=(",",":"),allow_nan=False)
def digest(x):
    return hashlib.sha256(canonical(x).encode()).hexdigest()
def valid_num(x):
    try:
        n=float(x)
        return n if math.isfinite(n) and n>0 else None
    except (TypeError,ValueError):
        return None
def close_day(t):
    return int(t*1000)//DAY*DAY
def next_day(t):
    return close_day(t)+DAY
def capture(read=legacy.public, clock=time.time, extra_coins=None, previous_pairs=None, extra_observed_at=None):
    """Capture complete *observed* CG pages, prior IDs and explicit watchlist.
    Failure aborts capture; individual history/book failures remain UNKNOWN.
    No token-contract mapping asserted from symbol/price alone.
    """
    sources={}
    stopped=threading.Event()
    def request(k):
        start=clock()
        if stopped.is_set() or start-before>300:
            stopped.set();raise UpstreamLimit("capture deadline or prior rate limit reached")
        try:
            v=read(k)
            sources[k]={"started_at":start,"observed_at":clock(),"status":"OK"}
            return v
        except Exception as e:
            sources[k]={"started_at":start,"observed_at":clock(),"status":"UNKNOWN",
                        "error_type":type(e).__name__,"http_code":getattr(e,"code",None)}
            if getattr(e,"code",None) in (403,418,429):
                stopped.set();raise UpstreamLimit("provider access/rate limit; stop") from None
            raise
    before=clock()
    pages=[request("cg"+str(i)) for i in range(1,5)]
    if not all(isinstance(p,list) and p for p in pages):
        raise ValueError("incomplete CG pagination")
    cg={c["id"]:dict(c) for page in pages for c in page}
    if len(cg)<950:
        raise ValueError("incomplete CG universe")
    ranked_ids=set(cg)
    cg_page={c["id"]:"cg"+str(i) for i,page in enumerate(pages,1) for c in page}
    sources["watchlist"]={"status":"OK" if extra_coins is not None else "UNKNOWN",
                          "observed_at":extra_observed_at,"source":"CoinGecko IDs batch"}
    if extra_coins:
        for c in extra_coins:
            if c["id"] not in cg:
                cg[c["id"]]=dict(c)
                cg_page[c["id"]]="watchlist"
    info=request("info")
    tickers=request("day")
    if not isinstance(info,dict) or not info.get("symbols") or not isinstance(tickers,list) or not tickers:
        raise ValueError("invalid exchange universe")
    markets={s["symbol"]:s for s in info["symbols"]}
    prices={t["symbol"]:t for t in tickers}
    now=clock()
    btc_bars=request("data/BTCUSDT")
    btc=legacy.history(btc_bars,now)
    rows=[]
    seen=collections.Counter(str(c.get("symbol","")).upper() for c in cg.values())
    prev=previous_pairs or {}
    pending=[];to_analyze=[]
    for cid in sorted(set(cg)|set(WATCH)|set(prev)):
        c=cg.get(cid)
        r={"id":cid,"observed_in_ranked_pages":cid in ranked_ids,"watch":cid in WATCH,
           "cg":c,"market":None,"ticker":None,"identity":{"provider":"CoinGecko","id":cid,
            "chain":None,"contract":None,"website":None,"exchange_mapping":"UNKNOWN"},
           "decision":"UNKNOWN","metrics":{},"reason":None,"source_keys":[]}
        rows.append(r)
        if cid in WATCH_DOCS:
            chains,doc=WATCH_DOCS[cid]
            r["identity"].update(chain_claims=chains,chain_status="DOCUMENTED_CLAIM",
                                 website=doc,website_status="DOCUMENTED_OFFICIAL_LINK",
                                 contract_status="UNKNOWN",source_date="2026-12-28")
        if c is None:
            r["reason"]="MISSING_CG_OBSERVATION"
            # Preserve prior mapping for review; do not infer a delisting because CG rank changed.
            old=prev.get(cid)
            if old:
                r["market"]=markets.get(old)
                r["pair"]=old
                r["prior_market_pair"]=old
                r["market_presence"]="LISTED" if old in markets else "ABSENT_FROM_EXCHANGEINFO"
            continue
        sym=str(c.get("symbol","")).upper()
        pair=sym+"USDT"
        market=markets.get(pair)
        ticker=prices.get(pair)
        r.update(market=market,ticker=ticker,pair=pair,source_keys=[cg_page.get(cid,"UNKNOWN"),"info","day"],
                 market_presence="LISTED" if market is not None else "ABSENT_FROM_EXCHANGEINFO")
        cap=valid_num(c.get("market_cap"))
        rank=valid_num(c.get("market_cap_rank"))
        if rank is None or cap is None:
            r["reason"]="UNKNOWN_RANK_OR_CAP"; continue
        def reject(reason):
            r.update(decision="REJECT",reason=reason)
        if not (150<=rank<=1000 and 5e6<=cap<=150e6):
            reject("OUTSIDE_CAP_RANK"); continue
        if sym in legacy.EXCLUDE:
            reject("EXCLUDED_SYMBOL"); continue
        if seen[sym]!=1:
            reject("AMBIGUOUS_SYMBOL"); continue
        if not legacy.re.fullmatch("[A-Z0-9]{1,24}",sym) or not legacy.re.fullmatch("[a-z0-9_-]+",cid):
            reject("UNSUPPORTED_SYMBOL"); continue
        if not c.get("name"):
            r["reason"]="UNKNOWN_NAME"; continue
        if "USD" in sym or legacy.DERIVED.search(c["name"]):
            reject("DERIVED_OR_STABLE"); continue
        if market is None or market.get("status")!="TRADING" or not market.get("isSpotTradingAllowed") or market.get("quoteAsset")!="USDT":
            reject("NO_TRADING_SPOT_PAIR"); continue
        if ticker is None:
            r["reason"]="MISSING_TICKER"; continue
        try:
            cg_time=dt.datetime.fromisoformat(c["last_updated"].replace("Z","+00:00")).timestamp()
            ticker_time=ticker["closeTime"]/1000
            r["source_times"]={"cg":cg_time,"ticker":ticker_time}
            if not(-120<=now-cg_time<=1800 and -120<=now-ticker_time<=900):
                r["reason"]="STALE_SOURCE"; continue
            price=legacy.number(ticker["lastPrice"])
            cg_price=legacy.number(c["current_price"])
            volume=legacy.number(ticker["quoteVolume"])
            if abs(price/cg_price-1)>.05:
                reject("PRICE_MISMATCH"); continue
            r["identity"]["exchange_mapping"]="PROVISIONAL_SYMBOL_PRICE"
            if volume<200000:
                reject("LOW_TURNOVER"); continue
            fdv=valid_num(c.get("fully_diluted_valuation"))
            change=float(ticker["priceChangePercent"])
            if not math.isfinite(change):
                r["reason"]="UNKNOWN_24H_CHANGE"; continue
            m=dict(id=cid,pair=pair,cap=cap,price=price,volume=volume,fdv=fdv,change=change)
            to_analyze.append((r,m))
        except (ValueError,TypeError,KeyError,IndexError,OSError,ArithmeticError):
            r["reason"]="MISSING_OR_INVALID_TICKER"
    def analyze(item):
        r,m=item
        pair=m["pair"];cid=r["id"]
        try:
            key="data/"+pair
            r["source_keys"].append(key)
            b=request(key)
            r["history_raw"]=b
            h=legacy.history(b,now)
            rs=100*(h["week"]/btc["week"]-1)
            r["metrics"]={**m,**h,"rs":rs,"fdv_status":"OK" if fdv else "UNKNOWN"}
            ret=legacy.momentum(m,b,btc,now)
            if ret!="watch":
                r.update(decision="REJECT",reason="MOMENTUM_"+ret.upper()); return None
            r["metrics"]["legacy_pre_depth_score"]=m["score"]
            r.update(decision="CONTROL",reason="OUTSIDE_BOOK_SHORTLIST")
            return r,m
        except (ValueError,TypeError,KeyError,IndexError,OSError,ArithmeticError):
            r["reason"]="MISSING_OR_INVALID_HISTORY"
            return None
        except UpstreamLimit:
            r["reason"]="REQUEST_LIMIT_OR_DEADLINE"
            return None
    # Bounded concurrent network I/O; no parallel heavy CPU jobs or overlap with advance.
    # Fixed research queue cap by observed CG rank, never silently classify deferred rows.
    to_analyze.sort(key=lambda t:(t[0]["cg"]["market_cap_rank"],t[0]["id"]))
    for r,_ in to_analyze[180:]:
        r["reason"]="HISTORY_BUDGET_DEFERRED"
    with concurrent.futures.ThreadPoolExecutor(max_workers=3) as pool:
        pending=[x for x in pool.map(analyze,to_analyze[:180]) if x is not None]
    pending.sort(key=lambda t:(-t[1]["score"],t[0]["id"]))
    def inspect(item):
        r,m=item
        key="books/"+r["pair"]
        r["source_keys"].append(key)
        try:
            raw=request(key)
            r["book_raw"]=raw
            d=legacy.depth(raw,m["price"])
            r["metrics"].update(d)
            if d["spread"]>.5 or min(d["bids"],d["asks"])<5000:
                r.update(decision="REJECT",reason="THIN_BOOK"); return
            r["metrics"]["legacy_score"]=round(m["score"]+15*min(1,min(d["bids"],d["asks"])/50000),2)
            r.update(decision="CANDIDATE",reason="PASSED_LEGACY_FILTERS")
        except (ValueError,TypeError,KeyError,IndexError,OSError,ArithmeticError):
            r.update(decision="UNKNOWN",reason="MISSING_OR_INVALID_BOOK")
        except UpstreamLimit:
            r.update(decision="UNKNOWN",reason="REQUEST_LIMIT_OR_DEADLINE")
    with concurrent.futures.ThreadPoolExecutor(max_workers=3) as pool:
        list(pool.map(inspect,pending[:25]))
    qualified=sorted((r for r in rows if r["decision"]=="CANDIDATE"),key=lambda r:(-r["metrics"]["legacy_score"],r["id"]))
    for i,r in enumerate(qualified,1):
        r["candidate_rank"]=i
    end=clock()
    if end-now>900:
        raise ValueError("observation too old")
    hist_requested=len(to_analyze)
    hist_valid=sum("week" in r["metrics"] for r in rows)
    books_requested=min(25,len(pending))
    books_valid=sum("spread" in r["metrics"] for r in rows)
    source_unknown=sum(r["reason"] in ("UNKNOWN_RANK_OR_CAP","UNKNOWN_NAME","STALE_SOURCE","MISSING_TICKER","MISSING_OR_INVALID_TICKER","UNKNOWN_24H_CHANGE") for r in rows if r["observed_in_ranked_pages"])
    coverage={"ranked_expected":1000,"ranked_observed":len(ranked_ids),
              "history_required":hist_requested,"history_attempted":sum(k.startswith("data/") and k!="data/BTCUSDT" for k in sources),"history_valid":hist_valid,
              "books_required":books_requested,"books_attempted":sum(k.startswith("books/") for k in sources),
              "books_valid":books_valid,"required_source_unknown":source_unknown,
              "request_limit_or_deadline":stopped.is_set()}
    coverage["base_sources_ok"]=all(sources.get(k,{}).get("status")=="OK" for k in ("cg1","cg2","cg3","cg4","info","day","data/BTCUSDT"))
    coverage["history_fraction"]=hist_valid/hist_requested if hist_requested else 1.0
    coverage["books_fraction"]=books_valid/books_requested if books_requested else 1.0
    coverage["effective_history_fraction"]=hist_valid/(hist_requested+source_unknown) if hist_requested+source_unknown else 1.0
    coverage["collection_ready"]=(coverage["base_sources_ok"] and len(ranked_ids)>=950 and coverage["history_fraction"]>=.8 and coverage["effective_history_fraction"]>=.8 and coverage["books_fraction"]>=.8)
    coverage["comparison_ready"]=(len(ranked_ids)==1000 and hist_requested==hist_valid and books_requested==books_valid and source_unknown==0 and not stopped.is_set())
    coverage["status"]="OBSERVED_COMPLETE" if coverage["comparison_ready"] else "PARTIAL_OBSERVATION"
    return {"version":VERSION,"coverage":coverage,"code_sha256":hashlib.sha256(Path(__file__).read_bytes()).hexdigest() if Path(__file__).is_file() else None,"started_at":before,"observed_at":end,"utc_date":dt.datetime.fromtimestamp(end,UTC).date().isoformat(),
            "entry_bar_open_ms":next_day(end),"ranked_count":len(ranked_ids),
            "sources":sources,"btc":btc,"btc_bars_raw":btc_bars,
            "market_phase":{"rule":"BTC 7 closed UTC days ±3% research heuristic",
                            "label":"RISING" if btc["week"]>=1.03 else "FALLING" if btc["week"]<=.97 else "RANGE"},
            "assets":rows}
def init(con):
    con.executescript("""
    PRAGMA foreign_keys=ON;
    CREATE TABLE IF NOT EXISTS scans(
      scan_id TEXT PRIMARY KEY, version TEXT NOT NULL, utc_date TEXT NOT NULL,
      observed_at REAL NOT NULL, entry_ms INTEGER NOT NULL, payload TEXT NOT NULL,
      UNIQUE(version,utc_date));
    CREATE TABLE IF NOT EXISTS assets(
      scan_id TEXT NOT NULL REFERENCES scans(scan_id), id TEXT NOT NULL,
      decision TEXT NOT NULL, reason TEXT, pair TEXT, first_seen REAL, first_candidate_at REAL,
      cap REAL, payload TEXT NOT NULL, PRIMARY KEY(scan_id,id));
    CREATE TABLE IF NOT EXISTS checkpoint(
      scan_id TEXT NOT NULL,id TEXT NOT NULL,days INTEGER NOT NULL,
      measured_at REAL NOT NULL,status TEXT NOT NULL,payload TEXT NOT NULL, attempt_id TEXT NOT NULL,
      PRIMARY KEY(scan_id,id,days,attempt_id),FOREIGN KEY(scan_id,id) REFERENCES assets(scan_id,id));
    CREATE INDEX IF NOT EXISTS asset_id ON assets(id);
    CREATE TABLE IF NOT EXISTS jobs(
      scan_id TEXT NOT NULL REFERENCES scans(scan_id),days INTEGER NOT NULL,
      due_ms INTEGER NOT NULL,status TEXT NOT NULL, next_retry_ms INTEGER NOT NULL DEFAULT 0,
      PRIMARY KEY(scan_id,days));
    CREATE TABLE IF NOT EXISTS market_bars(
      pair TEXT NOT NULL,start_ms INTEGER NOT NULL,payload TEXT NOT NULL,
      first_observed_at REAL NOT NULL,PRIMARY KEY(pair,start_ms));
    CREATE TABLE IF NOT EXISTS fetch_attempt(
      pair TEXT NOT NULL,observed_at REAL NOT NULL,start_ms INTEGER NOT NULL,end_ms INTEGER NOT NULL,
      status TEXT NOT NULL,reason TEXT,PRIMARY KEY(pair,observed_at,start_ms,end_ms));
    """)
def preserve(con,snap):
    """One immutable observation per UTC date+version; exact repeat idempotent."""
    sid=digest(snap)
    existing=con.execute("SELECT scan_id FROM scans WHERE version=? AND utc_date=?",(snap["version"],snap["utc_date"])).fetchone()
    if existing:
        if existing[0]==sid:return sid
        raise ValueError("snapshot already exists; no overwrite")
    if snap["entry_bar_open_ms"]<=snap["observed_at"]*1000:
        raise ValueError("entry anchor must follow observation")
    with con:
        con.execute("INSERT INTO scans VALUES(?,?,?,?,?,?)",(sid,snap["version"],snap["utc_date"],snap["observed_at"],snap["entry_bar_open_ms"],canonical(snap)))
        for r in snap["assets"]:
            first,first_candidate=con.execute("SELECT MIN(first_seen),MIN(first_candidate_at) FROM assets WHERE id=?",(r["id"],)).fetchone()
            if r.get("cg") is not None:
                first=min(first,snap["observed_at"]) if first is not None else snap["observed_at"]
            if r["decision"]=="CANDIDATE":
                first_candidate=min(first_candidate,snap["observed_at"]) if first_candidate is not None else snap["observed_at"]
            cap=valid_num((r.get("cg") or {}).get("market_cap"))
            con.execute("INSERT INTO assets VALUES(?,?,?,?,?,?,?,?,?)",(sid,r["id"],r["decision"],r["reason"],r.get("pair"),first,first_candidate,cap,canonical(r)))
    return sid
def prior_pairs(con):
    out={}
    for (cid,pair) in con.execute("SELECT a.id,a.pair FROM assets a JOIN scans s USING(scan_id) WHERE a.pair IS NOT NULL ORDER BY s.observed_at"):
        out[cid]=pair
    return out
def metrics_from_bars(bars,entry,days,available_ms):
    """Exactly days closed UTC candles, benchmark open to terminal close; no interpolating gaps."""
    end=entry+days*DAY
    if available_ms<end:
        return {"status":"PENDING","expected":days,"covered":0}
    expected=set(range(entry,end,DAY)); by={}; invalid=False
    for b in bars:
        try:
            t=int(b[0])
            if t not in expected:continue
            if t in by or int(b[6])!=t+DAY-1:
                invalid=True; continue
            vals=[valid_num(b[i]) for i in (1,2,3,4)]
            if None in vals:
                invalid=True;continue
            o,h,l,c=vals
            if l>min(o,c) or h<max(o,c) or h<l:
                invalid=True;continue
            by[t]=vals
        except (ValueError,TypeError,IndexError):
            invalid=True
    cov=len(by)
    if cov!=days or invalid:
        return {"status":"UNKNOWN","expected":days,"covered":cov,"reason":"GAPS_OR_INVALID_BARS"}
    ordered=[by[t] for t in sorted(by)]
    start=ordered[0][0];finish=ordered[-1][3]
    mfe=(max(o[1] for o in ordered)/start-1)*100
    mae=(min(o[2] for o in ordered)/start-1)*100
    ret=(finish/start-1)*100
    peak=start; DD=0.0
    for _,_,_,c in ordered:
        peak=max(peak,c);DD=min(DD,(c/peak-1)*100)
    return {"status":"OK","expected":days,"covered":cov,"entry_open":start,"terminal_close":finish,
            "return_pct":ret,"mfe_pct":mfe,"mae_pct":mae,"max_drawdown_close_pct":DD,
            "hit":{str(x):mfe>=x for x in (25,50,100,200)}}
def cohort_cap(cap):
    if cap is None:return None
    return "5-20m" if 5e6<=cap<20e6 else "20-50m" if 20e6<=cap<50e6 else "50-150m" if 50e6<=cap<=150e6 else None
def evaluate_snapshot(snap,bars_by_pair,available_ms,delisted=(),days_to_measure=CHECKPOINTS):
    """Market identity remains provisional. Delisting is a status, never a zero."""
    answer=[]
    entry=snap["entry_bar_open_ms"];delisted=set(delisted)
    # cohort has each observed noncandidate within cap bands and reliable provisional mapping.
    for days in days_to_measure:
        if days not in CHECKPOINTS:raise ValueError("invalid horizon")
        if entry+days*DAY>available_ms:continue
        btc=metrics_from_bars(bars_by_pair.get("BTCUSDT",[]),entry,days,available_ms)
        staged=[]
        for r in snap["assets"]:
            cap=valid_num((r.get("cg") or {}).get("market_cap"))
            if not cohort_cap(cap) and not r["watch"]:continue
            pair=r.get("pair")
            mapping=r["identity"]["exchange_mapping"]
            if mapping!="PROVISIONAL_SYMBOL_PRICE":
                m={"status":"UNKNOWN","reason":"NO_PROVISIONAL_MARKET_MAPPING","expected":days,"covered":0}
            else:
                m=metrics_from_bars(bars_by_pair.get(pair,[]),entry,days,available_ms)
                if pair in delisted:
                    m["exchange_status"]="DELISTED_CONFIRMED"
                    if m["status"]!="OK":m.update(status="DELISTED",reason="NO_COMPLETE_CANDLES_AFTER_DELISTING")
            m.update(id=r["id"],days=days,identity_status=mapping,decision=r["decision"],cap_band=cohort_cap(cap))
            if m["status"]=="OK" and btc["status"]=="OK":
                m["excess_btc_pct"]=( (1+m["return_pct"]/100)/(1+btc["return_pct"]/100)-1)*100
            staged.append(m)
        controls=collections.defaultdict(list); denominators=collections.Counter()
        for m in staged:
            if m["decision"]!="CANDIDATE" and m["cap_band"] and m["identity_status"]=="PROVISIONAL_SYMBOL_PRICE":
                denominators[m["cap_band"]]+=1
                if m["status"]=="OK":controls[m["cap_band"]].append((m["id"],m["return_pct"]))
        for m in staged:
            cohort=[v for cid,v in controls[m["cap_band"]] if cid!=m["id"]]
            total=denominators[m["cap_band"]]-(m["decision"]!="CANDIDATE" and m["cap_band"] is not None and m["identity_status"]=="PROVISIONAL_SYMBOL_PRICE")
            m["compared_controls"]=max(0,total);m["covered_controls"]=len(cohort)
            m["capture_comparison_ready"]=bool(snap.get("coverage",{}).get("comparison_ready",False))
            if m["capture_comparison_ready"] and m["status"]=="OK" and len(cohort)>=3 and len(cohort)>=.8*max(1,total):
                benchmark=statistics.median(cohort)
                m["cohort_median_return_pct"]=benchmark
                m["excess_cohort_pct"]=( (1+m["return_pct"]/100)/(1+benchmark/100)-1)*100
            answer.append(m)
    return answer
def save_checkpoints(con,sid,measurements,measured_at):
    """Append only; changed results are separate attempts, identical results deduplicated."""
    with con:
        for m in measurements:
            con.execute("INSERT OR IGNORE INTO checkpoint VALUES(?,?,?,?,?,?,?)",(sid,m["id"],m["days"],measured_at,m["status"],canonical(m),digest(m)))
def seed_jobs(con):
    with con:
        for sid,entry in con.execute("SELECT scan_id,entry_ms FROM scans").fetchall():
            con.executemany("INSERT OR IGNORE INTO jobs(scan_id,days,due_ms,status) VALUES(?,?,?,'PENDING')",
                            [(sid,d,entry+d*DAY) for d in CHECKPOINTS])
def request_outcome_bars(pair,start,end):
    if not legacy.re.fullmatch("[A-Z0-9]{1,24}USDT",pair):
        raise ValueError("invalid pair")
    if not (0<end-start<=365*DAY and start%DAY==end%DAY==0):
        raise ValueError("invalid day span")
    q=urllib.parse.urlencode(dict(symbol=pair,interval="1d",startTime=start,endTime=end-1,limit=365))
    data=legacy.get("https://api.binance.com/api/v3/klines?"+q)
    if not isinstance(data,list):
        raise ValueError("invalid response")
    return data
def cached(con,pair,start,end):
    return [json.loads(x[0]) for x in con.execute("SELECT payload FROM market_bars WHERE pair=? AND start_ms>=? AND start_ms<? ORDER BY start_ms",(pair,start,end))]
def cache_outcome(con,pair,bars,start,end,observed_at):
    # Only complete closed bars from requested range; conflicting corrections never replace evidence.
    inserted=0
    with con:
        for b in bars:
            if not isinstance(b,list) or len(b)<8:continue
            try:
                k=int(b[0]);close=int(b[6])
                if k%DAY or not start<=k<end or close!=k+DAY-1 or close>=observed_at*1000:continue
                if metrics_from_bars([b],k,1,int(observed_at*1000))["status"]!="OK":continue
            except (TypeError,ValueError,IndexError):continue
            body=canonical(b)
            old=con.execute("SELECT payload FROM market_bars WHERE pair=? AND start_ms=?",(pair,k)).fetchone()
            if old and old[0]!=body:
                raise ValueError("existing historical candle changed")
            if old is None:
                con.execute("INSERT INTO market_bars VALUES(?,?,?,?)",(pair,k,body,observed_at))
                inserted+=1
    return inserted
def advance(con,read=request_outcome_bars,clock=time.time,max_requests=24):
    """Bounded, restart-safe, isolated historical job. At most max_requests market GET operations.
    Uses immutable bars shared across cohorts; no trading, delivery or v1 files.
    Missing histories retry after one day up to 7 days; final UNKNOWN explicitly retained.
    """
    if not 1<=max_requests<=40:raise ValueError("request budget")
    seed_jobs(con)
    t=clock();now=int(t*1000);today=close_day(t)
    job=con.execute("SELECT j.scan_id,j.days,j.due_ms,s.payload FROM jobs j JOIN scans s USING(scan_id) WHERE j.status IN ('PENDING','WAIT_DATA') AND j.due_ms<=? AND j.next_retry_ms<=? ORDER BY j.due_ms,j.days,j.scan_id LIMIT 1",(today,now)).fetchone()
    if not job:return {"status":"NO_DUE_JOB","requests":0}
    sid,days,due,payload=job;snap=json.loads(payload);entry=snap["entry_bar_open_ms"]
    # Reuse a broad window across due jobs as long as it stays within hard 365-day cap.
    lower=con.execute("SELECT MIN(s.entry_ms) FROM jobs j JOIN scans s USING(scan_id) WHERE j.status IN ('PENDING','WAIT_DATA') AND j.due_ms<=?",(today,)).fetchone()[0]
    lower=max(lower or entry,today-365*DAY)
    pairs={"BTCUSDT"}
    for r in snap["assets"]:
        if r["identity"]["exchange_mapping"]=="PROVISIONAL_SYMBOL_PRICE" and (r["watch"] or cohort_cap(valid_num((r.get("cg") or {}).get("market_cap")))):
            pairs.add(r["pair"])
    requests=0;deferred=0;bar_map={};stop_requests=False
    for pair in sorted(pairs,key=lambda p:(p!="BTCUSDT",p)):
        b=cached(con,pair,entry,due)
        if metrics_from_bars(b,entry,days,now)["status"]!="OK":
            recent=con.execute("SELECT 1 FROM fetch_attempt WHERE pair=? AND observed_at>? AND start_ms<=? AND end_ms>=?",(pair,t-86400,entry,due)).fetchone()
            if recent is None:
                if requests>=max_requests or stop_requests or clock()-t>360:
                    deferred+=1
                elif lower<=entry:
                    requests+=1
                    started=clock()
                    status="OK";reason=None
                    try:
                        data=read(pair,lower,today)
                        if not data:
                            status="UNKNOWN";reason="EMPTY_RESPONSE"
                        cache_outcome(con,pair,data,lower,today,clock())
                    except (OSError,ValueError,TypeError,IndexError) as e:
                        status="UNKNOWN";reason=type(e).__name__
                        if getattr(e,"code",None) in (403,418,429):stop_requests=True
                    with con:
                        con.execute("INSERT OR IGNORE INTO fetch_attempt VALUES(?,?,?,?,?,?)",(pair,started,lower,today,status,reason))
                    b=cached(con,pair,entry,due)
        bar_map[pair]=b
    if deferred:
        return {"status":"BATCH_IN_PROGRESS","requests":requests,"deferred_pairs":deferred,"scan_id":sid,"days":days}
    measurements=evaluate_snapshot(snap,bar_map,now,days_to_measure=(days,))
    # Partial/missing data do not get replaced by zero. Retry provider gaps, without blocking other jobs.
    pending=any(metrics_from_bars(bar_map[pair],entry,days,now)["status"]!="OK" for pair in pairs)
    save_checkpoints(con,sid,measurements,clock())
    state="WAIT_DATA" if pending and now<due+7*DAY else "COMPLETE_PARTIAL" if pending else "COMPLETE"
    with con:
        con.execute("UPDATE jobs SET status=?,next_retry_ms=? WHERE scan_id=? AND days=?",(state,now+DAY if state=="WAIT_DATA" else 0,sid,days))
    return {"status":state,"scan_id":sid,"days":days,"requests":requests,"outcomes":dict(collections.Counter(m["status"] for m in measurements))}
def summary(con):
    """Fixed-denominator statistics of recorded checkpoints; no outcome = unresolved.
    Cohorts and repeated daily observations are not independent; report both observations and IDs.
    """
    latest={}
    for sid,cid,days,body in con.execute("SELECT scan_id,id,days,payload FROM checkpoint ORDER BY measured_at,attempt_id"):
        latest[sid,cid,days]=json.loads(body)
    groups=collections.defaultdict(list)
    for (sid,cid,days),m in latest.items():
        groups[days,m["decision"]=="CANDIDATE",bool(m.get("capture_comparison_ready"))].append(m)
    result=[]
    for (days,candidate,comparison_ready),rows in sorted(groups.items()):
        ok=[r for r in rows if r["status"]=="OK"]
        result.append(dict(days=days,group="candidate" if candidate else "control_or_unknown",capture_comparison_ready=comparison_ready,
                           observations=len(rows),projects=len({r["id"] for r in rows}),
                           status_counts=dict(collections.Counter(r["status"] for r in rows)),
                           complete=len(ok),hit_counts={str(x):sum(r["hit"][str(x)] for r in ok) for x in (25,50,100,200)},
                           hit_fraction_observed={str(x):sum(r["hit"][str(x)] for r in ok)/len(ok) if ok else None for x in (25,50,100,200)},
                           median_return_pct=statistics.median(r["return_pct"] for r in ok) if ok else None,
                           median_mfe_pct=statistics.median(r["mfe_pct"] for r in ok) if ok else None,
                           median_mae_pct=statistics.median(r["mae_pct"] for r in ok) if ok else None,
                           median_max_drawdown_close_pct=statistics.median(r["max_drawdown_close_pct"] for r in ok) if ok else None))
    return {"version":VERSION,"groups":result,"jobs":dict(con.execute("SELECT status,COUNT(*) FROM jobs GROUP BY status"))}
def health(con,clock=time.time):
    row=con.execute("SELECT scan_id,utc_date,payload FROM scans ORDER BY observed_at DESC LIMIT 1").fetchone()
    if row is None:return {"status":"NO_SNAPSHOT"}
    sid,day,payload=row;s=json.loads(payload)
    now=clock()
    latest_day=dt.datetime.fromtimestamp(now,UTC).date().isoformat()
    return {"status":"FRESH" if day==latest_day else "STALE_OR_GAP",
            "scan_id":sid,"utc_date":day,"observed_at":s["observed_at"],"version":s["version"],"coverage":s.get("coverage",{}),
            "decisions":dict(collections.Counter(r["decision"] for r in s["assets"])),
            "assets":len(s["assets"]),"jobs":dict(con.execute("SELECT status,COUNT(*) FROM jobs GROUP BY status")),
            "due_jobs":con.execute("SELECT COUNT(*) FROM jobs WHERE status IN ('PENDING','WAIT_DATA') AND due_ms<=?",(int(now*1000),)).fetchone()[0]}
def main(argv=None):
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("--db",type=Path,required=True)
    p.add_argument("--fixture",type=Path,help="Local snapshot JSON, no network")
    p.add_argument("--live",action="store_true",help="Independent public GET scan; explicit opt-in")
    p.add_argument("--outcomes-fixture",type=Path,help="Local closed-bar outcome fixture with scan_id, available_ms, bars_by_pair")
    p.add_argument("--advance",action="store_true",help="Process a bounded batch of due outcome checkpoints via public GET")
    p.add_argument("--max-requests",type=int,default=24)
    p.add_argument("--summary",action="store_true",help="Local aggregated outcome coverage, no external requests")
    p.add_argument("--health",action="store_true",help="Read-only latest capture coverage and jobs; no external requests")
    args=p.parse_args(argv)
    if sum((bool(args.fixture),args.live,bool(args.outcomes_fixture),args.advance,args.summary,args.health))!=1:p.error("choose exactly one mode")
    if args.db.is_symlink():p.error("refuse symlink DB")
    if args.health:
        con=sqlite3.connect(args.db.resolve().as_uri()+"?mode=ro",uri=True)
        print(canonical(health(con)))
        return
    con=sqlite3.connect(args.db)
    init(con)
    if args.summary:
        print(canonical(summary(con)))
        return
    if args.advance:
        print("SMALLCAP2_SHADOW_ADVANCE",canonical(advance(con,max_requests=args.max_requests)))
        return
    if args.outcomes_fixture:
        f=json.loads(args.outcomes_fixture.read_text())
        row=con.execute("SELECT payload FROM scans WHERE scan_id=?",(f["scan_id"],)).fetchone()
        if row is None:raise ValueError("unknown scan_id")
        snap=json.loads(row[0])
        m=evaluate_snapshot(snap,f["bars_by_pair"],f["available_ms"],f.get("delisted",[]))
        save_checkpoints(con,f["scan_id"],m,f["available_ms"]/1000)
        print("SMALLCAP2_SHADOW_OUTCOMES",f["scan_id"],dict(collections.Counter(x["status"] for x in m)))
        return
    if args.live:
        today=dt.datetime.now(UTC).date().isoformat()
        existing=con.execute("SELECT scan_id FROM scans WHERE version=? AND utc_date=?",(VERSION,today)).fetchone()
        if existing:
            print("SMALLCAP2_ALREADY_CAPTURED",existing[0]);return
        # Watchlist keyed by explicit CG IDs; independent endpoint; failure is recorded as UNKNOWN.
        try:
            q=urllib.parse.urlencode(dict(vs_currency="usd",ids=",".join(WATCH),per_page=250,page=1))
            extra_coins=legacy.get("https://api.coingecko.com/api/v3/coins/markets?"+q)
            if not isinstance(extra_coins,list):extra_coins=None
        except (OSError,ValueError):
            extra_coins=None
        snap=capture(extra_coins=extra_coins,previous_pairs=prior_pairs(con),extra_observed_at=time.time())
    else:
        snap=json.loads(args.fixture.read_text())
    sid=preserve(con,snap)
    print("SMALLCAP2_SHADOW_SNAPSHOT",sid,len(snap["assets"]),dict(collections.Counter(r["decision"] for r in snap["assets"])))
if __name__=="__main__":main()
