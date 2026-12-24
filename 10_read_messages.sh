#!/usr/bin/env bash
cd "$(dirname "$0")" || exit 1
source tools/common.sh
prepare_tool "$1"

echo
echo " === Alarms and messages ==="
echo " The BMS returns at most the latest 10000 messages (about 5 days)."
echo
ask HOURS "Last how many hours (empty = 24): " "24"
ask ALARMS "Alarms only, without on/off messages? [Y/n]: " "y"
ask OPEN "Only messages that are still open? [y/N]: " "n"
ask DPID "Only one data point (ID, empty = all): "
echo
run_tool read_messages "hours=$HOURS" "alarms_only=$ALARMS" "open_only=$OPEN" "dpid=$DPID"
echo
pause
