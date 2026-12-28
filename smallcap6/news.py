"""CapitalRadar stage6: bounded official-source headlines and sector cap/turnover proxies."""
from __future__ import annotations
import argparse,collections,datetime as dt,email.utils,hashlib,html,html.parser,json,math,re,sqlite3,statistics,time,unicodedata,urllib.error,urllib.parse,urllib.request,urllib.robotparser,xml.etree.ElementTree as ET
from pathlib import Path
UTC=dt.timezone.utc
VERSION="smallcap-narrative-shadow/0.1"
WATCH=("livepeer","iexec-rlc","nosana","geodnet","dia-data","pocket-network","helium")
HORIZONS=(7,30)
USER_AGENT="CapitalRadarShadow/1.0"
MAX_GETS=16
MAX_BYTES=3*1024*1024
CG_URL="https://api.coingecko.com/api/v3/coins/categories"
def canonical(x):return json.dumps(x,ensure_ascii=False,sort_keys=True,separators=(",",":"),allow_nan=False)
def digest(x):return hashlib.sha256(canonical(x).encode()).hexdigest()
def day(t):return dt.datetime.fromtimestamp(t,UTC).date()
def number(x,nonnegative=True):
    if isinstance(x,bool):return None
    try:
        n=float(x);return n if math.isfinite(n) and (not nonnegative or n>=0) else None
    except (ValueError,TypeError):return None
def clean_text(x):
    return re.sub(r"\s+"," ",html.unescape(str(x or ""))).strip()[:300]
def title_norm(s):
    return re.sub(r"[\W_]+"," ",unicodedata.normalize("NFKC",s).casefold()).strip()
def normalized_url(raw,base,hosts):
    if not raw:return None
    try:
        u=urllib.parse.urlsplit(urllib.parse.urljoin(base,raw))
        host=(u.hostname or "").lower()
        if u.scheme not in ("https","http") or host not in hosts or u.username or u.password:return None
        query=[(k,v) for k,v in urllib.parse.parse_qsl(u.query,keep_blank_values=True) if not k.lower().startswith("utm_") and k.lower() not in ("fbclid","gclid","mc_cid","mc_eid")]
        path=u.path.rstrip("/") or "/"
        return urllib.parse.urlunsplit(("https",host,path,urllib.parse.urlencode(sorted(query)),""))
    except (ValueError,TypeError):return None
def parse_date(value):
    """UTC timestamps only if timezone known; date-only is day precision, not precise 48h."""
    text=str(value or "").strip()
    if not text:return {"raw":None,"timestamp":None,"precision":"UNKNOWN"}
    try:
        if re.fullmatch(r"\d{4}-\d{2}-\d{2}",text):
            d=dt.date.fromisoformat(text)
            return {"raw":text,"timestamp":dt.datetime.combine(d,dt.time.min,UTC).timestamp(),"precision":"DAY"}
        try:d=dt.datetime.fromisoformat(text.replace("Z","+00:00"))
        except ValueError:d=email.utils.parsedate_to_datetime(text)
        if d.tzinfo is None:return {"raw":text[:100],"timestamp":None,"precision":"UNKNOWN"}
        return {"raw":text[:100],"timestamp":d.astimezone(UTC).timestamp(),"precision":"SECOND"}
    except (ValueError,TypeError,OverflowError,AttributeError):return {"raw":text[:100],"timestamp":None,"precision":"UNKNOWN"}
def age(date,now):
    stamp=date["timestamp"]
    if stamp is None:return {"status":"UNDATED_OR_UNVERIFIED","age_hours":None,"age_days":None}
    if stamp>now+300:return {"status":"FUTURE_DATE_UNVERIFIED","age_hours":None,"age_days":None}
    if date["precision"]=="DAY":
        d=(day(now)-day(stamp)).days
        return {"status":"RECENT_DAY_PRECISION" if 0<=d<=2 else "OLDER_DAY_PRECISION","age_hours":None,"age_days":d}
    hours=max(0,(now-stamp)/3600)
    return {"status":"RECENT_48H" if hours<=48 else "OLDER","age_hours":round(hours,2),"age_days":None}
def validate_registry(reg):
    if not reg.get("version") or not isinstance(reg.get("sources"),list):raise ValueError("invalid registry")
    dt.date.fromisoformat(reg["checked_on"]);seen=set();cats=set()
    for s in reg["sources"]:
        if s["id"] in seen or s.get("type") not in ("RSS","HTML"):raise ValueError("duplicate or unsupported source")
        seen.add(s["id"])
        u=urllib.parse.urlsplit(s["url"])
        if u.scheme!="https" or u.hostname not in s.get("allowed_hosts",[]) or u.username or u.password:raise ValueError("invalid official URL")
    for c in reg["categories"]:
        if c.get("id"):
            if c["id"] in cats or c.get("status")!="COINGECKO_ID_VERIFIED":raise ValueError("unverified category")
            cats.add(c["id"])
    for p in reg.get("partner_evidence",[]):
        a,b=p.get("party_a_url",""),p.get("party_b_url","")
        if not (a.startswith("https://") and b.startswith("https://") and urllib.parse.urlsplit(a).hostname!=urllib.parse.urlsplit(b).hostname and p.get("official_both_sides_verified") is True and p.get("claim_id")):
            raise ValueError("partner claim requires independently verified official links")
def read_registry(p):
    reg=json.loads(p.read_text(encoding="utf-8"));validate_registry(reg);return reg
def init(c):
    c.executescript("""
    PRAGMA foreign_keys=ON;
    CREATE TABLE IF NOT EXISTS snapshots(day TEXT NOT NULL,version TEXT NOT NULL,digest TEXT NOT NULL UNIQUE,
          observed_at REAL NOT NULL,payload TEXT NOT NULL,PRIMARY KEY(day,version));
    CREATE TABLE IF NOT EXISTS request_log(day TEXT NOT NULL,host TEXT NOT NULL,requested_at REAL NOT NULL,url TEXT NOT NULL,status TEXT NOT NULL);
    CREATE INDEX IF NOT EXISTS request_budget ON request_log(day,host);
    CREATE TABLE IF NOT EXISTS host_block(day TEXT NOT NULL,host TEXT NOT NULL,reason TEXT NOT NULL,PRIMARY KEY(day,host));
    CREATE TABLE IF NOT EXISTS cache(url TEXT PRIMARY KEY,observed_at REAL NOT NULL,etag TEXT,last_modified TEXT,body TEXT NOT NULL);
    CREATE TABLE IF NOT EXISTS stories(story_id TEXT PRIMARY KEY,first_seen REAL NOT NULL,last_seen REAL NOT NULL);
    CREATE TABLE IF NOT EXISTS story_alias(alias TEXT PRIMARY KEY,story_id TEXT NOT NULL REFERENCES stories(story_id));
    CREATE TABLE IF NOT EXISTS story_observations(day TEXT NOT NULL,source_id TEXT NOT NULL,revision_hash TEXT NOT NULL,story_id TEXT NOT NULL,
          observed_at REAL NOT NULL,payload TEXT NOT NULL,PRIMARY KEY(day,source_id,revision_hash));
    CREATE INDEX IF NOT EXISTS story_revision ON story_observations(source_id,revision_hash);
    """)
class Client:
    def __init__(self,c,reg,transport=None,clock=time.time,deadline_seconds=180):
        self.con=c;self.reg=reg;self.transport=transport or http_get;self.clock=clock;self.start=clock()
        self.capture_day=day(self.start).isoformat();self.deadline=self.start+deadline_seconds
        self.used=0;self.statuses=collections.Counter()
        self.allowed_hosts={h for s in reg["sources"] for h in s["allowed_hosts"]}|{"api.coingecko.com"}
    def fetch(self,url,transform,ttl=18*3600,robots=False):
        u=urllib.parse.urlsplit(url);host=u.hostname;now=self.clock()
        if u.scheme!="https" or host not in self.allowed_hosts or u.username or u.password:raise ValueError("unapproved source")
        cached=self.con.execute("SELECT observed_at,etag,last_modified,body FROM cache WHERE url=?",(url,)).fetchone()
        def out(status,value=None,observed_at=None,reason=None):
            self.statuses[status]+=1
            return dict(status=status,value=value,observed_at=observed_at,reason=reason)
        if cached and 0<=now-cached[0]<=ttl:return out("CACHE",json.loads(cached[3]),cached[0])
        def unavailable(reason):
            return out("STALE_CACHE",json.loads(cached[3]),cached[0],reason) if cached else out("UNKNOWN",reason=reason)
        if day(now).isoformat()!=self.capture_day:return unavailable("CAPTURE_DAY_CHANGED")
        block=self.con.execute("SELECT reason FROM host_block WHERE day=? AND host=?",(self.capture_day,host)).fetchone()
        if block:return unavailable("DAY_HOST_BACKOFF_"+block[0])
        total=self.con.execute("SELECT COUNT(*) FROM request_log WHERE day=?",(self.capture_day,)).fetchone()[0]
        if now>=self.deadline or total>=MAX_GETS:return unavailable("BUDGET_OR_DEADLINE")
        self.used+=1
        with self.con:self.con.execute("INSERT INTO request_log VALUES(?,?,?,?,?)",(self.capture_day,host,now,url,"ATTEMPT"))
        headers={"User-Agent":USER_AGENT,"Accept":"application/xml,text/html,application/json,text/plain"}
        if cached and cached[1]:headers["If-None-Match"]=cached[1]
        if cached and cached[2]:headers["If-Modified-Since"]=cached[2]
        try:
            code,raw_headers,body,final_url=self.transport(url,headers,self.allowed_hosts)
            h={str(k).lower():str(v) for k,v in raw_headers.items()}
            if urllib.parse.urlsplit(final_url).hostname not in self.allowed_hosts:raise ValueError("UNAPPROVED_REDIRECT")
            if code in (403,418,429,503):
                with self.con:self.con.execute("INSERT OR IGNORE INTO host_block VALUES(?,?,?)",(self.capture_day,host,"HTTP_"+str(code)))
                raise ValueError("HTTP_"+str(code))
            if code==304 and cached:
                data=json.loads(cached[3]);etag=h.get("etag") or cached[1];lm=h.get("last-modified") or cached[2]
            elif code==200:
                data=transform(body);etag=h.get("etag");lm=h.get("last-modified")
            elif code==404 and robots:
                data={"status":"NO_ROBOTS_FILE_404","rules":""};etag=None;lm=None
            else:raise ValueError("HTTP_"+str(code))
            observed=self.clock()
            with self.con:
                self.con.execute("INSERT INTO cache VALUES(?,?,?,?,?) ON CONFLICT(url) DO UPDATE SET observed_at=excluded.observed_at,etag=excluded.etag,last_modified=excluded.last_modified,body=excluded.body",(url,observed,etag,lm,canonical(data)))
                self.con.execute("UPDATE request_log SET status=? WHERE day=? AND requested_at=? AND url=?",(str(code),self.capture_day,now,url))
            return out("OK" if code!=304 else "NOT_MODIFIED",data,observed)
        except (ValueError,TypeError,KeyError,OSError,ET.ParseError) as exc:
            with self.con:self.con.execute("UPDATE request_log SET status='FAILED' WHERE day=? AND requested_at=? AND url=?",(self.capture_day,now,url))
            return unavailable(str(exc)[:96] if isinstance(exc,ValueError) else type(exc).__name__)
def http_get(url,headers,allowed_hosts):
    # Prevent any external redirect before a request is made.
    class Guard(urllib.request.HTTPRedirectHandler):
        def redirect_request(self,req,fp,code,msg,h,newurl):
            u=urllib.parse.urlsplit(newurl)
            if u.scheme!="https" or u.hostname not in allowed_hosts or u.username or u.password:return None
            return super().redirect_request(req,fp,code,msg,h,newurl)
    opener=urllib.request.build_opener(Guard())
    try:
        with opener.open(urllib.request.Request(url,headers=headers),timeout=8) as response:
            b=response.read(MAX_BYTES+1)
            if len(b)>MAX_BYTES:raise ValueError("RESPONSE_TOO_LARGE")
            return response.status,dict(response.headers),b,response.geturl()
    except urllib.error.HTTPError as e:return e.code,dict(e.headers),b"",url
def usable(r):return r.get("status") in ("OK","CACHE","NOT_MODIFIED")
def entry(source,title,url,published=None,updated=None,guid=None,revision_body=None,parse_method="RSS"):
    title=clean_text(title)
    url=normalized_url(url,source["url"],source["allowed_hosts"])
    if not url or len(title)<8:return None
    authored=parse_date(published);modified=parse_date(updated)
    text_digest=digest(str(revision_body)) if revision_body else None
    item={"source_id":source["id"],"scope":source["scope"],"asset_id":source.get("asset_id"),
          "headline":title,"url":url,"guid":str(guid)[:300] if guid else None,
          "published":authored,"updated":modified,"parse_method":parse_method,
          "content_revision_digest":text_digest}
    item["revision_hash"]=digest(item)
    return item
def tagname(tag):return str(tag).rsplit("}",1)[-1].lower()
def child(node,name):
    n=next((x for x in node if tagname(x.tag)==name.lower()),None)
    return clean_text(" ".join(n.itertext())) if n is not None else None
def parse_feed(source):
    def transform(body):
        if b"<!DOCTYPE" in body.upper() or b"<!ENTITY" in body.upper():raise ValueError("XML_DTD_ENTITY_REFUSED")
        root=ET.fromstring(body);items=[]
        nodes=[n for n in root.iter() if tagname(n.tag) in ("item","entry")]
        for n in nodes[:100]:
            title=child(n,"title");link=None
            for x in n:
                if tagname(x.tag)=="link":
                    if x.attrib.get("rel","alternate") in ("alternate",""):
                        link=x.attrib.get("href") or x.text
                        if link:break
            published=child(n,"pubdate") or child(n,"published") or child(n,"date")
            updated=child(n,"updated") or child(n,"modified")
            guid=child(n,"guid") or child(n,"id")
            desc_nodes=[x for x in n if tagname(x.tag) in ("description","summary","content","encoded")]
            rev=" ".join(" ".join(x.itertext()) for x in desc_nodes) if desc_nodes else None
            e=entry(source,title,link,published,updated,guid,rev,parse_method="ATOM" if tagname(n.tag)=="entry" else "RSS")
            if e:items.append(e)
        if not nodes:raise ValueError("NO_RSS_OR_ATOM_ENTRIES")
        return {"format":"RSS_OR_ATOM_PARSED","observed_entries":len(nodes),"accepted_entries":len(items),"items":items}
    return transform
def valid_article_url(raw,source):
    u=normalized_url(raw,source["url"],source["allowed_hosts"])
    if not u:return None
    path=urllib.parse.urlsplit(u).path
    prefixes=source.get("path_prefixes",[source.get("path_prefix","/")])
    if not any(path.startswith(x) and len(path)>len(x) for x in prefixes):return None
    return u
class ArticleParser(html.parser.HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True);self.articles=[];self.anchors=[];self.jsonld=[]
        self.active_article=None;self.active_anchor=None;self.heading=None;self.script=None
    def handle_starttag(self,tag,attrs):
        a=dict(attrs)
        if tag=="article" and self.active_article is None:self.active_article={"links":[],"titles":[],"date":None}
        if tag=="a" and self.active_anchor is None:self.active_anchor={"url":a.get("href"),"text":[],"head":[],"date":None}
        if tag in ("h1","h2","h3","h4"):self.heading=[]
        if tag=="time":
            val=a.get("datetime")
            if val and self.active_article is not None:self.active_article["date"]=val
            if val and self.active_anchor is not None:self.active_anchor["date"]=val
        if tag=="script" and str(a.get("type","")).lower()=="application/ld+json":self.script=[]
    def handle_data(self,data):
        if self.script is not None:self.script.append(data);return
        if self.heading is not None:self.heading.append(data)
        if self.active_anchor is not None:self.active_anchor["text"].append(data)
    def handle_endtag(self,tag):
        if tag=="script" and self.script is not None:
            self.jsonld.append("".join(self.script));self.script=None
        if tag in ("h1","h2","h3","h4") and self.heading is not None:
            t=clean_text(" ".join(self.heading))
            if t:
                if self.active_anchor is not None:self.active_anchor["head"].append(t)
                if self.active_article is not None:self.active_article["titles"].append(t)
            self.heading=None
        if tag=="a" and self.active_anchor is not None:
            a=self.active_anchor;self.anchors.append(a)
            if self.active_article is not None:self.active_article["links"].append(a)
            self.active_anchor=None
        if tag=="article" and self.active_article is not None:
            self.articles.append(self.active_article);self.active_article=None
def walk_json(x,depth=0):
    if depth>16:return
    if isinstance(x,dict):
        yield x
        for key in ("@graph","itemListElement","item","mainEntity"):
            if key in x:yield from walk_json(x[key],depth+1)
    elif isinstance(x,list):
        for item in x[:200]:yield from walk_json(item,depth+1)
def parse_html(source):
    def transform(body):
        parser=ArticleParser();parser.feed(body.decode("utf-8",errors="replace"));found={}
        def add(title,url,pub=None,upd=None,method="HTML"):
            u=valid_article_url(url,source)
            if not u:return
            e=entry(source,title,u,pub,upd,parse_method=method)
            if not e:return
            old=found.get(u)
            if old is None or old["published"]["timestamp"] is None and e["published"]["timestamp"] is not None:found[u]=e
        for raw in parser.jsonld:
            try:obj=json.loads(raw)
            except ValueError:continue
            for x in walk_json(obj):
                types=x.get("@type",[]);types=[types] if isinstance(types,str) else types
                if not any(t in ("BlogPosting","NewsArticle","Article") for t in types):continue
                url=x.get("url") or x.get("mainEntityOfPage")
                if isinstance(url,dict):url=url.get("@id")
                add(x.get("headline") or x.get("name"),url,x.get("datePublished"),x.get("dateModified"),"HTML_JSON_LD")
        for a in parser.articles:
            for link in a["links"]:
                title=(link["head"] or a["titles"] or [None])[0]
                if title:add(title,link["url"],link["date"] or a["date"],method="HTML_ARTICLE")
        for a in parser.anchors:
            if a["head"]:add(a["head"][0],a["url"],a["date"],method="HTML_HEADING_LINK")
        items=list(found.values())[:100]
        return {"format":"HTML_CONSERVATIVE_PARSED" if items else "HTML_FORMAT_UNKNOWN",
                "observed_entries":len(items),"accepted_entries":len(items),"items":items}
    return transform
def parse_robots(body):
    text=body.decode("utf-8",errors="replace")
    if "<html" in text[:500].lower() or "<!doctype" in text[:500].lower():raise ValueError("ROBOTS_NOT_TEXT")
    return {"status":"ROBOTS_TEXT","rules":text[:65536]}
def source_fetch(client,s):
    if s["type"]=="HTML":
        u=urllib.parse.urlsplit(s["url"]);robots=client.fetch("https://"+u.netloc+"/robots.txt",parse_robots,ttl=7*86400,robots=True)
        if not usable(robots):return {"status":"UNKNOWN_ROBOTS","reason":robots.get("reason"),"value":None,"observed_at":None}
        rp=urllib.robotparser.RobotFileParser();rp.parse(robots["value"]["rules"].splitlines())
        if not rp.can_fetch(USER_AGENT,s["url"]):
            return {"status":"ROBOTS_DISALLOWED","value":None,"reason":"NO_PAGE_FETCH","observed_at":robots["observed_at"]}
        return client.fetch(s["url"],parse_html(s))
    return client.fetch(s["url"],parse_feed(s))
def aliases(item):
    result=["url:"+item["url"]]
    if item.get("guid"):result.append("guid:"+item["source_id"]+":"+item["guid"])
    norm=title_norm(item["headline"])
    if len(norm)>=20:
        date=item["published"]["timestamp"]
        result.append("title:"+norm+":"+day(date).isoformat() if date is not None else "undated-title:"+item["source_id"]+":"+norm)
    return result
def topics(title):
    t=title.casefold();tags=[]
    patterns={"PARTNERSHIP_OR_INTEGRATION_KEYWORD":r"partner|collaborat|integrat|сотруднич|партнёр|партнер",
              "GOVERNANCE_OR_TOKENOMICS":r"governance|proposal|treasury|unlock|staking|vote",
              "SECURITY":r"hack|exploit|security|vulnerab|incident",
              "RELEASE_OR_MIGRATION":r"release|upgrade|mainnet|testnet|migration|launch",
              "MACRO_OR_REGULATORY":r"federal reserve|fomc|inflation|sec charges|regulat|enforcement"}
    for k,p in patterns.items():
        if re.search(p,t,re.I):tags.append(k)
    return tags
def store_story(con,item,capture_day,observed,partner_evidence):
    keys=aliases(item)
    matches={row[0] for k in keys for row in con.execute("SELECT story_id FROM story_alias WHERE alias=?",(k,)).fetchall()}
    conflict=len(matches)>1
    sid=sorted(matches)[0] if matches else digest({"first_alias":keys[0]})
    prior=con.execute("SELECT first_seen FROM stories WHERE story_id=?",(sid,)).fetchone()
    rev_before=con.execute("SELECT 1 FROM story_observations WHERE source_id=? AND revision_hash=?",(item["source_id"],item["revision_hash"])).fetchone()
    with con:
        con.execute("INSERT OR IGNORE INTO stories VALUES(?,?,?)",(sid,observed,observed))
        con.execute("UPDATE stories SET last_seen=MAX(last_seen,?) WHERE story_id=?",(observed,sid))
        for k in keys:con.execute("INSERT OR IGNORE INTO story_alias VALUES(?,?)",(k,sid))
        con.execute("INSERT OR IGNORE INTO story_observations VALUES(?,?,?,?,?,?)",(capture_day,item["source_id"],item["revision_hash"],sid,observed,canonical(item)))
    tags=topics(item["headline"]);partner=None
    if "PARTNERSHIP_OR_INTEGRATION_KEYWORD" in tags:
        verified=next((e for e in partner_evidence if item["url"] in (e["party_a_url"],e["party_b_url"]) and e.get("official_both_sides_verified")),None)
        partner={"status":"VERIFIED_TWO_OFFICIAL_SIDES" if verified else "CLAIM_REQUIRES_INDEPENDENT_VERIFICATION","evidence":verified}
    return dict(item,story_id=sid,first_seen=prior[0] if prior else observed,new_story=prior is None,
                new_revision=rev_before is None,alias_conflict=conflict,topic_tags=tags,partner_claim=partner)
def category_transform(reg):
    ids={c["id"] for c in reg["categories"] if c.get("id")}
    def transform(body):
        data=json.loads(body)
        if not isinstance(data,list):raise ValueError("INVALID_CATEGORY_LIST")
        found=collections.defaultdict(list)
        for obj in data:
            if not isinstance(obj,dict):continue
            if obj.get("id") in ids:
                found[obj["id"]].append({"id":obj["id"],"name":clean_text(obj.get("name")),
                    "market_cap_usd":number(obj.get("market_cap")),"volume_24h_usd":number(obj.get("volume_24h")),
                    "provider_market_cap_change_24h_pct":number(obj.get("market_cap_change_24h"),False),"updated_at":parse_date(obj.get("updated_at"))})
        return {"provider_category_count":len(data),"matches":dict(found)}
    return transform
def category_rows(reg,response,now):
    found=(response.get("value") or {}).get("matches",{})
    out=[]
    for c in reg["categories"]:
        base={"id":c.get("id"),"theme":c["theme"],"identity_status":c["status"],"source":CG_URL,
              "comparison_identity":digest(c),"ethics_review":c.get("ethics_review"),"provider_status":response.get("status"),"provider_reason":response.get("reason"),"source_observed_at":response.get("observed_at"),"status":"UNKNOWN","reason":"NO_VERIFIED_CATEGORY_OR_DATA","market_cap_usd":None,
              "volume_24h_usd":None,"provider_market_cap_change_24h_pct":None,"turnover_vol_to_cap_pct":None}
        if c.get("id") and len(found.get(c["id"],[]))==1:
            val=found[c["id"]][0];base.update(val)
            stamp=val["updated_at"]["timestamp"]
            fresh=usable(response) and stamp is not None and val["updated_at"]["precision"]=="SECOND" and -120<=now-stamp<=1800
            cap=val["market_cap_usd"];vol=val["volume_24h_usd"]
            if fresh and cap is not None and cap>0 and vol is not None:
                turnover=100*vol/cap
                change=val["provider_market_cap_change_24h_pct"]
                outlier=turnover>200 or (change is not None and abs(change)>100)
                base.update(status="OUTLIER_REVIEW" if outlier else "OBSERVED_CAP_VOLUME_PROXY",reason="CAP_CHANGE_OR_TURNOVER_EXTREME_HEURISTIC" if outlier else None,turnover_vol_to_cap_pct=turnover,source_observed_at=response["observed_at"])
            else:
                base.update(status="UNKNOWN_OR_STALE",reason="STALE_SOURCE_OR_INCOMPLETE_CATEGORY_FIELDS",source_observed_at=response.get("observed_at"))
        out.append(base)
    return out
def context_read(db,stage3,stage4,stage5,capture_day):
    context={"stage2_scan_id":None,"stage2_status":"UNKNOWN","stage3_status":"UNKNOWN","stage4_status":"UNKNOWN","stage5_status":"UNKNOWN",
             "priority_ids":[],"prices_by_day":{}}
    if db is None or not db.is_file() or db.is_symlink():return context
    try:
        c=sqlite3.connect(db.resolve().as_uri()+"?mode=ro",uri=True,timeout=5)
        try:
            c.execute("PRAGMA query_only=ON")
            row=c.execute("SELECT scan_id,observed_at FROM scans WHERE utc_date=? AND version=? ORDER BY observed_at DESC LIMIT 1",(capture_day,"smallcap-history-shadow/0.1")).fetchone()
            if row is None:return context
            sid=row[0];context.update(stage2_scan_id=sid,stage2_status="CURRENT_READ_ONLY")
            if stage3 and stage3.is_dir() and not stage3.is_symlink():
                files=[p for p in stage3.glob(capture_day+"-*.json") if p.is_file() and not p.is_symlink()]
                if files:
                    s=json.loads(max(files,key=lambda p:p.stat().st_mtime).read_text())
                    if s.get("stage2_scan_id")==sid and s.get("source_utc_date")==capture_day:
                        context["stage3_status"]="CURRENT_READ_ONLY";context["stage3_registry_digest"]=s.get("registry_digest");context["priority_ids"]=[x for x in s.get("main_research_ids",[]) if isinstance(x,str)][:64]
                        context["stage3_ethics_hold_ids"]=s.get("ethics_hold_ids",[])
            if stage4 and stage4.is_dir() and not stage4.is_symlink():
                files=[p for p in stage4.glob(capture_day+"-*.json") if p.is_file() and not p.is_symlink()]
                if files:
                    s4=json.loads(max(files,key=lambda p:p.stat().st_mtime).read_text())
                    if s4.get("stage2_scan_id")==sid and s4.get("stage3_registry_digest")==context.get("stage3_registry_digest"):
                        context["stage4_status"]="CURRENT_READ_ONLY";context["stage4_registry_digest"]=s4.get("registry_digest")
            ids=sorted(set(WATCH)|set(context["priority_ids"])|{"bitcoin"})
            for h in (0,*HORIZONS):
                d=(dt.date.fromisoformat(capture_day)-dt.timedelta(days=h)).isoformat()
                source=c.execute("SELECT scan_id,observed_at FROM scans WHERE utc_date=? AND version=? ORDER BY observed_at DESC LIMIT 1",(d,"smallcap-history-shadow/0.1")).fetchone()
                if not source:continue
                vals={};q="SELECT id,payload FROM assets WHERE scan_id=? AND id IN ("+",".join("?" for _ in ids)+")"
                for cid,body in c.execute(q,(source[0],*ids)):
                    r=json.loads(body);cg=r.get("cg") or {};price=number(cg.get("current_price"));stamp=parse_date(cg.get("last_updated"))
                    fresh=price is not None and price>0 and stamp["timestamp"] is not None and stamp["precision"]=="SECOND" and -120<=source[1]-stamp["timestamp"]<=1800
                    vals[cid]={"status":"VALID_STAGE2_OBSERVED_PRICE" if fresh else "UNKNOWN_OR_STALE","price_usd":price if fresh else None,
                               "cg_last_updated":stamp["raw"],"stage2_scan_id":source[0],"observed_at":source[1]}
                context["prices_by_day"][d]=vals
        finally:c.close()
    except (sqlite3.Error,OSError,ValueError,TypeError):context["stage2_status"]="PARTIAL_OR_UNAVAILABLE"
    if stage5 and stage5.is_dir() and not stage5.is_symlink():
        p=stage5/"history.sqlite"
        if p.is_file() and not p.is_symlink():
            try:
                c=sqlite3.connect(p.resolve().as_uri()+"?mode=ro",uri=True,timeout=5)
                try:
                    c.execute("PRAGMA query_only=ON")
                    old=c.execute("SELECT digest,payload FROM snapshots WHERE day=? AND version=?",(capture_day,"smallcap-onchain-shadow/0.1")).fetchone()
                    if old:
                        s5=json.loads(old[1])
                        context["stage5_snapshot_digest"]=old[0]
                        context["stage5_status"]="CURRENT_READ_ONLY" if s5.get("prior_context",{}).get("stage2_scan_id")==context.get("stage2_scan_id") else "CURRENT_CHAIN_CONTEXT_UNVERIFIED"
                finally:c.close()
            except sqlite3.Error:pass
    return context
def project_returns(reg,context,capture_day):
    ids=sorted(set(WATCH)|set(context.get("priority_ids",[])));prices=context.get("prices_by_day",{})
    rows=[]
    for cid in ids:
        them=reg["project_themes"].get(cid,{})
        row={"id":cid,"themes":them.get("themes",[]),"theme_identity_status":them.get("status","UNKNOWN"),"theme_source":them.get("source"),
             "stage3_main_research":cid in context.get("priority_ids",[]),"price_changes":{},"ethics_review":reg.get("ethics_review",{}).get(cid),
             "sector_membership_verified":False}
        current=prices.get(capture_day,{});p0=current.get(cid,{}).get("price_usd");btc0=current.get("bitcoin",{}).get("price_usd")
        for h in HORIZONS:
            date=(dt.date.fromisoformat(capture_day)-dt.timedelta(days=h)).isoformat();prev=prices.get(date,{})
            p1=prev.get(cid,{}).get("price_usd");btc1=prev.get("bitcoin",{}).get("price_usd")
            val={"status":"UNKNOWN","baseline_day":date,"return_pct":None,"btc_relative_pct":None,"peer_comparison":[]}
            if all(x is not None and x>0 for x in (p0,p1)):
                val.update(status="OBSERVED_EXACT_STAGE2_DAY_PRICE_CHANGE",return_pct=(p0/p1-1)*100)
                if btc0 and btc1:val["btc_relative_pct"]=((p0/p1)/(btc0/btc1)-1)*100
            row["price_changes"][str(h)]=val
        rows.append(row)
    for row in rows:
        for h in HORIZONS:
            val=row["price_changes"][str(h)]
            for theme in row["themes"]:
                peers=[x for x in rows if x["id"]!=row["id"] and theme in x["themes"]]
                ret=[x["price_changes"][str(h)]["return_pct"] for x in peers if x["price_changes"][str(h)]["return_pct"] is not None]
                item={"theme":theme,"known_peer_count":len(peers),"covered_peer_count":len(ret),"median_peer_return_pct":None,"relative_to_peer_median_pct":None,
                      "status":"UNKNOWN_OR_INSUFFICIENT","note":"Curated thematic watchlist peer basket, NOT verified CoinGecko category members or general sector return."}
                if val["return_pct"] is not None and len(ret)>=3 and len(ret)>=.8*len(peers):
                    med=statistics.median(ret);item.update(status="OBSERVED_THEMATIC_PEER_PROXY",median_peer_return_pct=med,relative_to_peer_median_pct=((1+val["return_pct"]/100)/(1+med/100)-1)*100 if med>-100 else None)
                val["peer_comparison"].append(item)
    return rows
def category_history(con,rows,btc,capture_day):
    for row in rows:
        row["changes"]={}
        for h in HORIZONS:
            old_day=(dt.date.fromisoformat(capture_day)-dt.timedelta(days=h)).isoformat()
            result={"status":"UNKNOWN","baseline_day":old_day,"cap_change_pct":None,"turnover_change_pp":None,"btc_relative_cap_proxy_pct":None}
            if row["status"]=="OBSERVED_CAP_VOLUME_PROXY":
                old=con.execute("SELECT payload FROM snapshots WHERE day=? AND version=?",(old_day,VERSION)).fetchone()
                if old:
                    past=json.loads(old[0])
                    prev=next((x for x in past["categories"] if x.get("id")==row.get("id") and x["comparison_identity"]==row["comparison_identity"]),None)
                    if prev and prev["status"]=="OBSERVED_CAP_VOLUME_PROXY" and prev["market_cap_usd"]>0:
                        growth=row["market_cap_usd"]/prev["market_cap_usd"]
                        result.update(status="OBSERVED_CAP_PROXY_NOT_FLOW",cap_change_pct=(growth-1)*100,
                                      turnover_change_pp=row["turnover_vol_to_cap_pct"]-prev["turnover_vol_to_cap_pct"])
                        before=(past.get("btc_anchor") or {}).get("price_usd");now=(btc or {}).get("price_usd")
                        if before and now:result["btc_relative_cap_proxy_pct"]=(growth/(now/before)-1)*100
            row["changes"][str(h)]=result
def capture(con,reg,client,context=None):
    validate_registry(reg);context=context or {};all_sources=[];stories=[]
    category_response=client.fetch(CG_URL,category_transform(reg),ttl=18*3600)
    for source in reg["sources"]:
        response=source_fetch(client,source)
        val=response.get("value") or {};items=val.get("items",[])
        accepted=[]
        if usable(response) and response.get("observed_at") is not None and day(response["observed_at"]).isoformat()==client.capture_day:
            seen_revisions=set()
            for item in items:
                if item["revision_hash"] in seen_revisions:continue
                seen_revisions.add(item["revision_hash"])
                x=store_story(con,item,client.capture_day,response["observed_at"],reg.get("partner_evidence",[]))
                x["publication_age"]=age(x["published"],client.clock())
                x["updated_age"]=age(x["updated"],client.clock())
                x["source_observed_at"]=response["observed_at"];accepted.append(x);stories.append(x)
        all_sources.append({"id":source["id"],"asset_id":source.get("asset_id"),"scope":source["scope"],"url":source["url"],
                            "status":response["status"],"reason":response.get("reason"),"observed_at":response.get("observed_at"),
                            "format":val.get("format","UNKNOWN"),"parsed_entries":val.get("observed_entries"),
                            "accepted_entries":len(accepted),"coverage":"OBSERVED_PARTIAL_OFFICIAL_SOURCE" if accepted else "UNKNOWN_OR_NO_PARSEABLE_ENTRIES"})
    now=client.clock()
    if day(now).isoformat()!=client.capture_day:raise ValueError("UTC_DAY_CHANGED_NO_SNAPSHOT")
    categories=category_rows(reg,category_response,now)
    p=context.get("prices_by_day",{}).get(client.capture_day,{});btc=p.get("bitcoin")
    category_history(con,categories,btc,client.capture_day)
    projects=project_returns(reg,context,client.capture_day)
    # clusters preserve multiple source links; no fabricated social mention counts
    clusters=collections.defaultdict(list)
    for item in stories:clusters[item["story_id"]].append(item)
    highlights=[]
    for sid,items in clusters.items():
        ordered=sorted(items,key=lambda x:(x["published"]["timestamp"] or -1,x["source_observed_at"]),reverse=True)
        newest=ordered[0]
        highlights.append({"story_id":sid,"headline":newest["headline"],"url":newest["url"],"source_ids":sorted({x["source_id"] for x in items}),
                           "source_links":sorted({x["url"] for x in items}),"publication_age":newest["publication_age"],
                           "new_story":any(x["new_story"] for x in items),"new_revision":any(x["new_revision"] for x in items),
                           "partner_claim":newest["partner_claim"],"topic_tags":newest["topic_tags"]})
    highlights.sort(key=lambda x:(x["publication_age"]["age_hours"] is None,x["publication_age"]["age_hours"] or 0,x["story_id"]))
    recent=[x for x in highlights if x["publication_age"]["status"]=="RECENT_48H"]
    rankings=[{"id":r["id"],"theme":r["theme"],"provider_market_cap_change_24h_pct":r["provider_market_cap_change_24h_pct"],"turnover_vol_to_cap_pct":r["turnover_vol_to_cap_pct"]}
              for r in categories if r["status"]=="OBSERVED_CAP_VOLUME_PROXY" and r["provider_market_cap_change_24h_pct"] is not None]
    rankings.sort(key=lambda x:-x["provider_market_cap_change_24h_pct"])
    return {"version":VERSION,"utc_day":client.capture_day,"observed_at":now,"started_at":client.start,"registry_version":reg["version"],
            "registry_digest":digest(reg),"registry_checked_on":reg["checked_on"],"registry_stale":(day(now)-dt.date.fromisoformat(reg["checked_on"])).days>30,
            "context":{k:v for k,v in context.items() if k!="prices_by_day"},"btc_anchor":btc,
            "sources":all_sources,"story_observations":stories,"deduplicated_headlines":highlights,"recent_48h_headlines":recent,
            "coverage":{"sources_total":len(all_sources),"sources_with_parseable_items":sum(x["accepted_entries"]>0 for x in all_sources),
                        "dedup_story_count":len(highlights),"recent_48h_precise_count":len(recent),"categories_verified":sum(r["status"]=="OBSERVED_CAP_VOLUME_PROXY" for r in categories),
                        "categories_registry_total":len(categories),"mapped_project_count":sum(bool(x["themes"]) for x in projects)},
            "api_requests_this_run":client.used,"api_status_counts":dict(client.statuses),"category_source":{"status":category_response.get("status"),"reason":category_response.get("reason"),"observed_at":category_response.get("observed_at"),"provider_category_count":(category_response.get("value") or {}).get("provider_category_count")},"categories":categories,
            "category_proxies_ranked_24h":rankings,"project_relative_price":projects,
            "social":{"x":{"status":"UNKNOWN_PAID_OR_LIMITED_NOT_USED","mentions":None},"telegram":{"status":"UNKNOWN_NO_AUTHORIZED_BULK_FEED_USED","mentions":None},
                      "coordinated_pump":None,"artificial_promotion":None,"overall_social_score":None},
            "full_score":None,"capital_flow_claim":None,"note":"Category cap/turnover proxies, overlapping categories never sum; not net money inflows. BTC anchor prior Stage2 observed USD quote/time, not same-minute sector observation. Public primary headlines partial, not complete social coverage. No trading signal."}
def preserve(con,snap):
    sid=digest(snap)
    existing=con.execute("SELECT digest FROM snapshots WHERE day=? AND version=?",(snap["utc_day"],snap["version"])).fetchone()
    if existing:
        if existing[0]==sid:return sid
        raise ValueError("immutable same-day snapshot conflict")
    with con:con.execute("INSERT INTO snapshots VALUES(?,?,?,?,?)",(snap["utc_day"],snap["version"],sid,snap["observed_at"],canonical(snap)))
    return sid
def status_report(con,clock=time.time):
    row=con.execute("SELECT day,digest,payload FROM snapshots ORDER BY observed_at DESC LIMIT 1").fetchone()
    if row is None:return {"status":"NO_STAGE6_SNAPSHOT"}
    d,sid,p=row;s=json.loads(p)
    return {"status":"FRESH" if d==day(clock()).isoformat() else "STALE_OR_GAP","utc_day":d,"digest":sid,
            "coverage":s["coverage"],"api_requests_this_run":s["api_requests_this_run"],"api_status_counts":s["api_status_counts"],
            "full_score":s["full_score"],"capital_flow_claim":s["capital_flow_claim"],"social_score":s["social"]["overall_social_score"],"category_source":s.get("category_source")}
def main(argv=None):
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("--out",type=Path,required=True);p.add_argument("--registry",type=Path,default=Path(__file__).with_name("registry.json"))
    p.add_argument("--stage2",type=Path);p.add_argument("--stage3",type=Path);p.add_argument("--stage4",type=Path);p.add_argument("--stage5",type=Path)
    p.add_argument("--status",action="store_true")
    args=p.parse_args(argv);db=args.out/"history.sqlite"
    if args.out.is_symlink() or db.is_symlink():p.error("output symlink refused")
    if args.status:
        if not db.is_file():print(canonical({"status":"NO_STAGE6_SNAPSHOT"}));return
        c=sqlite3.connect(db.resolve().as_uri()+"?mode=ro",uri=True)
        try:print(canonical(status_report(c)))
        finally:c.close()
        return
    bases=[x for x in (args.stage2.parent if args.stage2 else None,args.stage3,args.stage4,args.stage5) if x]
    if any(args.out.resolve().is_relative_to(x.resolve()) for x in bases):p.error("separate output required")
    reg=read_registry(args.registry);args.out.mkdir(parents=True,exist_ok=True)
    c=sqlite3.connect(db,timeout=5);init(c)
    try:
        today=day(time.time()).isoformat()
        if c.execute("SELECT 1 FROM snapshots WHERE day=? AND version=?",(today,VERSION)).fetchone():
            print("SMALLCAP6_ALREADY_CAPTURED");return
        context=context_read(args.stage2,args.stage3,args.stage4,args.stage5,today)
        client=Client(c,reg);s=capture(c,reg,client,context);sid=preserve(c,s)
        print("SMALLCAP6_CAPTURED",sid,canonical(status_report(c)))
    finally:c.close()
if __name__=="__main__":main()
