#!/usr/bin/env bash
# Evening LetsTrade update on the Linux server (cron, Mon-Fri 19:30 IST). Same steps as run_daily.ps1.
# A failed step is logged and does not stop the next one.
cd "$(dirname "$0")/.." || exit 1
mkdir -p data/state
log=data/state/daily.log
UV="$HOME/.local/bin/uv"
worst=0
for step in "daily -c configs/nse.yaml --sync-nse" "fo-sync" "nse-holidays" "ipo-gmp" "intraday --download --fo" "range-score" "paper --settle"; do
  echo "==== $(date -Is) marketmind $step" >> "$log"
  # shellcheck disable=SC2086
  "$UV" run marketmind $step >> "$log" 2>&1 || { rc=$?; worst=$rc; echo "     (exit $rc)" >> "$log"; }
done
exit $worst
