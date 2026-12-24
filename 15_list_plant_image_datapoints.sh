#!/usr/bin/env bash
cd "$(dirname "$0")" || exit 1
source tools/common.sh
prepare_tool "$1"

echo
echo " === List the data points of a plant image ==="
echo " The GUID is shown by 13_search_plant_images.sh."
echo
ask GUID "GUID: "
[ -z "$GUID" ] && exit 0
echo
run_tool list_plant_image_datapoints "guid=$GUID"
echo
pause
