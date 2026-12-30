#!/bin/bash
set -euo pipefail
umask 077
D=/opt/capitalradar/movement-shadow
F="$D/movement_delivery.py"
OLD=8f4a17cf516192c26f6122133166b3edc18f880a77ed247f702571731e0bc5a5
NEW=4eb5f56e6bcda4d0aa5b6724982c25b63ffacba4c240bbb4d5799856adac35ff
hash(){ sha256sum "$1" | cut -d' ' -f1; }
[[ "$EUID" == 0 && -d "$D" && ! -L "$D" && "$(stat -c '%u:%g %a' "$D")" == '0:0 755' && -f "$F" && ! -L "$F" && "$(stat -c '%u:%g %a %h' "$F")" == '0:0 644 1' && "$(hash "$F")" == "$OLD" ]]
[[ "$(hash "$D/market_data.py")" == 4a36b60d2db6ac1cf858f2fbaf03a4419954cc5d7ac1a21c0e969f5ea09b187d && "$(hash "$D/movement_engine.py")" == afce325b4bb0b0c66c5746da93e4e52ed26f98a2b42f8e90d1542abc481cd96d && "$(hash "$D/movement_runner.py")" == 49dadc97e30d63ce214595246d89d73bc0714b7fb71d0bfdb43ac9d5e83e9191 && "$(hash "$D/flow_context.py")" == 6f637c48b1edb0755ac74ab17efe38875e0026f7a22cab332130ae597026a101 ]]
systemctl is-active --quiet capitalradar-movement-shadow.timer
[[ $(systemctl --failed --no-legend | wc -l) == 0 ]]
stage=$(mktemp -d /tmp/cr-history-stage.XXXXXX)
trap 'rm -rf -- "$stage"' EXIT
cp "$D"/{market_data,movement_engine,movement_runner,flow_context,movement_delivery}.py "$stage/"
cat > "$stage/change.patch" <<'PATCH'
--- ../event_movement_shadow_2026-12-29/movement_delivery.py	2026-12-28 21:34:54.218555474 +0100
+++ movement_delivery.py	2026-12-30 12:12:09.768398123 +0100
@@ -20,7 +20,47 @@
 class Batch:
     ts:int;symbols:tuple[str,...];text:str
 
-def render_batch(asof,observations,coverage=None):
+def prior_notice_context(db,asof,symbol):
+    """Confirmed previously delivered candle observations only, bounded 72h.
+    This is descriptive context across corrections, never a trade or a continuous trend claim.
+    Values are drawn from existing immutable records; no new DB schema or persistent state.
+    """
+    if symbol not in WATCH or type(asof)!=int or asof%MIN15:return None
+    try:
+        rows=db.execute("""SELECT o.ts,o.phase,o.payload FROM observations o
+            JOIN delivery_claims d ON d.ts=o.ts
+            WHERE o.symbol=? AND o.ts>=? AND o.ts<?
+              AND d.status='SENT' AND d.telegram_message_id>0
+            ORDER BY o.ts""",(symbol,asof-72*60*60*1000,asof)).fetchall()
+    except sqlite3.Error:
+        return None  # optional display only, never blocks normal delivery
+    notices=[]
+    for ts,phase,payload in rows:
+        try:
+            x=json.loads(payload)
+            if x.get('symbol')!=symbol or x.get('ts')!=ts or phase not in PHASE:continue
+            val=float(x['price'])
+            if not math.isfinite(val) or val<=0:continue
+            notices.append((ts,phase,val))
+        except (ValueError,TypeError,KeyError,AttributeError,OverflowError):
+            continue
+    return notices or None
+
+def history_line(e,notices):
+    if not notices:return None
+    ts,_,price=notices[0]
+    elapsed=(e.ts-ts)//60000
+    hours,minutes=divmod(elapsed,60)
+    if hours<0 or elapsed==0:return None
+    line=f'  От первого доставленного наблюдения за 72ч ({localtime(ts)}, {fmt(price)}): {100*(e.price/price-1):+.2f}% за {hours}ч {minutes:02}м.'
+    # Opposite-direction prior alerts are explicit; no claim of uninterrupted rise/fall.
+    if any(('DOWN' in p or p=='REVERSAL_RISK') for _,p,_ in notices) and (e.direction=='UP' or any('UP' in p or p=='RECOVERY' for _,p,_ in notices)):
+        line+=' Были обратные движения.'
+    elif e.direction=='DOWN' and any('UP' in p or p=='RECOVERY' for _,p,_ in notices):
+        line+=' Были обратные движения.'
+    return line
+
+def render_batch(asof,observations,coverage=None,history_db=None):
     if not observations or type(asof)!=int or asof%MIN15:raise ValueError('empty or invalid batch')
     syms=[];lines=[f'📊 Движение · Binance Spot · 15m {localtime(asof)} (Челябинск)']
     if coverage is not None and coverage<len(WATCH):lines.append(f'Покрытие {coverage}/{len(WATCH)}; остальные данные н/д.')
@@ -31,6 +71,9 @@
         if e.level is not None:line+=f' Пересечён уровень {fmt(e.level_price)}.'
         if (e.direction=='UP' and e.buy_share<.5) or (e.direction=='DOWN' and e.buy_share>.5):line+=' Цена/поток расходятся.'
         lines.append(line)
+        if history_db is not None:
+            extra=history_line(e,prior_notice_context(history_db,asof,e.symbol))
+            if extra:lines.append(extra)
     x=observations[0][0].context
     names={'up':'↑','down':'↓','neutral':'≈','unknown':'н/д'}
     def info(s):
@@ -40,7 +83,9 @@
     lines.append('Контекст: '+info('BTCUSDT')+'; '+info('ETHUSDT')+'.')
     lines.append('Факт движения, не вход/не прогноз. Красный = риск снижения; не шорт.')
     text='\n'.join(lines)
-    if len(text.encode('utf-16-le'))//2>4096:raise ValueError('batch too long')
+    if len(text.encode('utf-16-le'))//2>4096:
+        if history_db is not None:return render_batch(asof,observations,coverage,None)
+        raise ValueError('batch too long')
     return Batch(asof,tuple(syms),text)
 
 def cutover():
@@ -119,7 +164,7 @@
     if asof<=cutoff:return 'BEFORE_CUTOVER'
     row=l.db.execute('SELECT status,coverage FROM slots WHERE ts=?',(asof,)).fetchone()
     if not row or row[0] not in ('SHADOW_EVENT','PARTIAL_EVENT'):return 'UNRESERVED_SLOT'
-    try:b=render_batch(asof,obs,row[1])
+    try:b=render_batch(asof,obs,row[1],l.db)
     except ValueError:return 'INVALID_BATCH'
     try:creds=authenticate()
     except Exception:return 'GATE_CLOSED'
PATCH
patch --batch --forward "$stage/movement_delivery.py" "$stage/change.patch"
[[ "$(hash "$stage/movement_delivery.py")" == "$NEW" ]]
(cd "$stage"; /opt/capitalradar/venv/bin/python -B - <<'PY'
import sqlite3,json,math,types
from movement_delivery import prior_notice_context,history_line,render_batch
from movement_engine import Evidence
from market_data import MIN15
from pathlib import Path
from unittest.mock import patch
db=sqlite3.connect(':memory:')
db.executescript('CREATE TABLE observations(symbol,ts,phase,payload,message); CREATE TABLE delivery_claims(ts,status,telegram_message_id);')
t=1798628400000
s='NEARUSDT'
def obs(ts,p,status,mid):
    db.execute('INSERT INTO observations VALUES(?,?,?,?,?)',(s,ts,'CONTINUATION_UP',json.dumps({'symbol':s,'ts':ts,'price':p}),''))
    db.execute('INSERT INTO delivery_claims VALUES(?,?,?)',(ts,status,mid))
obs(t-3*MIN15,1,'UNKNOWN',None);obs(t-2*MIN15,2,'SENT',77);obs(t,999,'SENT',88)
e=types.SimpleNamespace(symbol=s,ts=t,price=2.2,move=.02,range_pct=.04,rv=2,buy_share=.7,direction='UP',level=None,context={})
assert len(prior_notice_context(db,t,s))==1
assert '+10.00%' in history_line(e,prior_notice_context(db,t,s))
assert '+10.00%' in render_batch(t,[(e,'CONTINUATION_UP','')],1,db).text
assert 'От первого' not in render_batch(t,[(e,'CONTINUATION_UP','')],1,None).text
# Actual production ledger: read-only only, no credential or order operations.
live=sqlite3.connect('file:/var/lib/capitalradar-movement-shadow/movement-live.sqlite3?mode=ro',uri=True)
row=live.execute("SELECT max(ts) FROM delivery_claims WHERE status='SENT' AND telegram_message_id>0").fetchone()
assert row and isinstance(row[0],int)
ts=row[0]
rows=live.execute('SELECT symbol,phase,payload,message FROM observations WHERE ts=?',(ts,)).fetchall()
from movement_engine import Evidence
events=[]
for sym,phase,payload,msg in rows:
    fields=json.loads(payload)
    try:e=Evidence(**fields)
    except TypeError:
        fields.pop('phase',None)
        e=Evidence(**fields)
    events.append((e,phase,msg))
assert events
text=render_batch(ts,events,10,live).text
assert text and len(text.encode('utf-16-le'))//2<=4096
print('HISTORY_SMOKE_OK',len(events),'history_rows',text.count('От первого'))
live.close()
PY
)
if [[ "${1:-}" != --apply ]];then echo FORMAT_VERIFIED_NOT_INSTALLED; exit 0; fi
# Do not swap during scheduled movement job. Atomically replace one file only.
[[ -f /var/lib/capitalradar/resource.lock && ! -L /var/lib/capitalradar/resource.lock ]]
exec 9<>/var/lib/capitalradar/resource.lock
flock -n 9 || { echo RESOURCE_BUSY_RETRY_LATER; exit 5; }
/opt/capitalradar/venv/bin/python -B - <<'PY'
from datetime import datetime
from zoneinfo import ZoneInfo
n=datetime.now(ZoneInfo('Asia/Yekaterinburg'))
assert not 2<=n.minute%15<=6 and not(n.hour==21 and 15<=n.minute<=20)
PY
[[ "$(systemctl show capitalradar-movement-shadow.service -p ActiveState --value)" == inactive ]]
[[ "$(hash "$F")" == "$OLD" ]]
backup="$D/movement_delivery.py.before-history-20261230"
[[ ! -e "$backup" && ! -L "$backup" ]]
install -m 0600 -o root -g root "$F" "$backup"
[[ "$(hash "$backup")" == "$OLD" ]]
temp=$(mktemp "$D/.history.XXXXXX")
install -m 0644 -o root -g root "$stage/movement_delivery.py" "$temp"
[[ "$(hash "$temp")" == "$NEW" ]]
mv -T "$temp" "$F"
[[ "$(hash "$F")" == "$NEW" ]]
if ! runuser -u capitalradar -- env -i PATH=/usr/bin:/bin LANG=C.UTF-8 PYTHONDONTWRITEBYTECODE=1 /opt/capitalradar/venv/bin/python -B -c 'import sys;sys.path.insert(0,"/opt/capitalradar/movement-shadow");import movement_delivery,movement_runner;assert hasattr(movement_delivery,"history_line")'; then
  temp=$(mktemp "$D/.history-rollback.XXXXXX"); install -m 0644 -o root -g root "$backup" "$temp"; mv -T "$temp" "$F"; echo FORMAT_ROLLED_BACK; exit 7
fi
echo FORMAT_INSTALLED_TIMER_AND_LEDGER_UNCHANGED
systemctl is-active capitalradar-movement-shadow.timer
sha256sum "$F"
