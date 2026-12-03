#!/usr/bin/env bash
# WeatherWall & WeeWX stack health check: services, timers, HTTP, journald warnings, MySQL freshness, and disk space.
# Usage: ./check_health.sh ["24 hours ago"]

set -u

SCRIPT_DIR="$(cd "$(dirname "$(readlink -f "$0")")" && pwd)"
SINCE="${1:-24 hours ago}"
DISK_WARN_PCT=80
DISK_FAIL_PCT=90

HTTP_URL="http://127.0.0.1:8050/"
HTTP_MAX_ATTEMPTS="${HTTP_MAX_ATTEMPTS:-8}"
HTTP_RETRY_DELAY="${HTTP_RETRY_DELAY:-1}"

PYTHON_BIN="$SCRIPT_DIR/venv/bin/python3"
if [[ ! -x "$PYTHON_BIN" ]]; then
  PYTHON_BIN="$(command -v python3)"
fi

CORE_SERVICES=(
  "weatherwall.service"
  "weewx.service"
)
TIMERS=(
  "goodwe-poller.timer"
  "weatherwall-hk1000.timer"
  "weatherwall-hk1000-watchdog.timer"
)
ALL_UNITS=(
  "weatherwall"
  "weewx"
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

# 1. Core Services & Local HTTP Check
printf "%s1. Core Services & HTTP%s\n" "$BOLD" "$RESET"
for svc in "${CORE_SERVICES[@]}"; do
  if systemctl is-active --quiet "$svc"; then
    PID="$(systemctl show "$svc" -p MainPID --value)"
    STARTED="$(systemctl show "$svc" -p ActiveEnterTimestamp --value)"
    ok "$svc is active (PID $PID, since $STARTED)"
  else
    STATE="$(systemctl is-active "$svc" 2>/dev/null || true)"
    fail "$svc is $STATE"
  fi
done

HTTP_CODE="000"
ATTEMPTS_USED=0
for ((i = 1; i <= HTTP_MAX_ATTEMPTS; i++)); do
  ATTEMPTS_USED=$i
  HTTP_CODE="$(curl -s -o /dev/null -w '%{http_code}' --max-time 5 "$HTTP_URL" || true)"
  HTTP_CODE="${HTTP_CODE:-000}"

  # Break immediately on success or any real HTTP error response (e.g. 500)
  if [[ "$HTTP_CODE" != "000" ]]; then
    break
  fi

  # Skip remaining retries if the service is stopped or failed
  WW_STATE="$(systemctl is-active weatherwall.service 2>/dev/null || true)"
  if [[ "$WW_STATE" != "active" && "$WW_STATE" != "activating" ]]; then
    break
  fi

  if (( i < HTTP_MAX_ATTEMPTS )); then
    sleep "$HTTP_RETRY_DELAY"
  fi
done

if [[ "$HTTP_CODE" == "200" ]]; then
  if (( ATTEMPTS_USED == 1 )); then
    ok "Local HTTP GET $HTTP_URL returned 200"
  else
    RETRIES=$((ATTEMPTS_USED - 1))
    RETRY_WORD="retries"
    (( RETRIES == 1 )) && RETRY_WORD="retry"
    ok "Local HTTP GET $HTTP_URL returned 200 (after $RETRIES $RETRY_WORD)"
  fi
elif [[ "$HTTP_CODE" == "000" ]]; then
  if (( ATTEMPTS_USED == 1 )); then
    fail "Local HTTP GET $HTTP_URL failed to connect (HTTP 000)"
  else
    fail "Local HTTP GET $HTTP_URL failed to connect (HTTP 000 after $ATTEMPTS_USED attempts)"
  fi
else
  fail "Local HTTP GET $HTTP_URL returned $HTTP_CODE"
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
    ok "No warnings or errors across WeatherWall and WeeWX units"
  else
    LINE_COUNT="$(printf '%s\n' "$LOG_OUT" | wc -l)"
    warn "$LINE_COUNT warning/error log line(s) found:"
    printf '%s\n' "$LOG_OUT" | tail -n 25
  fi
else
  warn "Could not read journald logs (try running with sudo): $LOG_OUT"
fi
echo

# 4. MySQL Telemetry Freshness (WeeWX + Energy + Solar)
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
    ("archive", 10.0),
    ("meter_archive", 3.0),
    ("solar_archive", 10.0),
]

use_color = sys.stdout.isatty()
GREEN = "\033[0;32m" if use_color else ""
RED = "\033[0;31m" if use_color else ""
RESET = "\033[0m" if use_color else ""

now = time.time()
stale = 0
conn = connect_db()
cur = conn.cursor()
try:
    for tbl, max_age in CHECKS:
        try:
            cur.execute(f"SELECT MAX(dateTime), COUNT(*) FROM {tbl}")
            ts, cnt = cur.fetchone()
        except Exception as exc:
            print(f"  {RED}[FAIL]{RESET} {tbl:14s} | query error: {exc}")
            stale += 1
            continue
        if not ts:
            print(f"  {RED}[FAIL]{RESET} {tbl:14s} | no rows found")
            stale += 1
            continue
        age_min = (now - ts) / 60.0
        dt = datetime.fromtimestamp(ts, BRISBANE_TZ).strftime("%Y-%m-%d %H:%M:%S")
        if age_min <= max_age:
            print(f"  {GREEN}[OK]{RESET}   {tbl:14s} | latest: {dt} ({age_min:4.1f} min ago) | rows: {cnt:,}")
        else:
            print(f"  {RED}[FAIL]{RESET} {tbl:14s} | STALE: {dt} ({age_min:4.1f} min ago > {max_age:.0f}m) | rows: {cnt:,}")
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

# 5. Local Disk Space Usage
printf "%s5. Local Disk Space Usage (warn >= %d%%, fail >= %d%%)%s\n" "$BOLD" "$DISK_WARN_PCT" "$DISK_FAIL_PCT" "$RESET"
FOUND_FS=0
while read -r fs size used avail pct mnt; do
  pct_num="${pct%%%}"
  [[ "$pct_num" =~ ^[0-9]+$ ]] || continue
  FOUND_FS=$((FOUND_FS + 1))
  msg="$mnt ($fs): ${pct} used ($used / $size, $avail free)"
  if (( pct_num >= DISK_FAIL_PCT )); then
    fail "$msg"
  elif (( pct_num >= DISK_WARN_PCT )); then
    warn "$msg"
  else
    ok "$msg"
  fi
done < <(df -Ph -l -x tmpfs -x devtmpfs -x squashfs -x overlay -x efivarfs 2>/dev/null | tail -n +2)

if (( FOUND_FS == 0 )); then
  warn "No local filesystems returned by df"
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