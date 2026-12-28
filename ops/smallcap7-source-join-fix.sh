#!/usr/bin/env bash
# Stage7a source join hotfix. No DB writes, service starts, timer changes, or sends.
set -Eeuo pipefail
umask 077
[[ "${1:-}" == --apply && $# == 1 ]] || { echo 'Use --apply (code only)'; exit 2; }
[[ "$(id -u)" == 0 ]] || exit 3
root=/opt/capitalradar-smallcap7
pkg="$root/smallcap7"
state=/var/lib/capitalradar-smallcap7
[[ -d "$root" && ! -L "$root" && -d "$pkg" && ! -L "$pkg" ]]
[[ -f "$state/shadow.lock" && ! -L "$state/shadow.lock" ]]
exec 9<"$state/shadow.lock"
flock -n -x 9 || { echo STAGE7_BUSY; exit 5; }
for u in capitalradar-smallcap7-venue.service capitalradar-smallcap7-composite.service; do
 [[ "$(systemctl show "$u" -p ActiveState --value)" == inactive ]] || exit 5
done
oldcompose=e9533c20cf0c4cbdf179fabbaa2a7eb9df8a081db5d7c8bb3f15937209a6a12a
oldtest=df2f8f8c328899af1796ab9dacbadfe620abb40fbfa44c71467d29e415fa5e2f
newcompose=691cbacd38e96b338c119eae2ec96a585eabe1cb52ca707e3e6062955cfef235
newtest=5e64d2abba9d589ee2feba1430a81253707a6065be90a23578233839491ab0ac
for f in __init__.py compose.py test_composite.py stage7_technical.py test_stage7_technical.py exchanges.py test_exchanges.py venue_runner.py; do
 [[ -f "$pkg/$f" && ! -L "$pkg/$f" && "$(stat -c '%u:%g %a' "$pkg/$f")" == '0:0 644' ]] || exit 5
done
printf '%s  %s\n%s  %s\n' "$oldcompose" "$pkg/compose.py" "$oldtest" "$pkg/test_composite.py" | sha256sum -c -
tmp=$(mktemp -d)
trap 'rm -rf -- "$tmp"' EXIT
mkdir "$tmp/smallcap7"
for f in __init__.py stage7_technical.py test_stage7_technical.py exchanges.py test_exchanges.py venue_runner.py; do cp "$pkg/$f" "$tmp/smallcap7/$f"; done
cat >"$tmp/smallcap7/compose.py" <<'STAGE7_COMPOSE'
"""CapitalRadar Stage7 composite: research lower bound, source matching, immutable cohorts and plans."""
from __future__ import annotations
import argparse,collections,datetime as dt,hashlib,json,math,re,sqlite3,statistics,time
from pathlib import Path
from .stage7_technical import score_snapshot_asset,technical_score
UTC=dt.timezone.utc
LOCAL=dt.timezone(dt.timedelta(hours=5))
VERSION="smallcap7-composite-shadow/0.1"
WEIGHTS={"whale_accumulation":20,"fundamentals":15,"tokenomics":15,"technical_structure":15,
         "product_usage":10,"sector_trend":10,"liquidity":5,"developer_activity":5,"information_activity":5}
WATCH={"livepeer","iexec-rlc","nosana","geodnet","dia-data","pocket-network","helium"}
MIN_COVERAGE=85
MIN_CONFIDENCE=60
SOURCE_JOIN_REVISION="stage4-integer-source-time/1"
def canonical(x):return json.dumps(x,ensure_ascii=False,sort_keys=True,separators=(",",":"),allow_nan=False)
def digest(x):return hashlib.sha256(canonical(x).encode()).hexdigest()
def day(t):return dt.datetime.fromtimestamp(t,UTC).date().isoformat()
def num(x,minimum=None,maximum=None):
    if isinstance(x,bool):return None
    try:
        n=float(x)
        if not math.isfinite(n) or minimum is not None and n<minimum or maximum is not None and n>maximum:return None
        return n
    except (ValueError,TypeError):return None
def clamp(x):return max(0,min(1,x))
def stamp(s):
    try:return dt.datetime.fromisoformat(s.replace("Z","+00:00")).astimezone(UTC).timestamp()
    except (ValueError,TypeError,AttributeError):return None
def init(c):
    c.executescript("""
    PRAGMA foreign_keys=ON;
    CREATE TABLE IF NOT EXISTS snapshots(day TEXT NOT NULL,version TEXT NOT NULL,digest TEXT NOT NULL UNIQUE,
       stage2_scan_id TEXT,observed_at REAL NOT NULL,anchor_ms INTEGER,payload TEXT NOT NULL,PRIMARY KEY(day,version));
    CREATE TABLE IF NOT EXISTS score_records(day TEXT NOT NULL,version TEXT NOT NULL,asset_id TEXT NOT NULL,
       stage2_scan_id TEXT NOT NULL,cohort TEXT NOT NULL,earned_lower REAL NOT NULL,covered_weight REAL NOT NULL,
       eligible INTEGER NOT NULL,payload TEXT NOT NULL,PRIMARY KEY(day,version,asset_id),
       FOREIGN KEY(day,version) REFERENCES snapshots(day,version));
    CREATE INDEX IF NOT EXISTS score_scan ON score_records(stage2_scan_id,asset_id);
    CREATE TABLE IF NOT EXISTS risk_events(event_key TEXT PRIMARY KEY,fingerprint TEXT NOT NULL,last_seen REAL NOT NULL,payload TEXT NOT NULL);
    CREATE TABLE IF NOT EXISTS meta(key TEXT PRIMARY KEY,value TEXT NOT NULL);
    CREATE TABLE IF NOT EXISTS notification_plans(plan_id TEXT PRIMARY KEY,kind TEXT NOT NULL,local_date TEXT NOT NULL,
        created_at REAL NOT NULL,snapshot_day TEXT NOT NULL,payload_text TEXT NOT NULL,status TEXT NOT NULL,
        claim_at REAL,ack_message_id INTEGER,reason TEXT);
    CREATE TABLE IF NOT EXISTS validation_results(day TEXT NOT NULL,version TEXT NOT NULL,checked_at REAL NOT NULL,payload TEXT NOT NULL,
        PRIMARY KEY(day,version,checked_at));
    """)
def readonly(p):
    if not p or not p.is_file() or p.is_symlink():raise ValueError("read-only source unavailable")
    c=sqlite3.connect(p.resolve().as_uri()+"?mode=ro",uri=True,timeout=5);c.execute("PRAGMA query_only=ON");return c
def read_sql_snapshot(db,today,version,table="snapshots",key="day"):
    if table!="snapshots" or key!="day":raise ValueError("invalid source table")
    try:
        c=readonly(db)
        try:
            row=c.execute("SELECT digest,payload FROM snapshots WHERE day=? AND version=?",(today,version)).fetchone()
            if row:
                s=json.loads(row[1])
                if digest(s)!=row[0]:return None,None,"DIGEST_MISMATCH"
                return row[0],s,"CURRENT_DIGEST_VERIFIED"
            return None,None,"NO_CURRENT_SNAPSHOT"
        finally:c.close()
    except (ValueError,TypeError,sqlite3.Error,OSError):return None,None,"UNAVAILABLE"
def read_stage2(db,today):
    try:
        c=readonly(db)
        try:
            row=c.execute("SELECT scan_id,payload FROM scans WHERE utc_date=? AND version='smallcap-history-shadow/0.1' ORDER BY observed_at DESC LIMIT 1",(today,)).fetchone()
            if row is None:return None,None,"NO_CURRENT_STAGE2"
            s=json.loads(row[1])
            if digest(s)!=row[0]:return None,None,"DIGEST_MISMATCH"
            return row[0],s,"CURRENT_DIGEST_VERIFIED"
        finally:c.close()
    except (ValueError,TypeError,sqlite3.Error,OSError):return None,None,"UNAVAILABLE"
def read_json_snapshot(path,today):
    if not path or not path.is_dir() or path.is_symlink():return None,"UNAVAILABLE"
    try:
        f=[p for p in path.glob(today+"-*.json") if p.is_file() and not p.is_symlink()]
        if not f:return None,"NO_CURRENT_SNAPSHOT"
        return json.loads(max(f,key=lambda x:x.stat().st_mtime).read_text(encoding="utf-8")),"CURRENT_FILE"
    except (OSError,ValueError,TypeError):return None,"UNAVAILABLE"
def read_sources(paths,today):
    sid,snap,status=read_stage2(paths.get("stage2"),today)
    states={"stage2":status};out={"stage2_scan_id":sid,"stage2":snap,"states":states,"digests":{}}
    if not snap:return out
    s3,st=read_json_snapshot(paths.get("stage3"),today)
    if s3 and s3.get("version")=="smallcap-risk-shadow/0.1" and s3.get("stage2_scan_id")==sid and s3.get("source_observed_at")==snap.get("observed_at") and isinstance(s3.get("registry_digest"),str):
        out["stage3"]=s3;states["stage3"]="MATCHED_STAGE2";out["digests"]["stage3_registry"]=s3["registry_digest"];out["digests"]["stage3_file"]=digest(s3)
    else:states["stage3"]="STALE_OR_MISMATCH" if s3 else st
    s4,st=read_json_snapshot(paths.get("stage4"),today)
    if s4 and out.get("stage3") and s4.get("version")=="smallcap-fundamentals-shadow/0.1" and s4.get("stage2_scan_id")==sid and s4.get("stage3_registry_digest")==out["digests"]["stage3_registry"] and isinstance(s4.get("registry_digest"),str) and re.fullmatch(r"[0-9a-f]{64}",s4["registry_digest"]) and num(snap.get("observed_at"),0) is not None and type(s4.get("source_observed_at")) is int and s4["source_observed_at"]==int(snap["observed_at"]):
        out["stage4"]=s4;states["stage4"]="MATCHED_STAGE2_STAGE3";out["digests"]["stage4_registry"]=s4.get("registry_digest");out["digests"]["stage4_file"]=digest(s4)
    else:states["stage4"]="STALE_OR_MISMATCH" if s4 else st
    d5,s5,st=read_sql_snapshot(paths.get("stage5"),today,"smallcap-onchain-shadow/0.1")
    if s5 and (s5.get("prior_context") or {}).get("stage2_scan_id")==sid:
        out["stage5"]=s5;states["stage5"]="MATCHED_STAGE2";out["digests"]["stage5_snapshot"]=d5
    else:states["stage5"]="STALE_OR_MISMATCH" if s5 else st
    d6,s6,st=read_sql_snapshot(paths.get("stage6"),today,"smallcap-narrative-shadow/0.1")
    ctx=s6.get("context",{}) if s6 else {}
    if s6 and out.get("stage3") and out.get("stage4") and out.get("stage5") and ctx.get("stage2_scan_id")==sid and ctx.get("stage3_registry_digest")==out["digests"]["stage3_registry"] and ctx.get("stage4_registry_digest")==out["digests"]["stage4_registry"] and ctx.get("stage5_snapshot_digest")==d5:
        out["stage6"]=s6;states["stage6"]="MATCHED_PRIOR_DIGESTS";out["digests"]["stage6_snapshot"]=d6
    else:states["stage6"]="STALE_OR_MISMATCH" if s6 else st
    dv,v,st=read_sql_snapshot(paths.get("venues"),today,"smallcap7-venue-shadow/0.1")
    if v and v.get("stage2_scan_id")==sid:
        out["venues"]=v;states["venues"]="MATCHED_STAGE2_SEPARATE_VENUE";out["digests"]["venues_snapshot"]=dv
    else:states["venues"]="STALE_OR_MISMATCH" if v else st
    return out
def component(name,covered=0,earned=0,quality=0,reason="UNKNOWN",source=None,details=None):
    w=WEIGHTS[name]
    if not 0<=earned<=covered<=w or not 0<=quality<=1:raise ValueError("invalid score component")
    return {"criterion":name,"weight":w,"covered_weight":round(covered,6),"earned_lower_bound":round(earned,6),
            "coverage_pct":round(100*covered/w,2),"evidence_quality_factor":quality if covered else None,
            "quality_weighted_points":round(covered*quality,6),"status":"UNKNOWN" if covered==0 else "PARTIAL_EVIDENCE" if covered<w else "OBSERVED_HEURISTIC",
            "source":source,"reason":reason,"details":details}
def stage3_parts(a,names):
    parts=[x for x in (a or {}).get("score",{}).get("parts",[]) if x.get("criterion") in names]
    covered=earned=0;ok=[]
    for p in parts:
        w=num(p.get("weight_of_full_100"),0,5);e=num(p.get("earned"),0,w) if w is not None else None
        if w is not None and e is not None:covered+=w;earned+=e;ok.append(p)
    return covered,earned,ok
def fundamentals_component(a):
    metrics=(a or {}).get("fundamentals",{}).get("metrics",{})
    fee,rev=metrics.get("fees",{}),metrics.get("protocol_revenue",{})
    scope=str(fee.get("adapter_scope",""))
    if (a or {}).get("id") not in ("livepeer","geodnet") or "buybacks; paused" in scope:
        return component("fundamentals",reason="No verified economic adapter comparable to paid service; actual audited revenue/utility unknown.")
    if fee.get("status")!="OBSERVED_ADAPTER" or rev.get("status")!="OBSERVED_ADAPTER":
        return component("fundamentals",reason="Adapter fee/revenue metrics incomplete or stale; no score.")
    f=num((fee.get("value") or {}).get("last7_avg_vs_prior23_avg"),0);v=num((rev.get("value") or {}).get("last7_avg_vs_prior23_avg"),0)
    if f is None or v is None:return component("fundamentals",reason="No valid rolling fee/revenue trend.")
    # Initial 5/15 proxy only; no audited cash flow, actual token demand or users inferred.
    points=5*clamp((min(f,v)-.75)/.5)
    return component("fundamentals",5,points,.55,"Unvalidated rolling fee/revenue trend proxy 5/15; rest unknown, not audited business cash flow.",
                     "Stage4 DefiLlama verified adapter",{"fee_trend":f,"protocol_revenue_trend":v,"methodology":fee.get("methodology_url"),"observed_at":fee.get("observed_at")})
def developer_component(a,asof):
    dev=(a or {}).get("public_development",{});act=dev.get("activity",{});a30=act.get("30",{});a90=act.get("90",{})
    cov=earn=0;details={}
    if a30.get("status")=="OBSERVED_COMPLETE_PUBLIC_WINDOW" and a90.get("status")=="OBSERVED_COMPLETE_PUBLIC_WINDOW":
        n30=num(a30.get("technical_file_heuristic_commits_lower_bound"),0);n90=num(a90.get("technical_file_heuristic_commits_lower_bound"),0);actors=num(a30.get("technical_linked_accounts_lower_bound"),0)
        if None not in (n30,n90,actors):
            cov+=3;earn+=3*(.5*min(1,n30/5)+.3*min(1,n90/15)+.2*min(1,actors/2))
            details["technical_activity"]={"commits30_lower":n30,"commits90_lower":n90,"linked_accounts30_lower":actors}
    releases=dev.get("releases",{})
    if releases.get("status") in ("OK","CACHE","NOT_MODIFIED") and releases.get("value"):
        v=releases["value"];recent=[x for x in v.get("releases",[]) if not x.get("prerelease") and stamp(x.get("published_at")) is not None and asof-90*86400<=stamp(x["published_at"])<=asof]
        if recent or not v.get("has_next"):
            cov+=2;earn+=2 if recent else 0;details["release_recent_observed"]=bool(recent)
    return component("developer_activity",cov,earn,.55 if cov else 0,
                     "Selected public default branch/file-type heuristic and official release evidence only; not semantic quality, complete developers or roadmap.",
                     "Stage4 GitHub",details)
def sector_component(a,stage6):
    if not a or a.get("sector_membership_verified") is not True:
        return component("sector_trend",reason="Verified category membership missing; thematic proxy not scored.")
    parts=[]
    for theme in a.get("verified_category_ids",[]):
        c=next((x for x in stage6.get("categories",[]) if x.get("id")==theme and x.get("status")=="OBSERVED_CAP_VOLUME_PROXY"),None)
        if c:
            v=[num((c.get("changes") or {}).get(str(h),{}).get("btc_relative_cap_proxy_pct")) for h in (7,30)]
            parts.append(v)
    # Choose deterministically only if exactly one verified category and both changes covered; no aggregate/double count.
    if len(parts)!=1:return component("sector_trend",reason="Exact single verified category and historical comparison unavailable.")
    covered=sum(5 for v in parts[0] if v is not None);points=sum(5*clamp(.5+v/20) for v in parts[0] if v is not None)
    return component("sector_trend",covered,points,.5 if covered else 0,"Unvalidated sector cap proxy relative BTC, not net capital flows.","Stage6 categories")
def classify(earned,covered,confidence,identity,holds):
    if any(h in ("STAGE3_CRITICAL_RISK","STAGE3_ETHICS_HOLD","MIGRATION_NETWORK_SUPPORT_REVIEW","ALTERNATE_VENUE_MIGRATION_HOLD","OBSERVED_OVERHEAT","MEASURED_LIQUIDITY_FAIL") for h in holds):return "EXCLUDED_OR_REVIEW_HOLD"
    if covered<MIN_COVERAGE or confidence<MIN_CONFIDENCE or not identity:return "UNRANKED_INSUFFICIENT_EVIDENCE_OR_IDENTITY"
    if holds:return "EXCLUDED_OR_REVIEW_HOLD"
    if earned>=85:return "PRIORITY_RESEARCH_LOWER_BOUND"
    if earned>=75:return "ELEVATED_INTEREST_LOWER_BOUND"
    if earned>=65:return "WATCH_RESEARCH_LOWER_BOUND"
    if earned>=50:return "INSUFFICIENT_CONFIRMATION_LOWER_BOUND"
    return "LOW_PRIORITY_LOWER_BOUND"
def alt_evidence(row,venue,stage2):
    if not venue:return []
    out=[]
    for obs in venue.get("results",{}).get("observations",[]):
        if obs.get("project_id")!=row["id"]:continue
        book=obs.get("book") or {};history=obs.get("history") or {}
        v=num(obs.get("quote_volume_24h"),0);spread=num(book.get("spread_pct"),0);bid=num(book.get("bid_depth_quote_2pct_observed"),0);ask=num(book.get("ask_depth_quote_2pct_observed"),0)
        liquid=book.get("status")=="VALID" and None not in (v,spread,bid,ask) and v>=200000 and spread<=.5 and min(bid,ask)>=5000
        # Asset history remains this venue only. BTC benchmark explicitly Binance synchronized UTC daily closes.
        tech=None
        if history.get("status")=="VALID":
            bars=[]
            for b in history.get("bars",[]):
                start=stamp(b.get("open_utc"));end=stamp(b.get("close_utc"))
                if start is None or end is None:continue
                bars.append({"open_time":int(start*1000),"close_time":int(end*1000)-1,"open":b["open"],"high":b["high"],"low":b["low"],"close":b["close"],"quote_volume":b["quote_volume"]})
            cutoff=stamp(venue["results"]["candle_cutoff_utc"])
            if cutoff:
                try:tech=technical_score(bars,stage2.get("btc_bars_raw"),int(cutoff*1000))
                except (ValueError,TypeError,KeyError):tech=None
        out.append({"exchange":obs["exchange"],"pair":obs["pair"],"identity":obs["identity"],"market_status":obs["market_status"],
                    "identity_eligible_for_same_exchange_research":obs.get("identity_eligible_for_same_exchange_research"),"liquidity_gate_pass":bool(liquid),
                    "quote_volume_24h":v,"spread_pct":spread,"bid_depth_observed":bid,"ask_depth_observed":ask,
                    "book_status":book.get("status"),"history_status":history.get("status"),"history_coverage":history.get("coverage"),
                    "technical_shadow":tech,"benchmark":"Binance BTC synchronized closed daily bars only; no asset history splice or composite promotion",
                    "usage":"SEPARATE_VENUE_RESEARCH_ONLY"})
    return out
def score_record(row,sources,asof):
    snap=sources["stage2"];a3=sources.get("stage3_by_id",{}).get(row["id"]);a4=sources.get("stage4_by_id",{}).get(row["id"]);a6=sources.get("stage6_by_id",{}).get(row["id"])
    components=[]
    components.append(component("whale_accumulation",reason="Stage5 known-label balances only; independent holder/CEX/whale metrics UNKNOWN."))
    components.append(fundamentals_component(a4))
    cov,earned,parts=stage3_parts(a3,{"tokenomics_circulation_ratio","tokenomics_fdv_dilution","tokenomics_unlock_schedule"})
    components.append(component("tokenomics",cov,earned,.65 if cov else 0,"Stage3 supply/dilution proxies; unlock attestation not full schedule.","Stage3",parts))
    try:tech=score_snapshot_asset(snap,row) if row.get("history_raw") else None
    except (ValueError,TypeError,KeyError):tech=None
    covered=num((tech or {}).get("covered_points"),0,15) or 0
    earned_t=num((tech or {}).get("score"),0,covered) or 0
    components.append(component("technical_structure",covered,earned_t,.55 if covered else 0,"Early accumulation features are unvalidated technical proxies; no evidence of whale or prediction.","Stage2 closed daily UTC + pinned technical module",{"label":(tech or {}).get("label"),"status":(tech or {}).get("status")}))
    components.append(component("product_usage",reason="Documented products/pilot/nodes not independent verified active paid users or usage growth."))
    components.append(sector_component(a6,sources.get("stage6") or {}))
    cov,earned,parts=stage3_parts(a3,{"liquidity_observed_binance_book"})
    components.append(component("liquidity",cov,earned,.65 if cov else 0,"Stage3 measured single Binance visible book; no guarantee of fill.","Stage3",parts))
    components.append(developer_component(a4,asof))
    components.append(component("information_activity",reason="Official headline coverage partial; no verified independent social counts, no validated information-score rule."))
    if sum(c["weight"] for c in components)!=100:raise ValueError("incorrect total weights")
    known=round(sum(c["covered_weight"] for c in components),6);lower=round(sum(c["earned_lower_bound"] for c in components),6)
    confidence=round(sum(c["quality_weighted_points"] for c in components),6)
    identity=(row.get("identity") or {}).get("exchange_mapping","UNKNOWN")
    market_verified=identity=="VERIFIED_CONTRACT_MATCH" # never borrowed from another venue
    holds=[];review=[]
    if not a3:holds.append("RISK_STAGE3_MISSING_OR_MISMATCH")
    if a3 and a3.get("critical_exclusion"):holds.append("STAGE3_CRITICAL_RISK")
    if a3 and a3.get("ethics_hold"):holds.append("STAGE3_ETHICS_HOLD")
    risks=[x for x in (a3 or {}).get("risks",[]) if x.get("severity") in ("HIGH","CRITICAL")]
    if any(x.get("code")=="CHAIN_MIGRATION" for x in risks):holds.append("MIGRATION_NETWORK_SUPPORT_REVIEW")
    if row.get("decision")!="CANDIDATE":holds.append("NOT_ORIGINAL_STAGE2_CANDIDATE")
    if (row.get("market") or {}).get("status")!="TRADING":holds.append("MARKET_NOT_VERIFIED_TRADING")
    if row.get("reason")=="THIN_BOOK":holds.append("MEASURED_LIQUIDITY_FAIL")
    if (tech or {}).get("phase_flags",{}).get("overheat_observed"):holds.append("OBSERVED_OVERHEAT")
    if (tech or {}).get("label")=="insufficient":holds.append("TECHNICAL_EVIDENCE_INSUFFICIENT")
    if a6 and (a6.get("ethics_review") or {}).get("status")=="ETHICS_DUAL_USE_REVIEW":review.append("ETHICS_DUAL_USE_REVIEW_PENDING_NO_HARD_EXCLUSION")
    alt=alt_evidence(row,sources.get("venues"),snap)
    if any(x["identity"].get("transfer_status")=="GEOD_MIGRATION_HOLD" for x in alt):holds.append("ALTERNATE_VENUE_MIGRATION_HOLD")
    category=classify(lower,known,confidence,market_verified,holds)
    eligible=category in ("PRIORITY_RESEARCH_LOWER_BOUND","ELEVATED_INTEREST_LOWER_BOUND","WATCH_RESEARCH_LOWER_BOUND")
    cg=row.get("cg") or {}
    return {"id":row["id"],"pair":row.get("pair"),"market_scope":"BINANCE_STAGE2_POINT_IN_TIME","original_stage2_decision":row.get("decision"),"original_stage2_reason":row.get("reason"),
            "original_cohort":"CANDIDATE" if row.get("decision")=="CANDIDATE" else "CONTROL_OR_REJECTED_OR_UNKNOWN",
            "observed_price_usd":num(cg.get("current_price"),0),"market_cap_usd":num(cg.get("market_cap"),0),
            "identity_status":identity,"identity_verified_for_binance":market_verified,"criteria":components,"earned_verified_lower_bound":lower,
            "covered_weight_of_100":known,"coverage_pct":known,"evidence_confidence_index_not_probability":confidence,"full_score":lower if known==100 else None,
            "classification":category,"eligible_for_ranked_research":eligible,"holds":sorted(set(holds)),"review_pending":review,
            "technical":tech,"stage3_high_or_critical_risk_codes":[x["code"] for x in risks],
            "stage3_ethics_status":(a3 or {}).get("ethics",{}).get("status","UNKNOWN"),"alternative_venues":alt}
def risk_catalog(sources,today):
    s3=sources.get("stage3")
    if not s3:return None
    events=[]
    for a in s3.get("assets",[]):
        for e in a.get("token_unlock",{}).get("events",[]):
            try:days=(dt.date.fromisoformat(e["date"])-dt.date.fromisoformat(today)).days
            except (ValueError,KeyError,TypeError):continue
            if not 0<=days<=90 or not str(e.get("source","")).startswith("https://"):continue
            kind=e.get("type");status=e.get("status")
            matching_flags={x.get("code") for x in a.get("risks",[]) if x.get("source")==e.get("source")}
            material=False;level="KNOWN_OFFICIAL_EVENT_NOT_MATERIAL"
            if kind=="CHAIN_MIGRATION_DEADLINE" and status=="DOCUMENTED":
                if "CHAIN_MIGRATION" in matching_flags:material=True;level="MIGRATION_RISK"
            elif kind in ("TOKEN_UNLOCK","VESTING_RELEASE","TREASURY_RELEASE") and status in ("GOVERNANCE_APPROVED_NOT_EXECUTED","EXECUTED_CONFIRMED","OFFICIAL_SCHEDULE_CONFIRMED"):
                g=num(e.get("gross_pct_of_observed_circulating"),0);gv=num(e.get("gross_value_to_observed_30d_avg_turnover"),0)
                ip=num(e.get("immediate_pct_of_observed_circulating"),0);iv=num(e.get("immediate_value_to_observed_30d_avg_turnover"),0)
                gross_material=num(e.get("gross_tokens"),0) is not None and ((g is not None and g>=5) or (gv is not None and gv>=1))
                immediate_material=num(e.get("immediate_circ_increase"),0) is not None and ((ip is not None and ip>=10) or (iv is not None and iv>=3))
                if (gross_material and "GROSS_RELEASE_MATERIAL" in matching_flags) or (immediate_material and "IMMEDIATE_UNLOCK_MATERIAL" in matching_flags):
                    material=True;level="MATERIAL_RELEASE_RESEARCH_RISK"
            else:continue
            # Fingerprint source event facts, not price-derived material threshold; crossing a market proxy alone isn't news.
            stable={k:e.get(k) for k in ("id","type","date","deadline_utc","status","gross_tokens","immediate_circ_increase","source")}
            stable.update(asset_id=a["id"])
            facts_digest=digest(stable)
            ev=dict(stable,risk_level=level)
            events.append({"event_key":a["id"]+"|"+e["id"],"fingerprint":digest(ev),"facts_fingerprint":facts_digest,"material":material,"evidence":ev})
    return events
def compose(sources,clock=time.time):
    snap=sources.get("stage2")
    if not snap:raise ValueError("no current Stage2 snapshot")
    now=clock();anchor=snap.get("entry_bar_open_ms")
    if not isinstance(anchor,int) or now*1000>=anchor:raise ValueError("score after outcome anchor; refuse lookahead")
    if day(now)!=day(snap["observed_at"]):raise ValueError("stale Stage2 source day")
    sources=dict(sources)
    for k in ("stage3","stage4"):
        sources[k+"_by_id"]={x["id"]:x for x in (sources.get(k) or {}).get("assets",[])}
    sources["stage6_by_id"]={x["id"]:x for x in (sources.get("stage6") or {}).get("project_relative_price",[])}
    rows=[score_record(r,sources,now) for r in snap["assets"]]
    rank=sorted((r for r in rows if r["eligible_for_ranked_research"]),key=lambda r:(-r["earned_verified_lower_bound"],r["id"]))
    catalog=risk_catalog(sources,day(now))
    return {"version":VERSION,"source_join_revision":SOURCE_JOIN_REVISION,"utc_day":day(now),"observed_at":now,"stage2_scan_id":sources["stage2_scan_id"],"stage2_observed_at":snap["observed_at"],
            "stage2_outcome_anchor_ms":anchor,"stage2_counts":snap.get("counts"),"stage2_coverage":snap.get("coverage"),
            "source_states":sources["states"],"source_digests":sources["digests"],"weights":WEIGHTS,
            "coverage_gate":{"min_coverage_pct":MIN_COVERAGE,"min_confidence_index":MIN_CONFIDENCE,"full_score_only_if_100_covered":True},
            "rows":rows,"ranked_research_ids":[r["id"] for r in rank],"source_coverage":{"stage3_asset_count":(sources.get("stage3") or {}).get("asset_count"),"stage4_api_status_counts":(sources.get("stage4") or {}).get("api_status_counts"),"stage5_coverage":(sources.get("stage5") or {}).get("coverage"),"stage6_coverage":(sources.get("stage6") or {}).get("coverage"),"venues_observation_count":len((sources.get("venues") or {}).get("results",{}).get("observations",[]))},"risk_events_catalog":catalog,"material_events":[e for e in catalog if e["material"]] if catalog is not None else None,
            "predictive_validity":"NOT_ESTABLISHED","technical_oos_reference":{"commit":"dc65d64c4a516a1de220023a9ae03f7d4654508c","source":"https://github.com/CapitalRadar/macro-radar-bot/blob/dc65d64c4a516a1de220023a9ae03f7d4654508c/smallcap7/oos_technical_results.json","sha256":"828713c2ca1c2c704914df08af6dbff55232f76ebe44e829da76da93fb2eb791","observations":180,"assets":9,"accumulation_samples":0,"high_technical_score_samples":2,"high_technical_score_mean_7d_pct":-3.1,"scope":"Non-SmallCap core, overlapping windows; inconclusive and cannot validate this selection strategy."},"confidence_note":"Evidence index = weighted coverage times heuristic evidence-quality factors; not probability or backtested win rate. Missing weight contributes zero to lower bound, NOT negative evidence."}
def weekly_text(report):
    rows=report["rows"];cand=[r for r in rows if r["original_cohort"]=="CANDIDATE"];eligible=[r for r in rows if r["eligible_for_ranked_research"]]
    maxcov=max((r["coverage_pct"] for r in cand),default=0);maxlow=max((r["earned_verified_lower_bound"] for r in cand),default=0)
    lines=["🔎 Small Cap Radar 2.0 · исследовательская сводка",f"Срез {report['utc_day']} UTC · {len(rows)} проектов, {len(cand)} исходных кандидатов."]
    if eligible:
        lines.append("Допущены к углублённому исследованию (не покупка):")
        for r in sorted(eligible,key=lambda x:-x["earned_verified_lower_bound"])[:3]:
            lines.append(f"{r['id']}: нижняя оценка {r['earned_verified_lower_bound']:.1f}/100, покрытие {r['coverage_pct']:.0f}%.")
    else:lines.append("Нет кандидатов с достаточной подтверждённостью; не ранжируем и не рекомендуем вход.")
    lines.append(f"Макс. покрытие среди исходных кандидатов {maxcov:.0f}%, нижняя оценка {maxlow:.1f}/100 (не полный рейтинг).")
    holds=collections.Counter(h for r in cand for h in r["holds"] if h in ("STAGE3_CRITICAL_RISK","STAGE3_ETHICS_HOLD","MIGRATION_NETWORK_SUPPORT_REVIEW","OBSERVED_OVERHEAT"))
    if holds:
        names={"STAGE3_CRITICAL_RISK":"критические риски","STAGE3_ETHICS_HOLD":"исламский фильтр","MIGRATION_NETWORK_SUPPORT_REVIEW":"миграция","OBSERVED_OVERHEAT":"перегрев"}
        lines.append("Отдельные ограничения: "+", ".join(f"{names[k]} {v}" for k,v in holds.items())+".")
    for e in (report.get("material_events") or [])[:2]:
        facts=e["evidence"]
        if facts["type"]=="CHAIN_MIGRATION_DEADLINE":lines.append(f"{facts['asset_id']}: миграционный дедлайн {facts['date']}.")
        elif facts.get("gross_tokens") is not None:lines.append(f"{facts['asset_id']}: утверждённый gross release {facts['date']}, немедленный объём "+("неизвестен." if facts.get("immediate_circ_increase") is None else "указан в решении."))
    sc=report.get("source_coverage",{});on=(sc.get("stage5_coverage") or {}).get("verified_comparable",{});news=sc.get("stage6_coverage") or {}
    if on:lines.append(f"Ончейн: {on.get('ONCHAIN_TOTAL_SUPPLY',0)} запасов сети, {on.get('KNOWN_LABEL_BALANCE',0)} известных адресов; не оценка китов.")
    if news:lines.append(f"Новости: {news.get('sources_with_parseable_items',0)}/{news.get('sources_total',0)} источников; категории {news.get('categories_verified',0)}/{news.get('categories_registry_total',0)}.")
    lines.append("Источники: "+", ".join(f"{k} {'сопоставлен' if 'MATCHED' in v or 'VERIFIED' in v else 'неполный'}" for k,v in report["source_states"].items())+".")
    lines.append("Киты/социальные данные и прогнозная эффективность не подтверждены. Старый недельный отчёт сохраняется отдельно.")
    return "\n".join(lines)
def risk_text(e,report):
    v=e["evidence"]
    lines=["⚠️ Small Cap Radar 2.0 · новое существенное событие",f"{v['asset_id']} · {v['date']} · {v['type']}"]
    if v["type"]=="CHAIN_MIGRATION_DEADLINE":lines.append("Подтверждён дедлайн миграции: проверьте сеть и поддержку биржи. Это не разблокировка.")
    else:
        if v.get("gross_tokens") is not None:lines.append(f"Утверждённый gross release: {v['gross_tokens']:,.0f} токенов.".replace(","," "))
        if v.get("immediate_circ_increase") is None:lines.append("Немедленное поступление в обращение не подтверждено; не прогнозируем продажу.")
        else:lines.append(f"Указанный немедленный объём: {v['immediate_circ_increase']:,.0f}.".replace(","," "))
    lines.extend(["Не сигнал на сделку.",v["source"]])
    return "\n".join(lines)
def plan(c,report):
    now=report["observed_at"];local=dt.datetime.fromtimestamp(now,LOCAL).date();ids=[]
    def add(pid,kind,text):
        cur=c.execute("INSERT OR IGNORE INTO notification_plans VALUES(?,?,?,?,?,?,'PENDING',NULL,NULL,NULL)",(pid,kind,local.isoformat(),now,report["utc_day"],text))
        if cur.rowcount:ids.append(pid)
    events=report.get("risk_events_catalog")
    baseline=c.execute("SELECT value FROM meta WHERE key='risk_baseline_initialized'").fetchone()
    report["risk_baseline_previously_initialized"]=bool(baseline)
    if events is not None:
        for e in events:
            old=c.execute("SELECT fingerprint FROM risk_events WHERE event_key=?",(e["event_key"],)).fetchone()
            if baseline and e["material"] and (old is None or old[0]!=e["facts_fingerprint"]):
                add("risk:"+digest({"key":e["event_key"],"fingerprint":e["fingerprint"]})[:48],"VERIFIED_MATERIAL_RISK",risk_text(e,report))
            c.execute("INSERT INTO risk_events VALUES(?,?,?,?) ON CONFLICT(event_key) DO UPDATE SET fingerprint=excluded.fingerprint,last_seen=excluded.last_seen,payload=excluded.payload",
                      (e["event_key"],e["facts_fingerprint"],now,canonical(e["evidence"])))
        c.execute("INSERT OR IGNORE INTO meta VALUES('risk_baseline_initialized','YES')")
    if local.weekday()==6:add("weekly:"+local.isoformat(),"WEEKLY_RESEARCH_SUPPLEMENT",weekly_text(report))
    return ids
def preserve(c,report):
    old=c.execute("SELECT digest FROM snapshots WHERE day=? AND version=?",(report["utc_day"],VERSION)).fetchone()
    if old:raise ValueError("immutable same-day Stage7 score snapshot already exists")
    with c:
        report["notification_plan_ids_created"]=plan(c,report)
        report["research_report_ru"]=weekly_text(report)
        sid=digest(report)
        c.execute("INSERT INTO snapshots VALUES(?,?,?,?,?,?,?)",(report["utc_day"],VERSION,sid,report["stage2_scan_id"],report["observed_at"],report["stage2_outcome_anchor_ms"],canonical(report)))
        for r in report["rows"]:
            c.execute("INSERT INTO score_records VALUES(?,?,?,?,?,?,?,?,?)",(report["utc_day"],VERSION,r["id"],report["stage2_scan_id"],r["original_cohort"],
                      r["earned_verified_lower_bound"],r["covered_weight_of_100"],int(r["eligible_for_ranked_research"]),canonical(r)))
    return sid
def validate_outcomes(c,stage2_db,clock=time.time,max_snapshots=3):
    """Incremental bounded linking only to matured exact Stage2 outcomes; no scoring changes."""
    now=clock()
    work=c.execute("""SELECT s.day,s.stage2_scan_id,s.anchor_ms FROM snapshots s LEFT JOIN (SELECT day,version,MAX(checked_at) AS checked_at FROM validation_results GROUP BY day,version) v ON s.day=v.day AND s.version=v.version
        WHERE s.anchor_ms+86400000<=? ORDER BY COALESCE(v.checked_at,0),s.day LIMIT ?""",(int(now*1000),max_snapshots)).fetchall()
    results=[]
    if not work:return {"status":"NO_MATURED_SCORE_SNAPSHOTS","processed":0}
    try:
        source=readonly(stage2_db)
        try:
            for d,sid,anchor in work:
                scores={(x[0]):(x[1],x[2],x[3]) for x in c.execute("SELECT asset_id,cohort,earned_lower,covered_weight FROM score_records WHERE day=? AND version=?",(d,VERSION))}
                latest={}
                for cid,h,body in source.execute("SELECT id,days,payload FROM checkpoint WHERE scan_id=? ORDER BY measured_at,attempt_id",(sid,)):
                    if cid in scores:latest[(cid,h)]=json.loads(body)
                groups=collections.defaultdict(list)
                for (cid,h),m in latest.items():
                    cohort,lower,coverage=scores[cid]
                    groups[(h,cohort,int(lower//10)*10,int(coverage//20)*20,bool(m.get("capture_comparison_ready")))].append(m)
                summary=[]
                for (h,cohort,lb,cv,complete_capture),ms in sorted(groups.items()):
                    ok=[x for x in ms if x.get("status")=="OK" and num(x.get("return_pct")) is not None]
                    summary.append({"days":h,"cohort":cohort,"lower_score_bin":lb,"coverage_bin":cv,"original_stage2_comparison_ready":complete_capture,
                                    "observations":len(ms),"statuses":dict(collections.Counter(x.get("status","UNKNOWN") for x in ms)),
                                    "known_returns":len(ok),"mean_return_pct":statistics.mean(x["return_pct"] for x in ok) if ok else None,
                                    "hit_counts":{str(t):sum(bool((x.get("hit") or {}).get(str(t))) for x in ok) for t in (25,50,100,200)}})
                value={"status":"OBSERVED_OUTCOME_SUBSET" if summary else "NO_RECORDED_OUTCOMES_YET","day":d,"stage2_scan_id":sid,"groups":summary,
                       "note":"Bounded observations, partial original cohort separated; no reweighting, no independent validation claim."}
                with c:c.execute("INSERT OR IGNORE INTO validation_results VALUES(?,?,?,?)",(d,VERSION,now,canonical(value)))
                results.append(value["status"])
        finally:source.close()
    except (ValueError,OSError,sqlite3.Error,TypeError):return {"status":"STAGE2_OUTCOME_SOURCE_UNAVAILABLE","processed":len(results)}
    return {"status":"BOUNDED_VALIDATION_CHECK","processed":len(results),"results":dict(collections.Counter(results))}
def health(c,clock=time.time):
    row=c.execute("SELECT day,digest,payload FROM snapshots ORDER BY observed_at DESC LIMIT 1").fetchone()
    if not row:return {"status":"NO_STAGE7_SNAPSHOT"}
    d,sid,p=row;s=json.loads(p)
    return {"status":"FRESH" if d==day(clock()) else "STALE_OR_GAP","utc_day":d,"digest":sid,"stage2_scan_id":s["stage2_scan_id"],
            "assets":len(s["rows"]),"original_candidates":sum(r["original_cohort"]=="CANDIDATE" for r in s["rows"]),
            "ranked_research":len(s["ranked_research_ids"]),"source_states":s["source_states"],
            "max_coverage":max((r["coverage_pct"] for r in s["rows"]),default=0),"notification_plan_states":dict(c.execute("SELECT status,COUNT(*) FROM notification_plans GROUP BY status")),
            "validation":s.get("validation"),"predictive_validity":s["predictive_validity"]}
def main(argv=None):
    p=argparse.ArgumentParser(description=__doc__);p.add_argument("--out",type=Path,required=True)
    for name in ("stage2","stage3","stage4","stage5","stage6","venues"):p.add_argument("--"+name,type=Path)
    mode=p.add_mutually_exclusive_group();mode.add_argument("--status",action="store_true");mode.add_argument("--verify-inputs",action="store_true");args=p.parse_args(argv);db=args.out/"history.sqlite"
    if args.out.is_symlink() or db.is_symlink():p.error("output symlink refused")
    if args.status:
        if not db.is_file():print(canonical({"status":"NO_STAGE7_SNAPSHOT"}));return
        c=readonly(db)
        try:print(canonical(health(c)))
        finally:c.close()
        return
    paths={k:getattr(args,k) for k in ("stage2","stage3","stage4","stage5","stage6","venues")}
    if not paths["stage2"]:p.error("stage2 required")
    protected=[paths["stage2"].parent,*[paths[x] if x in ("stage3","stage4") else paths[x].parent for x in ("stage3","stage4","stage5","stage6") if paths[x]]]
    if any(args.out.resolve().is_relative_to(x.resolve()) for x in protected):p.error("separate output required")
    today=day(time.time());sources=read_sources(paths,today)
    if not sources.get("stage2"):print("SMALLCAP7_SKIPPED_MISSING_OR_STALE_STAGE2");return
    if args.verify_inputs:
        report=compose(sources)
        print(canonical({"status":"READONLY_PREVIEW_NO_CAPTURE_NO_PLANS","source_join_revision":SOURCE_JOIN_REVISION,"stage2_scan_id":report["stage2_scan_id"],"source_states":report["source_states"],"source_digests":report["source_digests"],"assets":len(report["rows"]),"eligible_ranked":len(report["ranked_research_ids"]),"max_coverage_pct":max((r["coverage_pct"] for r in report["rows"]),default=0)}));return
    args.out.mkdir(parents=True,exist_ok=True);c=sqlite3.connect(db,timeout=5);init(c)
    try:
        if c.execute("SELECT 1 FROM snapshots WHERE day=? AND version=?",(today,VERSION)).fetchone():print("SMALLCAP7_ALREADY_CAPTURED");return
        report=compose(sources);report["validation"]=validate_outcomes(c,paths["stage2"]);sid=preserve(c,report)
        print("SMALLCAP7_CAPTURED",sid,canonical(health(c)))
    finally:c.close()
if __name__=="__main__":main()
STAGE7_COMPOSE
cat >"$tmp/smallcap7/test_composite.py" <<'STAGE7_TEST'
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
    return {"version":"smallcap-fundamentals-shadow/0.1","stage2_scan_id":sid,"source_observed_at":int(snap["observed_at"]),"stage3_registry_digest":"a"*64,"registry_digest":"b"*64,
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
            now=int(time.time());snap=make_snapshot(now-30.375);today=r.day(now);sid=r.digest(snap)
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
            existing=(out/"history.sqlite").read_bytes()
            with contextlib.redirect_stdout(io.StringIO()) as output:r.main(["--verify-inputs","--out",str(out),"--stage2",str(db),"--stage3",str(stage3),"--stage4",str(stage4),"--stage5",str(db5),"--stage6",str(db6)])
            prev=json.loads(output.getvalue());self.assertEqual(prev["status"],"READONLY_PREVIEW_NO_CAPTURE_NO_PLANS");self.assertEqual(prev["source_states"]["stage6"],"MATCHED_PRIOR_DIGESTS");self.assertEqual(existing,(out/"history.sqlite").read_bytes())
            changed=stage4_fn(sid,snap);changed["source_observed_at"]-=1;p4.write_text(r.canonical(changed))
            inp=r.read_sources({"stage2":db,"stage3":stage3,"stage4":stage4,"stage5":db5,"stage6":db6},today)
            self.assertEqual(inp["states"]["stage4"],"STALE_OR_MISMATCH")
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
STAGE7_TEST
printf '%s  %s\n%s  %s\n' "$newcompose" "$tmp/smallcap7/compose.py" "$newtest" "$tmp/smallcap7/test_composite.py" | sha256sum -c -
(cd "$tmp" && python3 -B -m unittest smallcap7.test_composite smallcap7.test_stage7_technical smallcap7.test_exchanges)
# Keep original source files as explicit immutable rollback artifact, no database access.
bak="$root/source-join-original"
[[ ! -e "$bak" && ! -L "$bak" ]]
install -d -o root -g root -m 0755 "$bak"
install -o root -g root -m 0444 "$pkg/compose.py" "$bak/compose.py"
install -o root -g root -m 0444 "$pkg/test_composite.py" "$bak/test_composite.py"
for f in compose.py test_composite.py; do
 p="$pkg/.$f.source-join-new"
 [[ ! -e "$p" && ! -L "$p" ]]
 install -o root -g root -m 0644 "$tmp/smallcap7/$f" "$p"
done
mv -T "$pkg/.test_composite.py.source-join-new" "$pkg/test_composite.py"
mv -T "$pkg/.compose.py.source-join-new" "$pkg/compose.py"
printf '%s  %s\n%s  %s\n' "$newcompose" "$pkg/compose.py" "$newtest" "$pkg/test_composite.py" | sha256sum -c -
echo SMALLCAP7_SOURCE_JOIN_UPDATED_NO_CAPTURE_NO_SEND_NO_TIMER_CHANGES
