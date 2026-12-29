#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")/.."
SITE=${1:-http://127.0.0.1:8000/}
IMAGE=ledger-server-test
ONLY=${CPUS:+--cpuset-cpus=$CPUS}
LOG=$(mktemp)
WATCH=
clean() {
  [ -z "$WATCH" ] || kill "$WATCH" 2>/dev/null || true
  rm -f "$LOG"
  docker rmi -f "$IMAGE" >/dev/null 2>&1 || true
}
trap clean EXIT
pages() {
  for _ in $(seq "$1"); do
    curl -s -o /dev/null -m 10 -w '%{http_code} %{time_total}\n' "$SITE" || true
    sleep 0.3
  done
}
report() {
  sort -k2 -n "$LOG" | awk -v name="$1" '$1 == 200 {t[++n] = $2} $1 != 200 {bad++} END {
    if (n) printf "%s: usually %.0f ms, slowest %.0f ms, %d opened, %d failed\n", name, t[int((n + 1) / 2)] * 1000, t[n] * 1000, n, bad
    else printf "%s: the site did not answer\n", name}'
}
echo "CPU: $(getconf _NPROCESSORS_ONLN)"
{ free -m 2>/dev/null || true; } | awk 'NR == 2 {print "RAM: " $2 " MB, free for use " $7 " MB"}'
df -h / | awk 'NR == 2 {print "Storage: " $2 ", free " $4}'
echo "Building the test, this can take a minute or two"
docker build -q -t "$IMAGE" . >/dev/null
pages 20 > "$LOG"
report "Site before"
: > "$LOG"
pages 100000 > "$LOG" &
WATCH=$!
RESULT=0
docker run --rm --network none --read-only --tmpfs /tmp --cap-drop ALL --security-opt no-new-privileges:true \
  -m 500m --memory-swap 500m --pids-limit 100 --cpu-shares 102 $ONLY \
  -v "$PWD/server-test/scan.py:/srv/scan.py:ro" "$IMAGE" python scan.py || RESULT=$?
kill "$WATCH" 2>/dev/null || true
wait "$WATCH" 2>/dev/null || true
WATCH=
report "Site during the test"
if [ "$RESULT" != 0 ]; then echo "FAILED: some receipts were not read"
elif ! grep -q '^200' "$LOG" || grep -qv '^200' "$LOG"; then echo "NOT PROVEN: receipts are fine, but the site did not answer every time"
else echo "PASSED"; fi
