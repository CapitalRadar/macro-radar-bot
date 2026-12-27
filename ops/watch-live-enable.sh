#!/usr/bin/env bash
# Enable only the separately installed CapitalRadar watch sender after its verified dry run.
set -Eeuo pipefail
[[ $# == 2 && $1 == --enable && $2 =~ ^/[a-zA-Z0-9_/-]+$ && $EUID == 0 ]] || { echo 'usage: --enable /absolute/credential-directory (root; no secret values)'; exit 2; }
creds=$2
unit=capitalradar-watch.service
root=/opt/capitalradar/watch
dir=/etc/systemd/system/$unit.d
file=$dir/live.conf
[[ $(sha256sum "$root/watchlist.py" | cut -d' ' -f1) == d6aa0ff23e4f7986e746adbdf023857ccfa72fbc39ff489ed80bae12a9771c99 ]]
[[ $(sha256sum "$root/watch_runner.py" | cut -d' ' -f1) == 06eeea53225431b17ab45e5affe08c7740c80890e74d8903ba2ab26d3e539782 ]]
[[ $(sha256sum /etc/systemd/system/$unit | cut -d' ' -f1) == 47b9db3e0bd508d137f1a246e1e21c6c3113b9d14e62b0c632f7d94456191ad1 ]]
[[ $(systemctl show "$unit" -p ActiveState --value) == inactive && -z $(systemctl show "$unit" -p DropInPaths --value) ]]
[[ $(systemctl is-enabled capitalradar-watch.timer) == enabled ]]
[[ ! -e "$dir" && ! -L "$dir" ]]
# Files are checked by metadata only: no contents read, copied or printed.
for name in bot_token chat_id; do [[ -f "$creds/$name" && ! -L "$creds/$name" ]]; done
python3 -B - <<'PY'
import sqlite3
from datetime import datetime
from zoneinfo import ZoneInfo
now=datetime.now(ZoneInfo('Asia/Yekaterinburg'))
assert not (now.hour%2 and 4<=now.minute<=22), 'scheduled slot near'
with sqlite3.connect('file:/var/lib/capitalradar-watch/watch.sqlite3?mode=ro', uri=True) as db:
    assert db.execute("select count(*) from watch_jobs where mode='dry-run' and status='DRY_RUN'").fetchone()[0]>=1
    assert db.execute("select count(*) from watch_jobs where mode!='dry-run'").fetchone()[0]==0
PY
umask 022
mkdir -- "$dir"
committed=0
cleanup() { if [[ $committed == 0 ]]; then rm -f -- "$file" "$dir/.live.tmp"; rmdir -- "$dir" || true; systemctl daemon-reload || true; fi; }
trap cleanup EXIT
cutoff=$(date -u +%FT%TZ)
cat > "$dir/.live.tmp" <<END
[Service]
UnsetEnvironment=
UnsetEnvironment=BOT_TOKEN CHAT_ID TELEGRAM_TOKEN
LoadCredential=bot_token:$creds/bot_token
LoadCredential=chat_id:$creds/chat_id
Environment=CAPITALRADAR_WATCH_DELIVERY_ENABLED=YES
Environment=CAPITALRADAR_WATCH_CUTOVER_UTC=$cutoff
ExecStart=
ExecStart=/opt/capitalradar/venv/bin/python -B /opt/capitalradar/watch/watch_runner.py --deliver
END
chmod 0644 "$dir/.live.tmp"
mv -- "$dir/.live.tmp" "$file"
systemd-analyze verify "$unit"
systemctl daemon-reload
[[ $(systemctl show "$unit" -p DropInPaths --value) == "$file" ]]
[[ $(systemctl show "$unit" -p ExecStart --value) == *'watch_runner.py --deliver'* ]]
committed=1
printf 'WATCH_DELIVERY_ENABLED cutoff=%s; no manual send; wait scheduled slot\n' "$cutoff"
systemctl list-timers --all 'capitalradar-*' --no-pager
