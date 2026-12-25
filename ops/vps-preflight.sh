#!/usr/bin/env bash
# CapitalRadar VPS preflight: independent, disposable checked workspace. NO production.
set -Eeuo pipefail
umask 077
PIN='1e76eaea81fe0328b14fa3fc86d36df4d8c8f248'
ORIGIN='https://github.com/CapitalRadar/macro-radar-bot.git'
SAFE_PATH='/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin'
MODE=quick
case "${1:-}" in
  "") ;;
  --scan) MODE=scan ;;
  --self-test) MODE=self-test ;;
  *) echo 'Usage: bash vps-preflight.sh [--scan|--self-test]' >&2; exit 2 ;;
esac
[ "$#" -le 1 ] || exit 2
trap 'rc=$?; echo "PREFLIGHT_STOPPED rc=$rc; no timers or delivery configured" >&2' ERR

clean() {
  env -i PATH="$SAFE_PATH" HOME="$HOME" LANG=C.UTF-8 LC_ALL=C.UTF-8 \
    PYTHONDONTWRITEBYTECODE=1 GIT_CONFIG_NOSYSTEM=1 GIT_CONFIG_GLOBAL=/dev/null \
    GIT_TERMINAL_PROMPT=0 "$@"
}
verify_pin() {
  [[ "$1" == "$PIN" ]] || { echo "PIN_MISMATCH" >&2; return 20; }
}
preview() {
  local py="$1" repo="$2" log="$3"
  (cd "$repo" && clean timeout 300s "$py" -B -u app.py --preview) >"$log" 2>&1
  # The pinned preview entry point only reads public APIs. Credentials are absent.
  if grep -Fq 'Telegram: сообщение отправлено' "$log"; then
    echo 'UNEXPECTED_DELIVERY_MARKER' >&2
    return 40
  fi
}
self_test() {
  local t
  t="$(mktemp -d)"
  trap 'rm -rf -- "${t}"' RETURN
  cat >"$t/app.py" <<'PY'
import os, sys
assert sys.argv[1:] == ["--preview"]
assert not any(k in os.environ for k in ("BOT_TOKEN","CHAT_ID","CREDENTIALS_DIRECTORY","CAPITALRADAR_DELIVERY_ENABLED"))
print("СИНТЕТИЧЕСКИЙ PREVIEW_OK")
PY
  export BOT_TOKEN=synthetic_not_a_secret CHAT_ID=synthetic_not_a_secret CREDENTIALS_DIRECTORY=synthetic CAPITALRADAR_DELIVERY_ENABLED=YES
  verify_pin "$PIN"
  if verify_pin wrong >/dev/null 2>&1; then echo 'self-test pin accepted wrong SHA'; return 1; fi
  preview "$(command -v python3)" "$t" "$t/log"
  grep -Fq 'СИНТЕТИЧЕСКИЙ PREVIEW_OK' "$t/log"
  echo 'OFFLINE_SELF_TEST_OK: pinned SHA guard, --preview only, credentials scrubbed'
}
if [[ "$MODE" == self-test ]]; then
  self_test
  exit 0
fi

for bin in git python3 timeout sha256sum; do
  command -v "$bin" >/dev/null || {
    echo "MISSING_TOOL $bin: owner may install git python3 python3-venv ca-certificates"
    exit 3
  }
done
# No apt, systemctl, sudo, credentials, or service configuration here.
# Each invocation starts a NEW directory; existing deployments and previous previews untouched.
BASE="$(mktemp -d "$HOME/capitalradar-preflight.XXXXXX")"
REPO="$BASE/repo"
VENV="$BASE/venv"
LOG="$BASE/macro_preview.log"
echo "PREFLIGHT_DIR $BASE"
echo 'No Telegram sends, orders, service installation or cutover.'
clean git init -q "$REPO"
clean git -C "$REPO" remote add origin "$ORIGIN"
clean timeout 180s git -C "$REPO" -c credential.helper= fetch -q --depth 1 origin "$PIN"
clean git -C "$REPO" -c core.hooksPath=/dev/null checkout --detach -q FETCH_HEAD
verify_pin "$(clean git -C "$REPO" rev-parse HEAD)"
[[ -z "$(clean git -C "$REPO" status --porcelain --untracked-files=all)" ]] || { echo 'DIRTY_REPO'; exit 21; }
echo "PIN_OK $PIN"

if ! clean python3 -m venv "$VENV"; then
  echo 'VENV_UNAVAILABLE: owner may install python3-venv; nothing enabled' >&2
  exit 4
fi
PY="$VENV/bin/python"
# Exact upstream dependency file is not version-pinned; use canonical PyPI and keep the resolved versions.
clean timeout 300s "$PY" -m pip --isolated install --disable-pip-version-check --no-input \
  --index-url https://pypi.org/simple --timeout 30 --retries 1 -r "$REPO/requirements.txt"
clean "$PY" -m pip --isolated check
clean "$PY" -m pip --isolated freeze > "$BASE/resolved_requirements.txt"
echo 'DEPS_OK'

(cd "$REPO" && clean "$PY" -B -m unittest -v test_market_news)
echo 'MACRO_UNIT_TESTS_OK'
(cd "$REPO" && clean timeout 30s "$PY" -B -u research/paper_lifecycle.py)
echo 'PAPER_LIFECYCLE_TEST_OK'
preview "$PY" "$REPO" "$LOG"
grep -Fq 'Крипто Макро Радар' "$LOG"
echo 'MACRO_PREVIEW_GENERATED (not delivered)'
# Print only market availability from the saved public report; no credential reads.
if grep -Fq 'BTC/USDT: данные недоступны' "$LOG" || grep -Fq 'ETH/USDT: данные недоступны' "$LOG"; then
  echo 'MARKET_DATA_DEGRADED: BTC or ETH quote unavailable'
else
  if grep -Fq 'BTC/USDT:' "$LOG" && grep -Fq 'ETH/USDT:' "$LOG"; then
    echo 'BTC_ETH_QUOTES_PRESENT_IN_PREVIEW (verify source timestamp)'
    grep -E '^BTC/USDT:|^ETH/USDT:' "$LOG"
  else
    echo 'MARKET_DATA_UNCONFIRMED: quote lines absent'
  fi
fi
echo "MACRO_LOG $LOG"

if [[ "$MODE" == scan ]]; then
  mkdir "$BASE/scan"
  SL="$BASE/scan.log"
  (cd "$BASE/scan" && clean timeout 660s "$PY" -B -u "$REPO/research/screener_v2.py") >"$SL" 2>&1
  if grep -Fq 'SCAN_WINDOW_ENDED' "$SL"; then
    echo "SCAN_WINDOW_ENDED: original experiment end preserved"
  else
    grep -E '^SCAN_OK ' "$SL"
    clean "$PY" -B - "$BASE/scan/research-output/snapshot.json" <<'PY'
import json,sys
from datetime import datetime,timezone
with open(sys.argv[1],encoding="utf-8") as f: s=json.load(f)
assert isinstance(s["as_of"],int) and isinstance(s["screen"],dict)
print("SNAPSHOT_VALID",datetime.fromtimestamp(s["as_of"]/1000,timezone.utc).isoformat(),"assets",len(s["screen"]))
PY
  fi
  echo "SCAN_LOG $SL"
else
  echo 'SCAN_NOT_REQUESTED (optional --scan repeats this preparation in a new directory)'
fi
echo 'PREFLIGHT_DONE: nothing enabled, NO live delivery, NO production cutover'
