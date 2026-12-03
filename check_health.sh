#!/usr/bin/env bash
# WeatherWall stack health check: service, timers, HTTP, journald warnings, and MySQL freshness.
# Usage: ./check_health.sh ["24 hours ago"]

set -u

SCRIPT_DIR="$(cd "$(dirname "$(readlink -f "$0")")" && pwd)"
SINCE="${1:-24 hours ago}"
PYTHON_BIN="$SCRIPT_DIR/venv/bin/python3"
if [[ ! -x "$PYTHON_BIN" ]]; then
  PYTHON_BIN="$(command -v python3)"
fi

MAIN_SERVICE="weatherwall.service"
TIMERS=(
  "goodwe-poller.timer"
  "weatherwall-hk1000.timer"
  "weatherwall-hk1000-watchdog.timer"
)
ALL_UNITS=(
  "weatherwall"
  "goodwe-poller"
  "weatherwall-hk1000"
  "weatherwall-hk1000-watchdog"
)

# Color helpers (disabled automatically when piped)
if [[ -t 1 ]]; then
  GREEN=$'\033[0;32m'
  YELLOW=$'\033[0;33m'
  RED=$'\033[0;31m'
  BOLD=$'\033[1m'
  RESET=$'\033[0m'
else
  GREEN=""; YELLOW=""; RED=""; BOLD=""; RESET=""
fi

ISSUES=0
ok()   { printf "  %s[OK]%s   %s\n" "$GREEN" "$RESET" "$1"; }
warn() { printf "  %s[WARN]%s %s\n" "$YELLOW" "$RESET" "$1"; ISSUES=$((ISSUES + 1)); }
fail() { printf "  %s[FAIL]%s %s\n" "$RED" "$RESET" "$1"; ISSUES=$((ISSUES + 1)); }

printf "%s=== WeatherWall Health Check (%s) ===%s\n\n" "$BOLD" "$(date '+%Y-%m-%d %H:%M:%S %Z')" "$RESET"

# 1. Main FastAPI Service & Local HTTP Check
printf "%s1. Web Service & HTTP%s\n" "$BOLD" "$RESET"
if systemctl is-active --quiet "$MAIN_SERVICE"; then
  PID="$(systemctl show "$MAIN_SERVICE" -p MainPID --value)"
  STARTED="$(systemctl show "$MAIN_SERVICE" -p ActiveEnterTimestamp --value)"
  ok "$MAIN_SERVICE is active (PID $PID, since $STARTED)"
else
  STATE="$(systemctl is-active "$MAIN_SERVICE" 2>/dev/null || true)"
  fail "$MAIN_SERVICE is $STATE"
fi

HTTP_CODE="$(curl -s -o /dev/null -w '%{http_code}' --max-time 5 http://127.0.0.1:8050/ || echo "000")"
if [[ "$HTTP_CODE" == "200" ]]; then
  ok "Local HTTP GET http://127.0.0.1:8050/ returned 200"
else
  fail "Local HTTP GET http://127.0.0.1:8050/ returned $HTTP_CODE"
fi
echo

# 2. Poller & Watchdog Timers
printf "%s2. Poller & Watchdog Timers%s\n" "$BOLD" "$RESET"
for t in "${TIMERS[@]}"; do
  svc="${t%.timer}.service"
  if systemctl is-active --quiet "$t"; then
    if systemctl is-failed --quiet "$svc"; then
      fail "$t active, but last run of $svc FAILED"
    else
      ok "$t active ($svc clean)"
    fi
  else
    fail "$t is NOT active"
  fi
done
echo
systemctl list-timers --all "${TIMERS[@]}" --no-pager
echo

# 3. Recent Warnings & Errors (journalctl)
printf "%s3. Warnings & Errors (since: %s)%s\n" "$BOLD" "$SINCE" "$RESET"
JOURNAL_ARGS=()
for u in "${ALL_UNITS[@]}"; do
  JOURNAL_ARGS+=(-u "$u")
done

if LOG_OUT="$(journalctl "${JOURNAL_ARGS[@]}" --since "$SINCE" -p warning..emerg --no-pager --quiet 2>&1)"; then
  if [[ -z "$LOG_OUT" ]]; then
    ok "No warnings or errors across WeatherWall units"
  else
    LINE_COUNT="$(printf '%s\n' "$LOG_OUT" | wc -l)"
    warn "$LINE_COUNT warning/error log line(s) found:"
    printf '%s\n' "$LOG_OUT" | tail -n 25
  fi
else
  warn "Could not read journald logs (try running with sudo): $LOG_OUT"
fi
echo

# 4. MySQL Telemetry Freshness
printf "%s4. MySQL Table Freshness%s\n" "$BOLD" "$RESET"
cd "$SCRIPT_DIR"
if ! "$PYTHON_BIN" - <<'PY'
import sys
import time
from datetime import datetime
from energy_metrics import BRISBANE_TZ
from poll_hk1000 import connect_db

# (table_name, max_acceptable_age_minutes)
CHECKS = [
    ("meter_archive", 3.0),
    ("solar_archive", 10.0),
]

now = time.time()
stale = 0
conn = connect_db()
cur = conn.cursor()
try:
    for tbl, max_age in CHECKS:
        cur.execute(f"SELECT MAX(dateTime), COUNT(*) FROM {tbl}")
        ts, cnt = cur.fetchone()
        if not ts:
            print(f"  [FAIL] {tbl:14s} | no rows found")
            stale += 1
            continue
        age_min = (now - ts) / 60.0
        dt = datetime.fromtimestamp(ts, BRISBANE_TZ).strftime("%Y-%m-%d %H:%M:%S")
        if age_min <= max_age:
            print(f"  [OK]   {tbl:14s} | latest: {dt} ({age_min:4.1f} min ago) | rows: {cnt}")
        else:
            print(f"  [FAIL] {tbl:14s} | STALE: {dt} ({age_min:4.1f} min ago > {max_age:.0f}m) | rows: {cnt}")
            stale += 1
finally:
    cur.close()
    conn.close()

sys.exit(1 if stale else 0)
PY
then
  ISSUES=$((ISSUES + 1))
fi
echo

# Summary
if [[ "$ISSUES" -eq 0 ]]; then
  printf "%sRESULT: ALL CHECKS PASSED%s\n" "$GREEN$BOLD" "$RESET"
  exit 0
else
  printf "%sRESULT: %d ISSUE(S) DETECTED%s\n" "$RED$BOLD" "$ISSUES" "$RESET"
  exit 1
fi