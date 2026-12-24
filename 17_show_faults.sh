#!/usr/bin/env bash
cd "$(dirname "$0")" || exit 1
source tools/common.sh
prepare_tool "$1"

echo
echo " === Fault overview: open and flapping faults by building ==="
echo " The BMS returns at most the latest 10000 messages (about 5 days)."
echo
ask HOURS "Last how many hours (empty = 120): " "120"
ask BUILDING "Only one building (number, empty = all): "
echo
run_tool fault_overview "hours=$HOURS" "building=$BUILDING"
echo
pause
