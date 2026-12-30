#!/usr/bin/env bash
cd "$(dirname "$0")" || exit 1
source tools/common.sh
prepare_tool "$1"

echo
echo " === Check sensors, meters and trend logs of a building ==="
echo " One query per data point, a large building takes a few minutes."
echo
ask BUILDING "Building number (e.g. 68006841): "
ask DAYS "Last how many days (empty = 7): " "7"
ask SEARCH "Only data points with these words (empty = all): "
echo
run_tool check_measurements "building=$BUILDING" "days=$DAYS" "search_term=$SEARCH"
echo
pause
