#!/bin/bash
set -euo pipefail
umask 077
D=/opt/capitalradar/movement-shadow
P=/opt/capitalradar/venv/bin/python
[[ "$EUID" == 0 && -d "$D" && ! -L "$D" && "$(stat -c '%u:%g %a' "$D")" == '0:0 755' ]]
systemctl is-active --quiet capitalradar-movement-shadow.timer
stage=$(mktemp -d /tmp/cr-concise.XXXXXX)
trap 'rm -rf -- "$stage"' EXIT
export STAGE="$stage" TARGET="$D"
"$P" -B - <<'PYS'
import os,base64,gzip,json,hashlib,shutil
from pathlib import Path
stage=Path(os.environ['STAGE']);target=Path(os.environ['TARGET'])
raw=base64.b64decode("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")
assert hashlib.sha256(raw).hexdigest()=="b4a3bfae7b2fce98f6a89aa1a085e4a2160c91c4101eeba66dd401abd08ac81d"
x=json.loads(gzip.decompress(raw)); digest=lambda p:hashlib.sha256(p.read_bytes()).hexdigest()
for n,v in x['old'].items():
    p=target/n
    assert p.is_file() and not p.is_symlink() and p.stat().st_uid==0 and p.stat().st_mode&0o777==0o644 and p.stat().st_nlink==1 and digest(p)==v,n
    (stage/n).write_text(x['data'][n]);assert digest(stage/n)==x['new'][n],n
for n in ('market_data.py','movement_engine.py','movement_context_core.py','movement_context_registry.json','flow_context.py','credential_metadata.py'):
    p=target/n
    if p.exists():
        assert p.is_file() and not p.is_symlink(),n
        shutil.copyfile(p,stage/n)
(stage/'manifest.json').write_text(json.dumps({'old':x['old'],'new':x['new']}))
PYS
(cd "$stage"; "$P" -B - <<'PYS'
import dataclasses,sqlite3
from movement_delivery import render_batch,deliver,init_live,open_live,prior_notice_context
from movement_explain import build_extras
from movement_engine import evaluate
from market_data import Candle,MIN15,HOUR
from pathlib import Path
from tempfile import TemporaryDirectory
t=1798707600000
def series(n,step,p):
    end=t//step*step
    return [Candle(end-(n-i)*step,end-(n-i-1)*step,p,p*1.01,p*.99,p,1000,620) for i in range(n)]
m={s:{'15m':series(160,MIN15,p),'1H':series(180,HOUR,p),'4H':series(100,4*HOUR,p)} for s,p in [('ZECUSDT',1000),('BTCUSDT',50000),('ETHUSDT',1600)]}
e=evaluate('ZECUSDT',m,t,None);assert e is not None
e=dataclasses.replace(e,trigger=True,trigger_reason='volume_price',direction='UP',move=.02,rv=3.0)
obs=[(e,'INITIAL_UP','')];x=build_extras(m,obs,t,1798708060000)
msg=render_batch(t,obs,3,extras=x).text
assert 'Сильный объём' in msg and 'Часовой спрос' in msg and 'предложение, не решение' in msg and 'Не сигнал входа' in msg and '🟢' not in msg
assert build_extras(m,obs,t,t+21*60000)=={}
assert render_batch(t,obs,3,extras={'ZECUSDT':['я'*5000]})==render_batch(t,obs,3)
with TemporaryDirectory() as d:
    p=Path(d)/'db';init_live(p,t-1);l=open_live(p,t-1);_,o=l.process(t,[e]);sent=[]
    def sender(b,*_):sent.append(b);return 'SENT',1
    assert o
    kw=dict(authenticate=lambda:('mock','1'),sender=sender,extras=x)
    assert deliver(l,t,o,t-1,**kw)=='SENT'
    assert deliver(l,t,o,t-1,**kw)=='DUPLICATE'
    assert len(sent)==1 and 'Часовой спрос' in sent[0].text
    l.close()
print('CONCISE_SMOKE_OK_NO_SEND')
PYS
)
if [[ "${1:-}" != --apply ]];then echo CONCISE_VERIFIED_NOT_INSTALLED; exit 0; fi
[[ -f /var/lib/capitalradar/resource.lock && ! -L /var/lib/capitalradar/resource.lock ]]
exec 9<>/var/lib/capitalradar/resource.lock
flock -n 9 || { echo RESOURCE_BUSY_RETRY_LATER; exit 5; }
"$P" -B - <<'PYS'
from datetime import datetime
from zoneinfo import ZoneInfo
n=datetime.now(ZoneInfo('Asia/Yekaterinburg'))
assert not 2<=n.minute%15<=6 and not(n.hour==21 and 15<=n.minute<=20)
PYS
[[ "$(systemctl show capitalradar-movement-shadow.service -p ActiveState --value)" == inactive ]]
"$P" -B - <<'PYS'
import os,json,hashlib,subprocess,tempfile
from pathlib import Path
target=Path(os.environ['TARGET']);stage=Path(os.environ['STAGE'])
x=json.loads((stage/'manifest.json').read_text());digest=lambda p:hashlib.sha256(p.read_bytes()).hexdigest()
names=list(x['old']);back={n:target/(n+'.before-concise-20270101') for n in names}
for n,v in x['old'].items():
    p=target/n;assert p.is_file() and not p.is_symlink() and digest(p)==v,n
for p in back.values():assert not p.exists() and not p.is_symlink()
for n,b in back.items():
    fd=os.open(b,os.O_WRONLY|os.O_CREAT|os.O_EXCL,0o600)
    with os.fdopen(fd,'wb') as f:f.write((target/n).read_bytes());f.flush();os.fsync(f.fileno())
def replace(src,dest):
    fd,path=tempfile.mkstemp(prefix='.concise.',dir=target)
    try:
        with os.fdopen(fd,'wb') as f:f.write(src.read_bytes());f.flush();os.fsync(f.fileno())
        os.chmod(path,0o644);os.replace(path,dest)
    finally:
        if os.path.exists(path):os.unlink(path)
changed=[]
try:
    for n in names:
        replace(stage/n,target/n);changed.append(n);assert digest(target/n)==x['new'][n],n
    subprocess.run(['runuser','-u','capitalradar','--','env','-i','PATH=/usr/bin:/bin','LANG=C.UTF-8','PYTHONDONTWRITEBYTECODE=1','/opt/capitalradar/venv/bin/python','-B','-c','import sys;sys.path.insert(0,"/opt/capitalradar/movement-shadow");import movement_delivery,movement_runner,movement_explain;assert len(movement_explain.registry_at()["sectors"])==10'],check=True)
except BaseException:
    for n in reversed(changed):replace(back[n],target/n)
    print('CONCISE_ROLLED_BACK');raise
print('CONCISE_INSTALLED_TIMER_AND_LEDGER_UNCHANGED')
PYS
systemctl is-active capitalradar-movement-shadow.timer
sha256sum "$D"/movement_delivery.py "$D"/movement_explain.py
