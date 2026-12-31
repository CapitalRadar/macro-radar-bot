#!/bin/bash
set -euo pipefail
umask 077
D=/opt/capitalradar/movement-shadow
P=/opt/capitalradar/venv/bin/python
F=(movement_runner.py movement_delivery.py)
N=(movement_explain.py movement_context_core.py movement_context_registry.json)
[[ "$EUID" == 0 && -d "$D" && ! -L "$D" && "$(stat -c '%u:%g %a' "$D")" == '0:0 755' ]]
systemctl is-active --quiet capitalradar-movement-shadow.timer
stage=$(mktemp -d /tmp/cr-context-stage.XXXXXX)
trap 'rm -rf -- "$stage"' EXIT
export STAGE="$stage" TARGET="$D"
"$P" -B - <<'PY'
from pathlib import Path
import os,json,gzip,base64,hashlib,subprocess
stage=Path(os.environ['STAGE']);target=Path(os.environ['TARGET'])
payload=base64.b64decode("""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""")
assert hashlib.sha256(payload).hexdigest()=='512deb2c888f2b03ea05a75abc20dd7e32c78a02b71f776a5df43c85d448af37'
x=json.loads(gzip.decompress(payload))
def digest(path): return hashlib.sha256(path.read_bytes()).hexdigest()
for n,expected in x['old'].items():
    f=target/n
    assert f.is_file() and not f.is_symlink() and f.stat().st_uid==0 and f.stat().st_mode&0o777==0o644 and f.stat().st_nlink==1 and digest(f)==expected,n
    (stage/n).write_bytes(f.read_bytes())
for n,txt in x['data'].items(): 
    f=target/n
    assert not f.exists() and not f.is_symlink(),n
    (stage/n).write_text(txt,encoding='utf-8')
(stage/'change.patch').write_text(x['patch'])
subprocess.run(['patch','--batch','--forward','-p0','-i','change.patch'],cwd=stage,check=True)
for n,expected in x['new'].items():assert digest(stage/n)==expected,n
(stage/'manifest.json').write_text(json.dumps({'old':x['old'],'new':x['new']}))
PY
(cd "$stage"; "$P" -B - <<'PY'
import sqlite3,types,dataclasses
from movement_delivery import render_batch,deliver,init_live,open_live,prior_notice_context
from movement_explain import build_extras,registry_at
from movement_engine import Evidence, evaluate
from market_data import Candle,MIN15,HOUR
from pathlib import Path
from unittest.mock import patch
from tempfile import TemporaryDirectory
t=1798707600000
# Synthetic contiguous spot candles, checked timestamp and flow.
def series(n,step,p):
    end=t//step*step
    return [Candle(end-(n-i)*step,end-(n-i-1)*step,p,p*1.01,p*.99,p,1000,620) for i in range(n)]
m={s:{'15m':series(160,MIN15,p),'1H':series(180,HOUR,p),'4H':series(100,4*HOUR,p)} for s,p in [('ZECUSDT',1000),('BTCUSDT',50000),('ETHUSDT',1600)]}
e=evaluate('ZECUSDT',m,t,None)
# This smoke renders a hypothetical fixture only; real signal logic unchanged.
assert e is not None
e=dataclasses.replace(e,trigger=True,trigger_reason='volume_price',direction='UP',move=.02,rv=3.0)
obs=[(e,'INITIAL_UP','')]
x=build_extras(m,obs,t,1798708060000)
text=render_batch(t,obs,3,extras=x).text
assert 'приватные платежи' in text and 'агр. покупки 62%' in text and 'предложение, не решение' in text and 'Макро:' in text and 'не вход' in text
assert build_extras(m,obs,t,t+21*60000)=={}
assert render_batch(t,obs,3,extras={'ZECUSDT':['я'*5000]})==render_batch(t,obs,3)
with TemporaryDirectory() as d:
    p=Path(d)/'db';init_live(p,t-1);l=open_live(p,t-1);_,o=l.process(t,[e]);sent=[]
    def sender(b,*_):sent.append(b);return 'SENT',1
    assert o
    kwargs=dict(authenticate=lambda:('mock','1'),sender=sender,extras=x)
    assert deliver(l,t,o,t-1,**kwargs)=='SENT'
    assert deliver(l,t,o,t-1,**kwargs)=='DUPLICATE'
    assert len(sent)==1 and 'приватные платежи' in sent[0].text
    l.close()
print('CONTEXT_SMOKE_OK_NO_SEND')
PY
)
if [[ "${1:-}" != --apply ]];then echo CONTEXT_VERIFIED_NOT_INSTALLED; exit 0; fi
[[ -f /var/lib/capitalradar/resource.lock && ! -L /var/lib/capitalradar/resource.lock ]]
exec 9<>/var/lib/capitalradar/resource.lock
flock -n 9 || { echo RESOURCE_BUSY_RETRY_LATER; exit 5; }
"$P" -B - <<'PY'
from datetime import datetime
from zoneinfo import ZoneInfo
n=datetime.now(ZoneInfo('Asia/Yekaterinburg'))
assert not 2<=n.minute%15<=6 and not(n.hour==21 and 15<=n.minute<=20)
PY
[[ "$(systemctl show capitalradar-movement-shadow.service -p ActiveState --value)" == inactive ]]
"$P" -B - <<'PY'
import os,json,hashlib,subprocess,tempfile
from pathlib import Path
target=Path(os.environ['TARGET']);stage=Path(os.environ['STAGE'])
x=json.loads((stage/'manifest.json').read_text())
digest=lambda p:hashlib.sha256(p.read_bytes()).hexdigest()
F=['movement_runner.py','movement_delivery.py']
N=['movement_explain.py','movement_context_core.py','movement_context_registry.json']
back={n:target/(n+'.before-context-20261231') for n in F}
for n,v in x['old'].items():
    f=target/n;assert f.is_file() and not f.is_symlink() and digest(f)==v,n
for f in [*(target/n for n in N),*back.values()]:assert not f.exists() and not f.is_symlink(),str(f)
for n,b in back.items():
    fd=os.open(b,os.O_WRONLY|os.O_CREAT|os.O_EXCL,0o600)
    with os.fdopen(fd,'wb') as f:f.write((target/n).read_bytes())
def replace(src,dest,mode):
    fd,tmp=tempfile.mkstemp(prefix='.context.',dir=target)
    try:
        with os.fdopen(fd,'wb') as f:f.write(src.read_bytes());f.flush();os.fsync(f.fileno())
        os.chmod(tmp,mode);os.replace(tmp,dest)
    finally:
        if os.path.exists(tmp):os.unlink(tmp)
changed=[]
try:
    for n in N+F:
        replace(stage/n,target/n,0o644);changed.append(n)
        assert digest(target/n)==x['new'][n],n
    subprocess.run(['runuser','-u','capitalradar','--','env','-i','PATH=/usr/bin:/bin','LANG=C.UTF-8','PYTHONDONTWRITEBYTECODE=1','/opt/capitalradar/venv/bin/python','-B','-c','import sys;sys.path.insert(0,"/opt/capitalradar/movement-shadow");import movement_delivery,movement_runner,movement_explain;assert len(movement_explain.registry_at()["sectors"])==10'],check=True)
except BaseException:
    for n in reversed(changed):
        if n in F:replace(back[n],target/n,0o644)
        elif digest(target/n)==x['new'][n]:(target/n).unlink()
    print('CONTEXT_ROLLED_BACK');raise
print('CONTEXT_INSTALLED_TIMER_AND_LEDGER_UNCHANGED')
PY
systemctl is-active capitalradar-movement-shadow.timer
sha256sum "$D"/movement_runner.py "$D"/movement_delivery.py "$D"/movement_explain.py "$D"/movement_context_registry.json
