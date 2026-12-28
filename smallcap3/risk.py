"""CapitalRadar Small Cap stage 3: immutable local tokenomics/risk research; no trading or delivery."""
from __future__ import annotations
import argparse, collections, datetime as dt, hashlib, json, math, os, sqlite3, statistics, time
from pathlib import Path
UTC=dt.timezone.utc
DAY=86400000
VERSION="smallcap-risk-shadow/0.1"
WINDOWS=(7,14,30,60,90)
WATCH=("livepeer","iexec-rlc","nosana","geodnet","dia-data","pocket-network","helium")
UNLOCK_TYPES={"TREASURY_RELEASE","TOKEN_UNLOCK","VESTING_RELEASE"}
RISK_THRESHOLDS={"fdv_cap_high":2.0,"circulation_low":.30,"gross_release_high":.05,
                 "gross_release_critical":.10,"unlock_turnover_high":1.0,"unlock_turnover_critical":3.0,
                 "thin_spread_pct":.5,"thin_depth_usdt":5000}
def canonical(x):
    return json.dumps(x,ensure_ascii=False,sort_keys=True,separators=(",",":"),allow_nan=False)
def digest(x):
    return hashlib.sha256(canonical(x).encode()).hexdigest()
def number(x,allow_zero=False):
    if isinstance(x,bool):return None
    try:
        n=float(x)
        return n if math.isfinite(n) and (n>=0 if allow_zero else n>0) else None
    except (ValueError,TypeError):
        return None
def ratio(a,b):
    return a/b if a is not None and b is not None and b>0 else None
def clamp(x):
    return min(1,max(0,x))
def as_date(x):
    return dt.date.fromisoformat(x)
def utc_day_start(date):
    return int(dt.datetime.combine(date,dt.time.min,UTC).timestamp()*1000)
def read_registry(path):
    r=json.loads(path.read_text(encoding="utf-8"))
    validate_registry(r)
    return r
def validate_registry(r):
    if not isinstance(r,dict) or not r.get("version") or not isinstance(r.get("projects"),dict):
        raise ValueError("invalid registry")
    as_date(r["checked_on"])
    event_ids=set()
    for cid,p in r["projects"].items():
        if not cid or not p.get("symbol") or not p.get("unlock_coverage"):
            raise ValueError("invalid registry project")
        ethics=p.get("ethics",{})
        if ethics.get("status") in ("MATERIAL_EXPOSURE_REVIEW_HOLD","CONFIRMED_PROHIBITED_CORE_ACTIVITY") and (not ethics.get("source","").startswith("https://") or not ethics.get("categories")):raise ValueError("ethics hold requires evidence")
        for event in p.get("events",[]):
            if event["id"] in event_ids:raise ValueError("duplicate event ID")
            event_ids.add(event["id"])
            as_date(event["date"])
            if not event.get("type") or not event.get("status") or not event.get("source","").startswith("https://"):
                raise ValueError("event with no evidence")
            gross=number(event.get("gross_tokens"))
            if event.get("allocations") is not None:
                vals=[number(x,True) for x in event["allocations"].values()]
                if None in vals or gross is None or abs(sum(vals)-gross)>1e-6:
                    raise ValueError("inconsistent release allocation")
            amt=number(event.get("immediate_circ_increase"),True)
            if amt is not None and gross is not None and amt>gross:
                raise ValueError("immediate release exceeds gross")
def read_latest(db):
    if not db.is_file() or db.is_symlink():raise ValueError("stage2 history missing or symlink")
    con=sqlite3.connect(db.resolve().as_uri()+"?mode=ro",uri=True,timeout=5)
    try:
        con.execute("PRAGMA query_only=ON")
        row=con.execute("SELECT scan_id,payload FROM scans ORDER BY observed_at DESC LIMIT 1").fetchone()
        if row is None:raise ValueError("no stage2 observations")
        s=json.loads(row[1])
        if digest(s)!=row[0]:raise ValueError("stage2 immutable digest mismatch")
        if not isinstance(s.get("assets"),list) or not s.get("observed_at"):raise ValueError("invalid stage2 snapshot")
        return row[0],s
    finally:
        con.close()
def risk_flag(code,severity,value,source,scope,note):
    return dict(code=code,severity=severity,value=value,source=source,scope=scope,note=note)
def market_source(row):
    return {"source":"CoinGecko/Binance stage2 observation","cg_last_updated":(row.get("cg") or {}).get("last_updated"),
            "source_keys":row.get("source_keys",[]),"exchange_mapping":(row.get("identity") or {}).get("exchange_mapping","UNKNOWN")}
def tokenomics(row,p):
    c=row.get("cg") or {}
    price=number(c.get("current_price"));cap=number(c.get("market_cap"));fdv=number(c.get("fully_diluted_valuation"))
    circ=number(c.get("circulating_supply"));total=number(c.get("total_supply"));maximum=number(c.get("max_supply"))
    official_max=number(p.get("max_supply_official"))
    values=dict(price_usd=price,market_cap_usd=cap,fdv_usd=fdv,circulating_supply=circ,total_supply=total,
                max_supply_reported=maximum,max_supply_official=official_max,max_supply_official_approx=p.get("max_supply_approx"),
                circulation_vs_total_pct=100*ratio(circ,total) if ratio(circ,total) is not None else None,
                circulation_vs_max_pct=100*ratio(circ,maximum) if ratio(circ,maximum) is not None else None,
                fdv_to_market_cap=ratio(fdv,cap),supply_policy=p.get("supply_policy","UNKNOWN"),
                official_supply_source=p.get("supply_source"),net_supply_change="UNKNOWN",actual_inflation_rate="UNKNOWN",
                source=market_source(row))
    values["field_status"]={k:"OK" if values[k] is not None else "UNKNOWN" for k in ("price_usd","market_cap_usd","fdv_usd","circulating_supply","total_supply","max_supply_reported","max_supply_official","circulation_vs_total_pct","circulation_vs_max_pct","fdv_to_market_cap")}
    # Max supply may be unbounded; null is never interpreted as zero.
    return values
def average_turnover(row,asof):
    today=utc_day_start(asof.date())
    b=row.get("history_raw") or []
    seen={}
    for bar in b:
        try:
            t=int(bar[0]);close=int(bar[6]);v=number(bar[7])
            if today-30*DAY<=t<today and t%DAY==0 and close==t+DAY-1 and v is not None:
                if t in seen:return None
                seen[t]=v
        except (ValueError,TypeError,IndexError):
            return None
    if set(seen)!=set(range(today-30*DAY,today,DAY)):return None
    return statistics.mean(seen.values())
def observed_reaction(event,row,btc_bars,asof):
    # A proposal approval date is not an executed unlock date.
    if event.get("status")!="EXECUTED_CONFIRMED":
        return {"status":"UNKNOWN","reason":"EXECUTION_NOT_CONFIRMED"}
    if (row.get("identity") or {}).get("exchange_mapping")!="PROVISIONAL_SYMBOL_PRICE":
        return {"status":"UNKNOWN","reason":"MARKET_IDENTITY_UNAVAILABLE"}
    date=as_date(event["date"]);anchor=utc_day_start(date)
    def map_bars(raw):
        out={}
        for b in raw or []:
            try:
                t=int(b[0]);close=int(b[6]);p=number(b[4])
                if close!=t+DAY-1 or t%DAY or p is None or close>=asof.timestamp()*1000:continue
                if t in out:return {}
                out[t]=p
            except (TypeError,ValueError,IndexError):
                return {}
        return out
    a=map_bars(row.get("history_raw"));btc=map_bars(btc_bars)
    baseline=anchor-DAY
    replies={}
    for d in (1,3,7):
        needed=set(range(baseline,anchor+d*DAY,DAY))
        if not needed<=set(a) or not needed<=set(btc):
            replies[str(d)]={"status":"UNKNOWN","reason":"MISSING_CLOSED_DAILY_BARS"}
        else:
            end=anchor+(d-1)*DAY
            asset_return=a[end]/a[baseline]-1;btc_return=btc[end]/btc[baseline]-1
            replies[str(d)]={"status":"OBSERVED_ASSOCIATION_ONLY","return_pct":100*asset_return,
                             "btc_relative_pct":100*((1+asset_return)/(1+btc_return)-1)}
    return {"status":"OBSERVED_ASSOCIATION_ONLY" if any(v["status"]=="OBSERVED_ASSOCIATION_ONLY" for v in replies.values()) else "UNKNOWN",
            "method":"UTC date prior close to subsequent closes; event intraday timing unknown; not causal; market mapping provisional",
            "checkpoints":replies}
def calendar(p,tok,row,snap,asof):
    events=[];date=asof.date()
    avg=average_turnover(row,asof)
    for event0 in p.get("events",[]):
        event=dict(event0)
        dd=(as_date(event["date"])-date).days
        event["days_until"]=dd
        event["category"]="UNLOCK_OR_RELEASE" if event["type"] in UNLOCK_TYPES else "OTHER_TOKENOMICS_OR_MIGRATION_EVENT"
        gross=number(event.get("gross_tokens"));immediate=number(event.get("immediate_circ_increase"),True)
        price=tok["price_usd"];circ=tok["circulating_supply"]
        event["gross_pct_of_observed_circulating"]=100*ratio(gross,circ) if ratio(gross,circ) is not None else None
        event["gross_estimated_value_usd"]=gross*price if gross is not None and price is not None else None
        event["immediate_pct_of_observed_circulating"]=100*ratio(immediate,circ) if ratio(immediate,circ) is not None else None
        event["immediate_estimated_value_usd"]=immediate*price if immediate is not None and price is not None else None
        event["avg_30_closed_day_spot_turnover_usdt"]=avg
        event["gross_value_to_observed_30d_avg_turnover"]=ratio(event["gross_estimated_value_usd"],avg)
        event["immediate_value_to_observed_30d_avg_turnover"]=ratio(event["immediate_estimated_value_usd"],avg)
        event["value_estimate_note"]="Valued at current observed CG USD price; turnover = Binance USDT for one provisionally mapped pair, not global turnover; gross is NOT confirmed immediate circulating pressure."
        event["historical_reaction"]=observed_reaction(event,row,snap.get("btc_bars_raw"),asof) if dd<=0 else {"status":"UNKNOWN","reason":"FUTURE_EVENT"}
        events.append(event)
    windows={}
    for w in WINDOWS:
        u=[e for e in events if 0<=e["days_until"]<=w and e["category"]=="UNLOCK_OR_RELEASE"]
        other=[e["id"] for e in events if 0<=e["days_until"]<=w and e["category"]!="UNLOCK_OR_RELEASE"]
        known=[e["gross_tokens"] for e in u if number(e.get("gross_tokens")) is not None]
        immediate=[e["immediate_circ_increase"] for e in u if number(e.get("immediate_circ_increase"),True) is not None]
        status=p.get("unlock_coverage","UNKNOWN")
        # No known event != zero. Explicit project attestation is reported separately.
        windows[str(w)]=dict(known_event_ids=[e["id"] for e in u],other_event_ids=other,
                            known_gross_tokens=sum(known) if known else None,
                            known_immediate_tokens=sum(immediate) if immediate and len(immediate)==len(u) else None,
                            schedule_coverage=status,complete_schedule=False)
    return {"coverage":p.get("unlock_coverage","UNKNOWN"),"source":p.get("schedule_source"),"coverage_note":p.get("unlock_note"),
            "events":events,"windows":windows,"avg_30_closed_day_spot_turnover_usdt":avg}
def score_components(tok,cal,row,p,asof,registry_fresh):
    # 100-point full model is intentionally not filled with fabricated zero/normalized scores.
    parts=[]
    def add(name,maxweight,fraction,source,status=None):
        parts.append({"criterion":name,"weight_of_full_100":maxweight,
                      "earned":round(maxweight*clamp(fraction),3) if fraction is not None else None,
                      "status":status or ("KNOWN_HEURISTIC" if fraction is not None else "UNKNOWN"),
                      "coverage_pct":100 if fraction is not None else 0,
                      "source":source})
    # Tokenomics 15. Distinct proxy variables, not proof of actual emissions.
    circ_ratio=ratio(tok["circulating_supply"],tok["max_supply_reported"])
    if circ_ratio is not None and circ_ratio>1.05:circ_ratio=None
    add("tokenomics_circulation_ratio",5,circ_ratio, "CG circulating/max supply")
    fd=tok["fdv_to_market_cap"]
    add("tokenomics_fdv_dilution",5, min(1,1/fd) if fd and fd>=.95 else None,"CG market cap/FDV")
    # Only explicit attestation of no pending unlocks permits favorable known evidence.
    # An approved gross release with unknown immediate pressure is NOT scored as safe.
    add("tokenomics_unlock_schedule",5,None,cal["source"],"PROJECT_ATTESTATION_ONLY_NOT_COMPLETE" if cal["coverage"]=="NO_PENDING_ATTESTED" and registry_fresh else "UNKNOWN")
    m=row.get("metrics") or {};depths=[number(m.get("bids")),number(m.get("asks"))];spread=number(m.get("spread"),True)
    liq=None
    if None not in depths and spread is not None:
        liq=min(1,min(depths)/50000)*max(0,1-spread/.5)
    add("liquidity_observed_binance_book",5,liq,"Stage2 Binance visible 100-level book; venue only")
    for name,w in (("whale_accumulation",20),("fundamentals",15),("technical_structure",15),("product_usage",10),("sector_trend",10),("developer_activity",5),("information_activity",5)):
        add(name,w,None,"NOT_IMPLEMENTED_IN_STAGE3")
    # weights sum to 100: tokenomics15 + liquidity5 + remaining80.
    known=sum(x["weight_of_full_100"] for x in parts if x["earned"] is not None)
    earned=round(sum(x["earned"] for x in parts if x["earned"] is not None),3)
    return {"parts":parts,"criteria_coverage":[
        {"criterion":"tokenomics","weight":15,"known_weight":sum(x["weight_of_full_100"] for x in parts[:3] if x["earned"] is not None),"coverage_pct":round(100*sum(x["weight_of_full_100"] for x in parts[:3] if x["earned"] is not None)/15,2)},
        *[{"criterion":x["criterion"],"weight":x["weight_of_full_100"],"known_weight":x["weight_of_full_100"] if x["earned"] is not None else 0,"coverage_pct":x["coverage_pct"]} for x in parts[3:]]],
        "known_weight_of_100":known,"earned_known_points":earned,
            "full_score":None,"coverage_pct":known,
            "status":"PROVISIONAL_INCOMPLETE_NOT_RANKED","note":"Weights and proxies unvalidated. No normalization, no growth probability."}
def analyze_asset(row,p,snap,asof,registry_checked):
    tok=tokenomics(row,p);cal=calendar(p,tok,row,snap,asof)
    src=tok["source"];risks=[]
    def add(code,severity,value,source,scope,note):
        risks.append(risk_flag(code,severity,value,source,scope,note))
    cap=tok["market_cap_usd"];fdv=tok["fdv_usd"];circ=tok["circulating_supply"];total=tok["total_supply"];maximum=tok["max_supply_reported"]
    if any(v is None for v in (cap,fdv,circ,total,maximum)):
        add("TOKENOMICS_INCOMPLETE","UNKNOWN",tok["field_status"],src,"PROJECT","Missing supply metrics are not zero.")
    if circ is not None and ((total is not None and circ>1.05*total) or (maximum is not None and circ>1.05*maximum)):
        add("SUPPLY_INCONSISTENT","CRITICAL",{"circulating":circ,"total":total,"max":maximum},src,"DATA_QUALITY","Reported circulating supply exceeds reported total/max by >5%; exclude from analytical picks pending reconciliation.")
    if maximum is not None and total is not None and total>1.05*maximum:
        add("TOTAL_EXCEEDS_MAX","HIGH",{"total":total,"max":maximum},src,"DATA_QUALITY","Reported total exceeds max by >5%; reconcile source.")
    if fdv is not None and cap is not None and fdv/cap>RISK_THRESHOLDS["fdv_cap_high"]:
        add("DILUTION_PROXY_HIGH","HIGH",fdv/cap,src,"PROJECT","FDV/cap >2 is a dilution proxy, NOT scheduled inflation.")
    if circ is not None and maximum is not None and circ/maximum<RISK_THRESHOLDS["circulation_low"]:
        add("LOW_CIRCULATING_SHARE","HIGH",circ/maximum,src,"PROJECT","Less than 30% reported max in circulation.")
    official=tok["max_supply_official"]
    if maximum is not None and official is not None and abs(maximum/official-1)>.05:
        add("SUPPLY_SOURCE_DISAGREEMENT","HIGH",{"reported":maximum,"official":official},p.get("supply_source"),"DATA_QUALITY","Official cap and aggregator max differ >5%; no reconciliation assumed.")
    if cal["coverage"]!="NO_PENDING_ATTESTED":
        add("UNLOCK_COVERAGE_INCOMPLETE","UNKNOWN",cal["coverage"],cal["source"],"PROJECT","Absence of known release is not proof of no future unlock.")
    for e in cal["events"]:
        if not 0<=e["days_until"]<=90:continue
        if e["type"]=="CHAIN_MIGRATION_DEADLINE":
            add("CHAIN_MIGRATION","HIGH",{"date":e["date"],"deadline":e.get("deadline_utc")},e["source"],"OLD_CHAIN_OR_BRIDGE","Verified migration; not token unlock. Check exchange and chain support.")
        if e["category"]=="UNLOCK_OR_RELEASE":
            g=e["gross_pct_of_observed_circulating"];gv=e["gross_value_to_observed_30d_avg_turnover"]
            ip=e["immediate_pct_of_observed_circulating"];iv=e["immediate_value_to_observed_30d_avg_turnover"]
            if e["status"] in ("GOVERNANCE_APPROVED_NOT_EXECUTED","EXECUTED_CONFIRMED","OFFICIAL_SCHEDULE_CONFIRMED") and ((ip is not None and ip>=100*RISK_THRESHOLDS["gross_release_critical"]) or (iv is not None and iv>=RISK_THRESHOLDS["unlock_turnover_critical"])):
                add("IMMEDIATE_UNLOCK_MATERIAL","CRITICAL",{"immediate_pct":ip,"turnover_ratio":iv},e["source"],"PROJECT","Documented immediate release pressure meets research critical threshold; not prediction of selling.")
            elif (g is not None and g>=100*RISK_THRESHOLDS["gross_release_high"]) or (gv is not None and gv>=RISK_THRESHOLDS["unlock_turnover_high"]):
                add("GROSS_RELEASE_MATERIAL","HIGH",{"gross_pct":g,"turnover_ratio":gv,"immediate_pct":ip},e["source"],"PROJECT","Gross approved release is not immediate circulating increase.")
            else:
                add("KNOWN_RELEASE_WATCH","MEDIUM",{"id":e["id"],"date":e["date"],"status":e["status"]},e["source"],"PROJECT","Known release; pressure unknown or below provisional threshold.")
    m=row.get("metrics") or {}
    spread=number(m.get("spread"),True);bid=number(m.get("bids"));ask=number(m.get("asks"))
    if spread is not None and bid is not None and ask is not None:
        if spread>RISK_THRESHOLDS["thin_spread_pct"] or min(bid,ask)<RISK_THRESHOLDS["thin_depth_usdt"]:
            add("THIN_OBSERVED_BOOK","CRITICAL",{"spread":spread,"min_depth":min(bid,ask)},src,"OBSERVED_BINANCE_VENUE","Measured venue insufficient for stage1 liquidity gate; not project-wide delisting.")
    else:
        add("LIQUIDITY_BOOK_INCOMPLETE","UNKNOWN",None,src,"OBSERVED_BINANCE_VENUE","No robust book data for this asset.")
    market=row.get("market") or {}
    if market.get("status") and market["status"]!="TRADING":
        add("OBSERVED_MARKET_NOT_TRADING","HIGH",market.get("status"),src,"OBSERVED_BINANCE_VENUE","Not proof of delisting; other exchanges unverified in stage3.")
    if not row.get("market"):
        add("NO_OBSERVED_BINANCE_MARKET","UNKNOWN",row.get("market_presence"),src,"OBSERVED_BINANCE_VENUE","Alternative exchanges not assessed by this module.")
    for code,note in (("HOLDER_CONCENTRATION","No verified holder labels/chain balances"),
                      ("WASH_VOLUME","Venue book/turnover alone cannot prove artificial volume"),
                      ("SINGLE_EXCHANGE_DEPENDENCE","Cross-exchange volumes not verified"),
                      ("TEAM_SELLING","No verified team wallet flows"),
                      ("DELISTING","Absence or BREAK is not confirmation of delisting"),
                      ("PRODUCT_DEMAND","No verified demand/fundamentals in stage3")):
        add(code,"UNKNOWN",None,None,"PROJECT",note)
    checked=as_date(registry_checked);fresh=0<=(asof.date()-checked).days<=30
    if p and not fresh:add("REGISTRY_STALE","UNKNOWN",registry_checked,p.get("schedule_source"),"EVIDENCE","Registry needs source re-verification; do not renew evidence automatically.")
    # No declaration of halal/haram based solely on a sector name.
    ethics=p.get("ethics",{"status":"UNKNOWN_REVIEW_REQUIRED","categories":["BUSINESS_MODEL_UNKNOWN"],"source":None})
    hold=ethics.get("status") in ("MATERIAL_EXPOSURE_REVIEW_HOLD","CONFIRMED_PROHIBITED_CORE_ACTIVITY")
    if hold:add("ETHICS_REVIEW_HOLD","HIGH",ethics.get("categories"),ethics.get("source"),"ISLAMIC_PRINCIPLES","Exclude from primary picks pending individual review, not a fatwa.")
    critical=any(x["severity"]=="CRITICAL" for x in risks)
    subscore=score_components(tok,cal,row,p,asof,fresh)
    stage2_candidate=row.get("decision")=="CANDIDATE"
    return {"id":row["id"],"watch":row.get("watch",False),"stage2_decision":row.get("decision"),"stage2_reason":row.get("reason"),
            "tokenomics":tok,"token_unlock":cal,"risks":risks,"ethics":ethics,"score":subscore,
            "identity_reference":p.get("identity_reference",[]),"exchange_identity_status":(row.get("identity") or {}).get("exchange_mapping","UNKNOWN"),
            "analytical_pick_status":"EXCLUDED_CRITICAL" if critical else "ETHICS_REVIEW_HOLD" if hold else
                "RESEARCH_ONLY" if not stage2_candidate else "ELIGIBLE_FOR_FURTHER_RESEARCH_NOT_BUY",
            "critical_exclusion":critical,"ethics_hold":hold,"eligible_for_main_research":stage2_candidate and not critical and not hold}
def analyze(sid,snap,registry,clock=time.time):
    validate_registry(registry)
    asof=dt.datetime.fromtimestamp(snap["observed_at"],UTC)
    rows=[r for r in snap["assets"] if r.get("decision")=="CANDIDATE" or r.get("watch") or r["id"] in WATCH]
    if len(rows)>64:raise ValueError("bounded stage3 universe exceeded")
    found={r["id"] for r in rows}
    for cid in WATCH:
        if cid not in found:
            rows.append({"id":cid,"watch":True,"decision":"UNKNOWN","reason":"NOT_OBSERVED_STAGE2"})
    assets=[analyze_asset(r,registry["projects"].get(r["id"],{}),snap,asof,registry["checked_on"]) for r in rows]
    current=dt.datetime.fromtimestamp(clock(),UTC)
    return {"version":VERSION,"stage2_scan_id":sid,"source_observed_at":snap["observed_at"],"source_utc_date":asof.date().isoformat(),
            "stage2_coverage":snap.get("coverage",{}),"registry_version":registry["version"],"registry_digest":digest(registry),
            "registry_checked_on":registry["checked_on"],"generated_at":current.timestamp(),"registry_age_days":(current.date()-as_date(registry["checked_on"])).days,
            "asset_count":len(assets),"risk_thresholds":RISK_THRESHOLDS,
            "assets":assets,"main_research_ids":[a["id"] for a in assets if a["eligible_for_main_research"]],
            "critical_ids":[a["id"] for a in assets if a["critical_exclusion"]],"ethics_hold_ids":[a["id"] for a in assets if a["ethics_hold"]],
            "note":"Separate stage3 analysis only; no modification to Stage2 historical cohort, no score normalization, no trading advice."}
def save(report,out):
    out.mkdir(parents=True,exist_ok=True)
    if out.is_symlink():raise ValueError("refuse output symlink")
    sid=report["stage2_scan_id"]
    if len(sid)!=64 or any(c not in "0123456789abcdef" for c in sid):raise ValueError("invalid snapshot ID")
    filename=out/(report["source_utc_date"]+"-"+sid[:16]+"-"+report["registry_digest"][:12]+".json")
    # Atomic write-once via temp+hard-link; no overwrite of evidence.
    if filename.exists():
        if filename.is_symlink():raise ValueError("refuse symlink")
        old=json.loads(filename.read_text(encoding="utf-8"))
        if old.get("stage2_scan_id")==sid and old.get("registry_digest")==report["registry_digest"] and old.get("version")==report["version"]:
            return filename,"ALREADY_CAPTURED"
        raise ValueError("existing conflicting snapshot")
    temp=out/("."+filename.name+"."+str(os.getpid())+".tmp")
    created=False
    try:
        with temp.open("x",encoding="utf-8") as f:
            created=True
            f.write(canonical(report)+"\n")
            f.flush();os.fsync(f.fileno())
        os.link(temp,filename)
    finally:
        if created and temp.exists():temp.unlink()
    return filename,"CAPTURED"
def status(out):
    if not out.is_dir() or out.is_symlink():return {"status":"NO_STAGE3_SNAPSHOT"}
    paths=sorted(p for p in out.glob("*.json") if p.is_file() and not p.is_symlink())
    if not paths:return {"status":"NO_STAGE3_SNAPSHOT"}
    report=json.loads(max(paths,key=lambda p:p.stat().st_mtime).read_text(encoding="utf-8"))
    today=dt.datetime.now(UTC).date().isoformat()
    return {"status":"FRESH" if report["source_utc_date"]==today else "STALE_OR_GAP",
            "source_utc_date":report["source_utc_date"],"stage2_scan_id":report["stage2_scan_id"],
            "stage2_coverage":report["stage2_coverage"],"registry_version":report["registry_version"],
            "registry_checked_on":report["registry_checked_on"],"asset_count":report["asset_count"],
            "main_research_ids":report["main_research_ids"],"critical_ids":report["critical_ids"],
            "ethics_hold_ids":report["ethics_hold_ids"]}
def main(argv=None):
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("--db",type=Path,help="Existing stage2 SQLite, read-only")
    p.add_argument("--status",action="store_true",help="Read-only local stage3 status; no network")
    p.add_argument("--registry",type=Path,default=Path(__file__).with_name("registry.json"))
    p.add_argument("--out",type=Path,required=True,help="Separate stage3 state")
    args=p.parse_args(argv)
    if args.status:
        print(canonical(status(args.out)));return
    if args.db is None:p.error("--db required for capture")
    if args.out.resolve()==args.db.parent.resolve() or args.out.resolve().is_relative_to(args.db.parent.resolve()):
        p.error("stage3 output must be outside stage2 state")
    sid,snap=read_latest(args.db)
    source_day=dt.datetime.fromtimestamp(snap["observed_at"],UTC).date()
    if source_day!=dt.datetime.now(UTC).date():
        print("SMALLCAP3_SKIPPED_STALE_STAGE2",source_day.isoformat());return
    registry=read_registry(args.registry)
    report=analyze(sid,snap,registry)
    path,save_status=save(report,args.out)
    print("SMALLCAP3",save_status,path.name,"assets",report["asset_count"],"main_research",len(report["main_research_ids"]),
          "critical",len(report["critical_ids"]),"ethics_hold",len(report["ethics_hold_ids"]), "source_date",report["source_utc_date"])
if __name__=="__main__":main()
