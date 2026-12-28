"""CapitalRadar stage4: bounded free-source fundamentals and public development research only."""
from __future__ import annotations
import argparse,collections,datetime as dt,hashlib,json,math,os,re,sqlite3,time,urllib.error,urllib.parse,urllib.request
from pathlib import Path
UTC=dt.timezone.utc
VERSION="smallcap-fundamentals-shadow/0.1"
WATCH=("livepeer","iexec-rlc","nosana","geodnet","dia-data","pocket-network","helium")
LL_TYPES={"fees":"dailyFees","protocol_revenue":"dailyRevenue","holder_revenue":"dailyHoldersRevenue"}
ROOTS={"llama":"https://api.llama.fi","github":"https://api.github.com"}
MAX_BYTES=8*1024*1024
def canonical(x):
    return json.dumps(x,ensure_ascii=False,sort_keys=True,separators=(",",":"),allow_nan=False)
def digest(x):
    return hashlib.sha256(canonical(x).encode()).hexdigest()
def num(x,zero=True):
    if isinstance(x,bool):return None
    try:
        n=float(x)
        return n if math.isfinite(n) and (n>=0 if zero else n>0) else None
    except (TypeError,ValueError):return None
def dtstamp(s):
    try:return dt.datetime.fromisoformat(s.replace("Z","+00:00")).astimezone(UTC).timestamp()
    except (ValueError,TypeError,AttributeError):return None
def iso(t):
    return dt.datetime.fromtimestamp(t,UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
def valid_repo(x):
    return bool(isinstance(x,str) and re.fullmatch(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+",x) and ".." not in x)
def validate_registry(reg):
    if not reg.get("version") or not isinstance(reg.get("projects"),dict):raise ValueError("invalid registry")
    dt.date.fromisoformat(reg["checked_on"])
    slugs=set()
    for cid,p in reg["projects"].items():
        if not cid or not p.get("identity_status"):raise ValueError("missing identity evidence")
        d=p.get("defillama",{})
        if d.get("slug"):
            if d.get("identity_status")!="VERIFIED_GECKO_ID" or d["slug"] in slugs:raise ValueError("unverified or duplicate slug")
            slugs.add(d["slug"])
        for rr in p.get("repos",[]):
            if not valid_repo(rr.get("name")) or not rr.get("source","").startswith("https://"):
                raise ValueError("invalid repo reference")
def read_registry(p):
    reg=json.loads(p.read_text(encoding="utf-8"));validate_registry(reg);return reg
def init(con):
    con.executescript("""
    PRAGMA foreign_keys=ON;
    CREATE TABLE IF NOT EXISTS api_cache(provider TEXT NOT NULL,path TEXT NOT NULL,observed_at REAL NOT NULL,
      etag TEXT,body TEXT NOT NULL,PRIMARY KEY(provider,path));
    CREATE TABLE IF NOT EXISTS request_log(provider TEXT NOT NULL,request_at REAL NOT NULL,path TEXT NOT NULL,status TEXT NOT NULL);
    CREATE INDEX IF NOT EXISTS request_budget ON request_log(provider,request_at);
    CREATE TABLE IF NOT EXISTS provider_block(provider TEXT PRIMARY KEY,until_at REAL NOT NULL,reason TEXT NOT NULL);
    CREATE TABLE IF NOT EXISTS repo_sync(repo TEXT PRIMARY KEY,branch TEXT,start_at REAL NOT NULL,end_at REAL NOT NULL,
      next_page INTEGER NOT NULL,coverage_start REAL,coverage_end REAL,status TEXT NOT NULL);
    CREATE TABLE IF NOT EXISTS commits(repo TEXT NOT NULL,branch TEXT NOT NULL,sha TEXT NOT NULL,committed_at REAL NOT NULL,actor_id INTEGER,
      bot INTEGER NOT NULL,merge_commit INTEGER NOT NULL,automation_hint INTEGER NOT NULL,classification TEXT NOT NULL,
      detail_observed_at REAL,PRIMARY KEY(repo,branch,sha));
    CREATE INDEX IF NOT EXISTS commits_repo_time ON commits(repo,branch,committed_at);
    """)
class BudgetClient:
    """Durable rolling-hour and per-run limits. No credentials; rate errors halt provider."""
    def __init__(self,con,transport=None,clock=time.time,deadline_seconds=140,max_gh=24,max_ll=3):
        self.con=con;self.transport=transport or http_get;self.clock=clock;self.start=clock()
        self.deadline=self.start+deadline_seconds
        self.limits={"github":min(30,max(0,max_gh)),"llama":min(6,max(0,max_ll))}
        self.used=collections.Counter();self.statuses=collections.Counter()
    def cache(self,provider,path):
        return self.con.execute("SELECT observed_at,etag,body FROM api_cache WHERE provider=? AND path=?",(provider,path)).fetchone()
    def block(self,provider,until,reason):
        with self.con:
            self.con.execute("INSERT INTO provider_block VALUES(?,?,?) ON CONFLICT(provider) DO UPDATE SET until_at=MAX(until_at,excluded.until_at),reason=excluded.reason",(provider,until,reason))
    def fetch(self,provider,path,transform,ttl=86400):
        if provider not in ROOTS or not path.startswith("/") or path.startswith("//") or "\n" in path:
            raise ValueError("invalid provider path")
        now=self.clock();cached=self.cache(provider,path)
        def answer(status,value=None,observed_at=None,reason=None):
            self.statuses[provider+":"+status]+=1
            return dict(status=status,value=value,observed_at=observed_at,reason=reason)
        if cached and 0<=now-cached[0]<=ttl:
            return answer("CACHE",json.loads(cached[2]),cached[0])
        def unavailable(reason):
            return answer("STALE_CACHE",json.loads(cached[2]),cached[0],reason) if cached else answer("UNKNOWN",reason=reason)
        blocked=self.con.execute("SELECT until_at,reason FROM provider_block WHERE provider=?",(provider,)).fetchone()
        if blocked and blocked[0]>now:return unavailable("PROVIDER_BACKOFF_"+blocked[1])
        used_recent=self.con.execute("SELECT count(*) FROM request_log WHERE provider=? AND request_at>?",(provider,now-3600)).fetchone()[0]
        if now>=self.deadline or self.used[provider]>=self.limits[provider] or used_recent>=self.limits[provider]:
            return unavailable("BUDGET_OR_DEADLINE")
        self.used[provider]+=1
        with self.con:
            self.con.execute("INSERT INTO request_log VALUES(?,?,?,'ATTEMPT')",(provider,now,path))
        headers={"User-Agent":"CapitalRadarShadow/1.0","Accept":"application/json"}
        if cached and cached[1]:headers["If-None-Match"]=cached[1]
        try:
            code,raw_headers,payload=self.transport(ROOTS[provider]+path,headers)
            hh={str(k).lower():str(v) for k,v in raw_headers.items()}
            remaining=num(hh.get("x-ratelimit-remaining"))
            reset=num(hh.get("x-ratelimit-reset"))
            if provider=="github" and remaining is not None and remaining<=2:
                self.block(provider,max(now+60,reset or now+3600),"GITHUB_RATE_REMAINING_LOW")
            if code in (403,418,429):
                wait=num(hh.get("retry-after"))
                self.block(provider,max(now+(wait or (3600 if provider=="github" else 900)),reset or now),"HTTP_"+str(code))
                raise ValueError("HTTP_"+str(code))
            if code==304 and cached:
                data=json.loads(cached[2]);etag=hh.get("etag") or cached[1]
            elif code==200:
                data=transform(payload,hh);etag=hh.get("etag")
            else:raise ValueError("HTTP_"+str(code))
            observed=self.clock()
            with self.con:
                self.con.execute("INSERT INTO api_cache VALUES(?,?,?,?,?) ON CONFLICT(provider,path) DO UPDATE SET observed_at=excluded.observed_at,etag=excluded.etag,body=excluded.body",(provider,path,observed,etag,canonical(data)))
                self.con.execute("UPDATE request_log SET status=? WHERE provider=? AND request_at=? AND path=?",(str(code),provider,now,path))
            return answer("OK" if code==200 else "NOT_MODIFIED",data,observed)
        except (ValueError,TypeError,KeyError,IndexError,OSError) as exc:
            with self.con:
                self.con.execute("UPDATE request_log SET status='FAILED' WHERE provider=? AND request_at=? AND path=?",(provider,now,path))
            return unavailable(str(exc)[:96] if isinstance(exc,ValueError) else type(exc).__name__)
def http_get(url,headers):
    req=urllib.request.Request(url,headers=headers)
    try:
        with urllib.request.urlopen(req,timeout=8) as response:
            if urllib.parse.urlparse(response.geturl()).hostname not in ("api.llama.fi","api.github.com"):
                raise ValueError("UNEXPECTED_REDIRECT")
            b=response.read(MAX_BYTES+1)
            if len(b)>MAX_BYTES:raise ValueError("RESPONSE_TOO_LARGE")
            return response.status,dict(response.headers),json.loads(b)
    except urllib.error.HTTPError as e:
        return e.code,dict(e.headers),None
def usable(r):
    return r["status"] in ("OK","CACHE","NOT_MODIFIED")
def llama_transform(slugs):
    def transform(payload,headers):
        if not isinstance(payload,dict) or not isinstance(payload.get("protocols"),list):raise ValueError("INVALID_LLAMA_OVERVIEW")
        matches=collections.defaultdict(list)
        for obj in payload["protocols"]:
            if not isinstance(obj,dict):continue
            slug=obj.get("slug")
            if slug in slugs:
                item={"slug":slug,"name":str(obj.get("name",""))[:120],"methodology_url":obj.get("methodologyURL"),
                      "chains":obj.get("chains") if isinstance(obj.get("chains"),list) else None,
                      "total24h":num(obj.get("total24h")),"total7d":num(obj.get("total7d")),"total30d":num(obj.get("total30d"))}
                matches[slug].append(item)
        return {"source_protocol_count":len(payload["protocols"]),"matches":dict(matches)}
    return transform
def llama_batch(client,reg):
    slugs={p["defillama"]["slug"] for p in reg["projects"].values() if p.get("defillama",{}).get("identity_status")=="VERIFIED_GECKO_ID" and p["defillama"].get("slug")}
    results={}
    for metric,datatype in LL_TYPES.items():
        path="/overview/fees?"+urllib.parse.urlencode(dict(dataType=datatype,excludeTotalDataChart="true",excludeTotalDataChartBreakdown="true"))
        results[metric]=client.fetch("llama",path,llama_transform(slugs),ttl=20*3600)
    return results
def fundamentals(p,llama):
    d=p.get("defillama",{});slug=d.get("slug");metrics={}
    for name in LL_TYPES:
        r=llama.get(name,{})
        value=None
        if slug and d.get("identity_status")=="VERIFIED_GECKO_ID" and r.get("value"):
            matches=r["value"].get("matches",{}).get(slug,[])
            if len(matches)==1:value=matches[0]
        if value is None:
            metrics[name]={"status":"UNKNOWN","value":None,"reason":"NO_VERIFIED_MATCH_OR_UNAVAILABLE","source":"DefiLlama overview/fees","provider_status":r.get("status")}
            continue
        a,b,c=value["total24h"],value["total7d"],value["total30d"]
        # rolling provider aggregates; no synthetic daily chart or inference of audited business revenue
        prior=(c-b)/23 if c is not None and b is not None and c>=b else None
        trend=(b/7)/prior if b is not None and prior and prior>0 else None
        status=("PARTIAL_ADAPTER" if None in (a,b,c) else "OBSERVED_ZERO_ADAPTER" if a==b==c==0 else "OBSERVED_ADAPTER") if usable(r) else "STALE_ADAPTER_CACHE"
        metrics[name]={"status":status,"value":{"total24h_usd":a,"total7d_usd":b,"total30d_usd":c,
                        "last7_avg_vs_prior23_avg":trend},"field_status":{"total24h":"OK" if a is not None else "UNKNOWN","total7d":"OK" if b is not None else "UNKNOWN","total30d":"OK" if c is not None else "UNKNOWN","trend":"OK" if trend is not None else "UNKNOWN"},"observed_zero_24h":a==0 if a is not None else None,"observed_at":r.get("observed_at"),"provider_status":r.get("status"),
                       "source":"DefiLlama overview/fees","data_type":LL_TYPES[name],"slug":slug,
                       "methodology_url":d.get("methodology_url"),"adapter_scope":d.get("scope")}
    return {"metrics":metrics,"tvl":{"status":d.get("tvl_status","UNKNOWN"),"value_usd":None,"source":"DefiLlama /protocols mapping audit (2026-12-28)" if d.get("tvl_status") else None},
            "active_unique_users":{"status":"UNKNOWN","count":None,"note":"Nodes, jobs, relays, addresses and pilot requests are not unique human users."},
            "audited_business_revenue":{"status":"UNKNOWN","value":None},
            "commercial_usage_growth":{"status":"UNKNOWN","value":None}}
def metadata_transform(repo):
    def transform(payload,headers):
        if not isinstance(payload,dict) or str(payload.get("full_name","")).lower()!=repo.lower():raise ValueError("REPO_IDENTITY_MISMATCH")
        default=payload.get("default_branch")
        if not isinstance(default,str) or not default:raise ValueError("NO_DEFAULT_BRANCH")
        return {"full_name":payload["full_name"],"archived":bool(payload.get("archived")),"fork":bool(payload.get("fork")),
                "default_branch":default,"pushed_at":payload.get("pushed_at"),"created_at":payload.get("created_at")}
    return transform
def commit_transform(payload,headers):
    if not isinstance(payload,list):raise ValueError("INVALID_COMMIT_LIST")
    entries=[]
    for c in payload:
        sha=c.get("sha");com=c.get("commit") or {};stamp=dtstamp((com.get("committer") or {}).get("date"))
        if not isinstance(sha,str) or not re.fullmatch("[0-9a-f]{40}",sha) or stamp is None:
            raise ValueError("INVALID_COMMIT_ENTRY")
        actor=c.get("author") or {};aid=actor.get("id")
        login=str(actor.get("login","")).lower()
        bot=actor.get("type")=="Bot" or login.endswith("[bot]") or login in ("dependabot","renovate","github-actions")
        merge=len(c.get("parents") or [])>1
        hint=bool(re.search(r"\b(dependabot|renovate|automated update|automated release|chore\(deps\))\b",str(com.get("message","")),re.I))
        entries.append(dict(sha=sha,committed_at=stamp,actor_id=aid if isinstance(aid,int) and not isinstance(aid,bool) else None,
                            bot=bot,merge=merge,automation_hint=hint))
    link=headers.get("link","")
    return {"entries":entries,"has_next":'rel="next"' in link or (not link and len(entries)==100)}
def classify_files(payload,headers):
    files=payload.get("files") if isinstance(payload,dict) else None
    if not isinstance(files,list) or 'rel="next"' in headers.get("link","") or len(files)>=300:
        return {"classification":"UNKNOWN","reason":"MISSING_OR_TRUNCATED_FILE_LIST","files_count":len(files) if isinstance(files,list) else None}
    groups=collections.Counter();code_lines=0
    for f in files:
        path=str(f.get("filename","")).lower()
        changes=num(f.get("changes")) or 0
        if changes<=0:continue
        name=path.rsplit("/",1)[-1]
        if any(x in path for x in ("node_modules/","vendor/","generated/","dist/","build/")) or name.endswith((".min.js",".map")):
            groups["generated"]+=1
        elif path.startswith(".github/") or name in ("package-lock.json","yarn.lock","pnpm-lock.yaml","cargo.lock","go.sum","poetry.lock","requirements.txt"):
            groups["dependency_or_automation"]+=1
        elif path.startswith(("docs/","documentation/")) or name.startswith(("readme","license","changelog","contributing")) or name.endswith((".md",".rst",".txt")):
            groups["documentation"]+=1
        elif ("/test/" in path or "/tests/" in path or path.startswith(("test/","tests/")) or name.startswith("test_") or ".test." in name or ".spec." in name):
            groups["tests"]+=1
        elif name.endswith((".py",".js",".jsx",".ts",".tsx",".go",".rs",".sol",".c",".h",".cpp",".hpp",".java",".kt",".swift",".rb",".php",".cs",".scala",".move",".tact",".v",".sv")):
            groups["code"]+=1;code_lines+=changes
        else:groups["unknown"]+=1
    if groups["code"]:kind="TECHNICAL_CODE_CANDIDATE" if code_lines>=5 else "SMALL_CODE_CHANGE_NEEDS_REVIEW"
    elif groups["tests"] and not groups["unknown"]:kind="TEST_ONLY"
    elif groups["unknown"]:kind="UNKNOWN"
    elif groups["documentation"] and not groups["dependency_or_automation"] and not groups["generated"]:kind="DOCS_ONLY"
    elif sum(groups.values())>0:kind="DEPENDENCY_GENERATED_AUTOMATION_ONLY"
    else:kind="UNKNOWN"
    return {"classification":kind,"file_groups":dict(groups),"files_count":len(files),"changed_code_lines":code_lines,"reason":"FILE_TYPE_AND_5_LINE_HEURISTIC_NOT_SEMANTIC_QUALITY"}
def release_transform(payload,headers):
    if not isinstance(payload,list):raise ValueError("INVALID_RELEASE_LIST")
    return {"releases":[{"tag":str(x.get("tag_name",""))[:100],"published_at":x.get("published_at"),
                         "prerelease":bool(x.get("prerelease")),"url":x.get("html_url") if str(x.get("html_url","")).startswith("https://github.com/") else None} for x in payload if isinstance(x,dict) and not x.get("draft") and dtstamp(x.get("published_at")) is not None],
            "scope":"latest returned releases only; not complete 90-day history","has_next":'rel="next"' in headers.get("link","")}
def upsert_commits(con,repo,branch,entries):
    with con:
        for x in entries:
            classification="BOT_EXCLUDED" if x["bot"] else "MERGE_EXCLUDED" if x["merge"] else "UNKNOWN"
            con.execute("INSERT OR IGNORE INTO commits VALUES(?,?,?,?,?,?,?,?,?,NULL)",(repo,branch,x["sha"],x["committed_at"],x["actor_id"],int(x["bot"]),int(x["merge"]),int(x["automation_hint"]),classification))
def sync_repo(con,client,repo_ref,asof,max_pages=2,max_details=2):
    if repo_ref.get("status")!="OFFICIAL_DOC_LINK":
        return {"status":"UNKNOWN","reason":"NO_CONFIRMED_CORE_REPO_MAPPING","repo":repo_ref.get("name")}
    repo=repo_ref["name"]
    if not valid_repo(repo):raise ValueError("invalid repo")
    base="/repos/"+repo
    meta=client.fetch("github",base,metadata_transform(repo),ttl=7*86400)
    if not usable(meta) or not meta["value"]:
        return {"status":"UNKNOWN_OR_STALE","repo":repo,"metadata":meta,
                "activity":activity(con,repo,asof),"reason":"METADATA_NOT_FRESH_OR_PROVIDER_LIMIT"}
    branch=meta["value"]["default_branch"]
    st=con.execute("SELECT branch,start_at,end_at,next_page,coverage_start,coverage_end,status FROM repo_sync WHERE repo=?",(repo,)).fetchone()
    if st is None or st[0]!=branch:
        if st is not None:
            # Default branch changed: leave old commit evidence, reset observation coverage.
            with con:con.execute("DELETE FROM repo_sync WHERE repo=?",(repo,))
        start=asof-90*86400;end=asof;page=1;cs=ce=None
    elif st[6]=="PARTIAL":
        _,start,end,page,cs,ce,_=st
    elif st[5] is not None and st[5]>=asof:
        start,end,page,cs,ce=st[1:6]
        page=0
    else:
        cs,ce=st[4],st[5];start=max(asof-90*86400,(ce-1 if ce is not None else asof-90*86400));end=asof;page=1
    pages=0;last="CACHE_COVERED"
    while page and pages<max_pages:
        q=urllib.parse.urlencode(dict(sha=branch,since=iso(start),until=iso(end),per_page=100,page=page))
        response=client.fetch("github",base+"/commits?"+q,commit_transform,ttl=20*3600);last=response["status"]
        if not usable(response) or not response["value"]:break
        data=response["value"];upsert_commits(con,repo,branch,data["entries"]);pages+=1
        if data["has_next"]:page+=1
        else:
            cs=start if cs is None or (ce is not None and start>ce+1) else min(cs,start)
            ce=max(end,ce or end)
            page=0
        with con:
            con.execute("INSERT INTO repo_sync VALUES(?,?,?,?,?,?,?,?) ON CONFLICT(repo) DO UPDATE SET branch=excluded.branch,start_at=excluded.start_at,end_at=excluded.end_at,next_page=excluded.next_page,coverage_start=excluded.coverage_start,coverage_end=excluded.coverage_end,status=excluded.status",
                        (repo,branch,start,end,page,cs,ce,"PARTIAL" if page else "COMPLETE"))
    if page:
        with con:con.execute("INSERT INTO repo_sync VALUES(?,?,?,?,?,?,?,?) ON CONFLICT(repo) DO UPDATE SET status='PARTIAL',next_page=excluded.next_page,start_at=excluded.start_at,end_at=excluded.end_at,branch=excluded.branch,coverage_start=excluded.coverage_start,coverage_end=excluded.coverage_end",(repo,branch,start,end,page,cs,ce,"PARTIAL"))
    unknown=con.execute("SELECT sha,automation_hint FROM commits WHERE repo=? AND branch=? AND classification='UNKNOWN' AND detail_observed_at IS NULL AND committed_at>=? AND committed_at<=? ORDER BY committed_at DESC",(repo,branch,asof-90*86400,asof)).fetchall()
    queue=[]
    if unknown and max_details>0:queue.append(unknown[0])
    if len(unknown)>1 and max_details>1:queue.append(unknown[-1])
    for sha,automation_hint in queue:
        v=client.fetch("github",base+"/commits/"+sha,classify_files,ttl=180*86400)
        if not usable(v) or not v["value"]:continue
        classification=v["value"]["classification"]
        if automation_hint and classification=="TECHNICAL_CODE_CANDIDATE":classification="AUTOMATION_HINT_NEEDS_REVIEW"
        with con:con.execute("UPDATE commits SET classification=?,detail_observed_at=? WHERE repo=? AND branch=? AND sha=?",(classification,v["observed_at"],repo,branch,sha))
    releases=client.fetch("github",base+"/releases?per_page=20",release_transform,ttl=3*86400)
    pushed=dtstamp(meta["value"].get("pushed_at"))
    maintenance="ARCHIVED_PUBLIC_REPO" if meta["value"].get("archived") else "NO_OBSERVED_PUSH_90D_SELECTED_REPO" if pushed is not None and pushed<asof-90*86400 else "PUSH_OBSERVED_90D_SELECTED_REPO" if pushed is not None else "UNKNOWN"
    return {"status":"OBSERVED_PUBLIC_REPO_PARTIAL_OR_COMPLETE","repo":repo,"scope":repo_ref.get("scope"),"source":repo_ref.get("source"),
            "metadata":meta,"selected_repo_maintenance_status":maintenance,"last_page_status":last,"pages_this_run":pages,"activity":activity(con,repo,asof),"releases":releases,
            "roadmap_completion":"UNKNOWN","testnet_mainnet_launch":"UNKNOWN","note":"Public selected default branch only, not whole project. File-type heuristic not proof of contribution quality or roadmap completion."}
def activity(con,repo,asof):
    state=con.execute("SELECT coverage_start,coverage_end,status,next_page,branch FROM repo_sync WHERE repo=?",(repo,)).fetchone()
    out={}
    for days in (30,90):
        first=asof-days*86400
        rows=con.execute("SELECT actor_id,bot,merge_commit,automation_hint,classification,detail_observed_at FROM commits WHERE repo=? AND branch=? AND committed_at>=? AND committed_at<=?",(repo,state[4],first,asof)).fetchall() if state else []
        counts=collections.Counter(x[4] for x in rows)
        human=[x for x in rows if not x[1] and not x[2]]
        linked={x[0] for x in human if x[0] is not None}
        tech=[x for x in human if x[4]=="TECHNICAL_CODE_CANDIDATE"]
        codeactors={x[0] for x in tech if x[0] is not None}
        classified=sum(x[4] not in ("UNKNOWN","AUTOMATION_HINT_NEEDS_REVIEW","SMALL_CODE_CHANGE_NEEDS_REVIEW") for x in human)
        time_complete=bool(state and state[0] is not None and state[1] is not None and state[0]<=first and state[1]>=asof and state[2]=="COMPLETE")
        class_fraction=classified/len(human) if human else (1.0 if time_complete else None)
        out[str(days)]={"status":"OBSERVED_COMPLETE_PUBLIC_WINDOW" if time_complete and class_fraction==1 else "PARTIAL_OR_UNKNOWN",
                        "time_window_complete":time_complete,"classification_coverage_pct":100*class_fraction if class_fraction is not None else None,
                        "observed_commits_lower_bound":len(rows) if rows or time_complete else None,
                        "observed_linked_nonbot_nonmerge_accounts_lower_bound":len(linked) if rows or time_complete else None,
                        "unlinked_human_commit_count":sum(x[0] is None for x in human) if rows or time_complete else None,
                        "technical_file_heuristic_commits_lower_bound":len(tech) if classified or time_complete and not human else None,
                        "technical_linked_accounts_lower_bound":len(codeactors) if classified or time_complete and not human else None,
                        "class_counts":dict(counts),"coverage_start":state[0] if state else None,"coverage_end":state[1] if state else None,
                        "note":"Linked accounts ≠ distinct people; lower bound excludes bots, merge commits, docs/dependency-only; unknown file detail not counted."}
    return out
def source_coverage(fund,product,dev):
    observed=sum(m.get("status") in ("OBSERVED_ADAPTER","OBSERVED_ZERO_ADAPTER") for m in fund["metrics"].values())
    # Completeness for evidence fields, not weighted points. Do not equate documented product with verified users.
    return {"fundamentals":{"observed_adapter_metrics":observed,"expected_adapter_metrics":3,"tvl_numeric":fund["tvl"].get("value_usd") is not None,
                             "audited_revenue_verified":False,"score":None},
            "product_usage":{"product_documented":product.get("status")=="DOCUMENTED_PRODUCT","value_capture_documented":bool(product.get("value_capture")),
                             "unique_active_users_verified":False,"usage_growth_verified":False,"score":None},
            "developer_activity":{"repo_status":dev.get("status"),"window_30":dev.get("activity",{}).get("30",{}).get("status","UNKNOWN"),
                                    "window_90":dev.get("activity",{}).get("90",{}).get("status","UNKNOWN"),"score":None}}
def read_inputs(db,stage3):
    if not db.is_file() or db.is_symlink() or not stage3.is_dir() or stage3.is_symlink():raise ValueError("missing read-only source")
    today=dt.datetime.now(UTC).date().isoformat()
    paths=[x for x in stage3.glob(today+"-*.json") if x.is_file() and not x.is_symlink()]
    if not paths:return None
    risk=json.loads(max(paths,key=lambda p:p.stat().st_mtime).read_text(encoding="utf-8"))
    if risk.get("version")!="smallcap-risk-shadow/0.1" or not re.fullmatch("[0-9a-f]{64}",str(risk.get("registry_digest",""))) or not isinstance(risk.get("main_research_ids"),list):raise ValueError("invalid stage3 context")
    sid=risk.get("stage2_scan_id")
    c=sqlite3.connect(db.resolve().as_uri()+"?mode=ro",uri=True,timeout=5)
    try:
        c.execute("PRAGMA query_only=ON")
        row=c.execute("SELECT payload FROM scans WHERE scan_id=?",(sid,)).fetchone()
        if row is None:return None
        snap=json.loads(row[0])
        if digest(snap)!=sid:raise ValueError("stage2 immutable digest mismatch")
    finally:c.close()
    if risk.get("source_utc_date")!=today or dt.datetime.fromtimestamp(snap["observed_at"],UTC).date().isoformat()!=today:
        return None
    return sid,snap,risk
def analyze(sid,snap,risk,reg,client):
    validate_registry(reg)
    picks=set(risk.get("main_research_ids",[]));risk_rows={a["id"]:a for a in risk.get("assets",[]) if isinstance(a,dict) and "id" in a};ids=list(dict.fromkeys([*WATCH,*sorted(picks)]))
    if len(ids)>64:raise ValueError("bounded project universe exceeded")
    asof=int(snap["observed_at"]);registry_age=(dt.datetime.fromtimestamp(client.clock(),UTC).date()-dt.date.fromisoformat(reg["checked_on"])).days
    ll=llama_batch(client,reg)
    # Rotate first priority daily for fairness under budget/timeout. All output rows still kept.
    shift=int(asof//86400)%len(ids) if ids else 0
    order=ids[shift:]+ids[:shift];rows=[]
    for cid in order:
        p=reg["projects"].get(cid,{})
        f=fundamentals(p,ll)
        product=p.get("product",{"status":"UNKNOWN","value_capture":{"status":"UNKNOWN"}})
        reps=p.get("repos",[])
        primary=next((x for x in reps if x.get("status")=="OFFICIAL_DOC_LINK"),None)
        dev=sync_repo(client.con,client,primary,asof) if primary else {"status":"UNKNOWN","reason":"NO_CONFIRMED_PRIMARY_PUBLIC_REPO"}
        rows.append({"id":cid,"watch":cid in WATCH,"stage3_main_research":cid in picks,"stage3_analytical_pick_status":risk_rows.get(cid,{}).get("analytical_pick_status","UNKNOWN"),"stage3_ethics_hold":cid in risk.get("ethics_hold_ids",[]),"identity_status":p.get("identity_status","UNKNOWN"),"identity_evidence_stale":registry_age>30 or registry_age<0,
                     "fundamentals":f,"product":product,"public_development":dev,
                     "supplementary_repo_references":[x for x in reps if x is not primary],"criterion_coverage":source_coverage(f,product,dev),
                     "full_score":None})
    rows.sort(key=lambda x:x["id"])
    return {"version":VERSION,"stage2_scan_id":sid,"source_utc_date":dt.datetime.fromtimestamp(asof,UTC).date().isoformat(),
            "source_observed_at":asof,"stage3_registry_digest":risk.get("registry_digest"),"registry_version":reg["version"],"registry_digest":digest(reg),
            "registry_checked_on":reg["checked_on"],"registry_age_days":registry_age,"registry_stale":registry_age>30 or registry_age<0,
            "generated_at":client.clock(),"asset_count":len(rows),"assets":rows,"api_requests_this_run":dict(client.used),
            "api_status_counts":dict(client.statuses),"note":"No full score or buy recommendation; selective public evidence. All missing metrics unknown, no inferred actual paid users."}
def file_path(report,out):
    sid=report["stage2_scan_id"]
    if not re.fullmatch("[0-9a-f]{64}",sid):raise ValueError("invalid scan id")
    stage3_digest=report["stage3_registry_digest"]
    if not re.fullmatch("[0-9a-f]{64}",stage3_digest):raise ValueError("invalid stage3 registry digest")
    return out/(report["source_utc_date"]+"-"+sid[:16]+"-"+stage3_digest[:8]+"-"+report["registry_digest"][:12]+".json")
def save(report,out):
    path=file_path(report,out)
    if path.exists():
        if path.is_symlink():raise ValueError("refuse symlink")
        old=json.loads(path.read_text(encoding="utf-8"))
        if old.get("stage2_scan_id")==report["stage2_scan_id"] and old.get("registry_digest")==report["registry_digest"] and old.get("stage3_registry_digest")==report["stage3_registry_digest"] and old.get("version")==VERSION:
            return "ALREADY_CAPTURED"
        raise ValueError("conflicting snapshot")
    temp=out/("."+path.name+"."+str(os.getpid())+".tmp");created=False
    try:
        with temp.open("x",encoding="utf-8") as f:
            created=True;f.write(canonical(report)+"\n");f.flush();os.fsync(f.fileno())
        os.link(temp,path)
    finally:
        if created and temp.exists():temp.unlink()
    return "CAPTURED"
def health(out):
    files=[f for f in out.glob("*.json") if f.is_file() and not f.is_symlink()] if out.is_dir() and not out.is_symlink() else []
    if not files:return {"status":"NO_STAGE4_SNAPSHOT"}
    r=json.loads(max(files,key=lambda x:x.stat().st_mtime).read_text())
    return {"status":"FRESH" if r["source_utc_date"]==dt.datetime.now(UTC).date().isoformat() else "STALE_OR_GAP",
            "source_utc_date":r["source_utc_date"],"stage2_scan_id":r["stage2_scan_id"],"asset_count":r["asset_count"],
            "api_requests_this_run":r["api_requests_this_run"],"api_status_counts":r["api_status_counts"],
            "registry_stale":r["registry_stale"],"github_complete_public_windows":sum(a["criterion_coverage"]["developer_activity"]["window_90"]=="OBSERVED_COMPLETE_PUBLIC_WINDOW" for a in r["assets"]),
            "fundamental_adapter_observations":sum(a["criterion_coverage"]["fundamentals"]["observed_adapter_metrics"] for a in r["assets"])}
def main(argv=None):
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("--db",type=Path);p.add_argument("--stage3",type=Path);p.add_argument("--out",type=Path,required=True)
    p.add_argument("--registry",type=Path,default=Path(__file__).with_name("registry.json"))
    p.add_argument("--status",action="store_true")
    args=p.parse_args(argv)
    if args.status:print(canonical(health(args.out)));return
    if args.db is None or args.stage3 is None:p.error("source paths required")
    if args.out.is_symlink() or any(args.out.resolve().is_relative_to(x.resolve()) for x in (args.db.parent,args.stage3)):p.error("output must be separate")
    inputs=read_inputs(args.db,args.stage3)
    if inputs is None:print("SMALLCAP4_SKIPPED_STALE_OR_MISSING_STAGE2_STAGE3");return
    sid,snap,risk=inputs;reg=read_registry(args.registry)
    args.out.mkdir(parents=True,exist_ok=True)
    stub={"stage2_scan_id":sid,"source_utc_date":risk["source_utc_date"],"stage3_registry_digest":risk["registry_digest"],"registry_digest":digest(reg)}
    existing=file_path(stub,args.out)
    if existing.exists():
        if existing.is_symlink():p.error("output symlink refused")
        previous=json.loads(existing.read_text(encoding="utf-8"))
        if previous.get("version")!=VERSION or previous.get("stage2_scan_id")!=sid or previous.get("registry_digest")!=stub["registry_digest"] or previous.get("stage3_registry_digest")!=stub["stage3_registry_digest"]:raise ValueError("conflicting snapshot")
        print("SMALLCAP4_ALREADY_CAPTURED");return
    cache_path=args.out/"cache.sqlite"
    if cache_path.is_symlink():p.error("cache symlink refused")
    con=sqlite3.connect(cache_path,timeout=5);init(con)
    try:
        client=BudgetClient(con);report=analyze(sid,snap,risk,reg,client)
        save_status=save(report,args.out)
        print("SMALLCAP4",save_status,report["asset_count"],"requests",report["api_requests_this_run"],"source_statuses",report["api_status_counts"])
    finally:con.close()
if __name__=="__main__":main()
