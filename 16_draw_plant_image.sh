#!/usr/bin/env bash
cd "$(dirname "$0")" || exit 1
source tools/common.sh
prepare_tool "$1"

echo
echo " === Redraw a plant image as SVG ==="
echo " The GUID is shown by 13_search_plant_images.sh."
echo " The first time, this can take several minutes (one query per component)."
echo
ask GUID "GUID: "
[ -z "$GUID" ] && exit 0
ask DPID "Highlight data point (ID, optional): "
echo
RESULT="$(run_tool draw_plant_image "guid=$GUID" "highlight_dpid=$DPID")"
echo "$RESULT"
SVG="$(printf '%s\n' "$RESULT" | sed -n 's/^SVG saved: //p')"
[ -f "$SVG" ] && open_path "$SVG"
echo
pause
