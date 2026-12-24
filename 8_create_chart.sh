#!/usr/bin/env bash
cd "$(dirname "$0")" || exit 1
source tools/common.sh
prepare_tool "$1"

echo
echo " === Trend chart of 1 to 6 data points (PNG and CSV) ==="
echo " Enter data point IDs separated by spaces, e.g.  G1390 G650"
echo
ask DPIDS "Data points: "
[ -z "$DPIDS" ] && exit 0
echo " Period, e.g. 01.11.2026  or  01.11.2026 06:00  or  -7d  or  -12h"
echo " A date without a time as the end includes the whole day."
ask FROM "From (empty = -24h): " "-24h"
ask TO "To (empty = now): " "now"
ask TITLE "Title (optional): "
echo
RESULT="$(run_tool trend_chart "dpids=$DPIDS" "from_time=$FROM" "to_time=$TO" "title=$TITLE")"
echo "$RESULT"
PNG="$(printf '%s\n' "$RESULT" | sed -n 's/^PNG: //p')"
[ -f "$PNG" ] && open_path "$PNG"
echo
pause
