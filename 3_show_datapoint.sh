#!/usr/bin/env bash
cd "$(dirname "$0")" || exit 1
source tools/common.sh
prepare_client "$1"

echo
echo " === Show a single data point ==="
echo " Enter the data point ID (starts with G, shown as dpid in the search)."
echo
ask DPID "Data point ID: "
[ -z "$DPID" ] && exit 0
echo
"${PY[@]}" --out "ausgabe/dp_$DPID.json" dp "$DPID" --with-trend
echo
pause
