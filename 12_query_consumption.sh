#!/usr/bin/env bash
cd "$(dirname "$0")" || exit 1
source tools/common.sh
prepare_tool "$1"

echo
echo " === Energy and water consumption from the EMS ==="
echo " Building number, name/street, data point ID or EMS consumption point (e.g. V65)."
echo
ask TARGET "Building: "
[ -z "$TARGET" ] && exit 0
echo " Period, e.g. 01.11.2026  or  01.11.2026 06:00  or  -7d  or  -12h"
echo " A date without a time as the end includes the whole day."
ask FROM "From (empty = -7d): " "-7d"
ask TO "To (empty = now): " "now"
ask INTERVAL "Interval: quarter-hour, hour, day, week, month, year (empty = day): " "day"
ask MEDIUM "Medium, e.g. electricity, district heating, water (empty = all): "
echo
run_tool query_consumption "target=$TARGET" "from_time=$FROM" "to_time=$TO" "interval=$INTERVAL" "medium=$MEDIUM"
echo
pause
