#!/usr/bin/env bash
cd "$(dirname "$0")" || exit 1
source tools/common.sh
prepare_tool "$1"

echo
echo " === Find plant images that contain a data point ==="
echo " Search terms limit the images to be checked, e.g.  LU010 Atrium"
echo " Leave empty = derive them from the text of the data point."
echo
ask DPID "Data point ID: "
[ -z "$DPID" ] && exit 0
ask TERMS "Search terms (separated by spaces): "
echo
run_tool find_plant_images_for_datapoint "dpid=$DPID" "search_terms=$TERMS"
echo
pause
