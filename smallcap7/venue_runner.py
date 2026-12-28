"""Separate bounded Gate/OKX shadow observations; never merges venue history into Stage2."""
from __future__ import annotations
import argparse,collections,datetime as dt,hashlib,json,sqlite3,time,urllib.error,urllib.parse
from pathlib import Path
from . import exchanges as ex
UTC=dt.timezone.utc
VERSION="smallcap7-venue-shadow/0.1"
def canonical(x):return json.dumps(x,ensure_ascii=False,sort_keys=True,separators=(",",":"),allow_nan=False)
def digest(x):return hashlib.sha256(canonical(x).encode()).hexdigest()
def day(t):return dt.datetime.fromtimestamp(t,UTC).date().isoformat()
def init(c):
    c.executescript("""
    CREATE TABLE IF NOT EXISTS snapshots(day TEXT NOT NULL,version TEXT NOT NULL,digest TEXT NOT NULL UNIQUE,
       observed_at REAL NOT NULL,payload TEXT NOT NULL,PRIMARY KEY(day,version));
    CREATE TABLE IF NOT EXISTS requests(day TEXT NOT NULL,provider TEXT NOT NULL,observed_at REAL NOT NULL,url TEXT NOT NULL,status TEXT NOT NULL);
    CREATE INDEX IF NOT EXISTS venue_budget ON requests(day,provider);
    CREATE TABLE IF NOT EXISTS blocked(day TEXT NOT NULL,provider TEXT NOT NULL,reason TEXT NOT NULL,PRIMARY KEY(day,provider));
    """)
class BudgetFetch:
    def __init__(self,c,fetch=None,clock=time.time,deadline_seconds=420,sleep=time.sleep):
        self.c=c;self.fetch=fetch or ex.public_fetch;self.clock=clock;self.sleep=sleep;self.last_request=None;self.start=clock();self.capture_day=day(self.start)
        self.deadline=self.start+deadline_seconds;self.used=collections.Counter()
    def __call__(self,url):
        provider=urllib.parse.urlsplit(url).hostname
        if provider not in ("api.gateio.ws","www.okx.com"):raise ValueError("provider denied")
        now=self.clock()
        if self.last_request is not None and 0<=now-self.last_request<.35:
            self.sleep(.35-(now-self.last_request));now=self.clock()
        if day(now)!=self.capture_day or now>=self.deadline:raise ValueError("VENUE_DEADLINE_OR_DAY_CHANGED")
        if self.c.execute("SELECT 1 FROM blocked WHERE day=? AND provider=?",(self.capture_day,provider)).fetchone():
            raise ValueError("VENUE_BACKOFF")
        total=self.c.execute("SELECT COUNT(*) FROM requests WHERE day=?",(self.capture_day,)).fetchone()[0]
        if total>=51:raise ValueError("VENUE_DAILY_BUDGET")
        # No credentials. Request attempts reserved before public read.
        with self.c:self.c.execute("INSERT INTO requests VALUES(?,?,?,?,'ATTEMPT')",(self.capture_day,provider,now,url))
        self.used[provider]+=1;self.last_request=now
        try:
            v,observed=self.fetch(url)
            with self.c:self.c.execute("UPDATE requests SET status='OK' WHERE day=? AND observed_at=? AND url=?",(self.capture_day,now,url))
            return v,observed
        except urllib.error.HTTPError as e:
            with self.c:
                self.c.execute("UPDATE requests SET status=? WHERE day=? AND observed_at=? AND url=?",(str(e.code),self.capture_day,now,url))
                if e.code in (403,418,429,503):self.c.execute("INSERT OR IGNORE INTO blocked VALUES(?,?,?)",(self.capture_day,provider,"HTTP_"+str(e.code)))
            raise
        except Exception:
            with self.c:self.c.execute("UPDATE requests SET status='UNKNOWN' WHERE day=? AND observed_at=? AND url=?",(self.capture_day,now,url))
            raise
def stage2_id(db,today):
    if not db or not db.is_file() or db.is_symlink():return None
    try:
        c=sqlite3.connect(db.resolve().as_uri()+"?mode=ro",uri=True,timeout=5)
        try:
            c.execute("PRAGMA query_only=ON")
            r=c.execute("SELECT scan_id FROM scans WHERE utc_date=? AND version=? ORDER BY observed_at DESC LIMIT 1",(today,"smallcap-history-shadow/0.1")).fetchone()
            return r[0] if r else None
        finally:c.close()
    except (sqlite3.Error,OSError):return None
def capture(c,runner,stage2_scan_id=None):
    asof=dt.datetime.fromtimestamp(runner.start,UTC)
    results=ex.collect(as_of=asof,fetch=runner)
    end=runner.clock()
    if day(end)!=runner.capture_day:raise ValueError("UTC_DAY_CHANGED_NO_VENUE_SNAPSHOT")
    return {"version":VERSION,"utc_day":runner.capture_day,"observed_at":end,"started_at":runner.start,
            "stage2_scan_id":stage2_scan_id,"actual_http_requests":sum(runner.used.values()),"actual_by_provider":dict(runner.used),"results":results,
            "note":"Separate Gate/OKX pair observations only. No Binance splice, no orders or recommendations."}
def preserve(c,s):
    sid=digest(s);old=c.execute("SELECT digest FROM snapshots WHERE day=? AND version=?",(s["utc_day"],VERSION)).fetchone()
    if old:
        if old[0]==sid:return sid
        raise ValueError("immutable same-day venue conflict")
    with c:c.execute("INSERT INTO snapshots VALUES(?,?,?,?,?)",(s["utc_day"],VERSION,sid,s["observed_at"],canonical(s)))
    return sid
def status(c,clock=time.time):
    row=c.execute("SELECT day,digest,payload FROM snapshots ORDER BY observed_at DESC LIMIT 1").fetchone()
    if row is None:return {"status":"NO_VENUE_SNAPSHOT"}
    d,sid,p=row;s=json.loads(p);obs=s["results"]["observations"]
    return {"status":"FRESH" if day(clock())==d else "STALE_OR_GAP","utc_day":d,"digest":sid,
            "stage2_scan_id":s["stage2_scan_id"],"http_requests":s["actual_http_requests"],"observations":len(obs),
            "identity_verified":sum(x.get("identity",{}).get("status")=="VERIFIED_CONTRACT_MATCH" for x in obs),
            "eligible_for_same_exchange_research":sum(bool(x.get("identity_eligible_for_same_exchange_research")) for x in obs),
            "history180_complete":sum(bool((x.get("history") or {}).get("coverage",{}).get("180")) for x in obs)}
def main(argv=None):
    p=argparse.ArgumentParser(description=__doc__);p.add_argument("--out",type=Path,required=True);p.add_argument("--stage2",type=Path);p.add_argument("--status",action="store_true");args=p.parse_args(argv)
    db=args.out/"exchanges.sqlite"
    if args.out.is_symlink() or db.is_symlink():p.error("output symlink refused")
    if args.status:
        if not db.is_file():print(canonical({"status":"NO_VENUE_SNAPSHOT"}));return
        c=sqlite3.connect(db.resolve().as_uri()+"?mode=ro",uri=True)
        try:print(canonical(status(c)))
        finally:c.close()
        return
    if args.stage2 and args.out.resolve().is_relative_to(args.stage2.parent.resolve()):p.error("separate output required")
    args.out.mkdir(parents=True,exist_ok=True);c=sqlite3.connect(db,timeout=5);init(c)
    try:
        today=day(time.time())
        if c.execute("SELECT 1 FROM snapshots WHERE day=? AND version=?",(today,VERSION)).fetchone():
            print("SMALLCAP7_VENUE_ALREADY_CAPTURED");return
        runner=BudgetFetch(c);s=capture(c,runner,stage2_id(args.stage2,today));sid=preserve(c,s)
        print("SMALLCAP7_VENUE_CAPTURED",sid,canonical(status(c)))
    finally:c.close()
if __name__=="__main__":main()
