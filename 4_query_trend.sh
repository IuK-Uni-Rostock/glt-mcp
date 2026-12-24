#!/usr/bin/env bash
cd "$(dirname "$0")" || exit 1
source tools/common.sh
prepare_client "$1"

echo
echo " === Trend or meter values of one data point ==="
echo
ask DPID "Data point ID: "
[ -z "$DPID" ] && exit 0
echo
echo " Step 1: period of the available trend data"
echo
"${PY[@]}" --out "ausgabe/trend_${DPID}_bounds.json" trend "$DPID" --mode bounds
echo
echo " Step 2: export the values as CSV"
echo " Period, e.g. 01.11.2026  or  01.11.2026 06:00  or  -7d"
echo " A date without a time as the end includes the whole day."
echo " Leave empty = exit."
echo
ask FROM "From: "
if [ -n "$FROM" ]; then
  ask TO "To (empty = now): " "now"
  echo
  "${PY[@]}" --out "ausgabe/trend_$DPID.csv" export "$DPID" "--von=$FROM" "--bis=$TO"
fi
echo
pause
