#!/usr/bin/env bash
cd "$(dirname "$0")" || exit 1
source tools/common.sh
prepare_tool "$1"

echo
echo " === Time programme: weekly schedule and exceptions ==="
echo " Enter the data point ID of a time programme (BACnet schedule), e.g.  G1950"
echo
ask DPID "Data point ID: "
[ -z "$DPID" ] && exit 0
echo
run_tool show_schedule "dpid=$DPID"
echo
pause
