#!/usr/bin/env bash
cd "$(dirname "$0")" || exit 1
source tools/common.sh
prepare_tool "$1"

echo
echo " === Compare the consumption of two periods (EMS) ==="
echo " Building number, name/street, data point ID or EMS consumption point (e.g. V65)."
echo
ask TARGET "Building: "
[ -z "$TARGET" ] && exit 0
echo " Period, e.g. 01.11.2026  or  01.11.2026 06:00  or  -7d  or  -12h"
echo " A date without a time as the end includes the whole day."
ask FROM "From (empty = -7d): " "-7d"
ask TO "To (empty = now): " "now"
echo " Compare with: previous (same weekdays before), last year, or a start date such as 01.12.2025"
ask WITH "Compare with (empty = previous): " "previous"
ask MEDIUM "Medium, e.g. electricity, district heating, water (empty = all): "
echo
run_tool compare_consumption "target=$TARGET" "from_time=$FROM" "to_time=$TO" "compare_with=$WITH" "medium=$MEDIUM"
echo
pause
