#!/usr/bin/env bash
cd "$(dirname "$0")" || exit 1
source tools/common.sh
prepare_client "$1"

echo
echo " === Read live values from the automation stations ==="
echo " Enter data point IDs separated by spaces, e.g.  G15585 G22830"
echo " Leave empty = data points from export_list.csv or export_list.txt"
echo " Note: every value is a live query to the device - at most 200 per run."
echo
read -r -a IDS -p "Data points: "
echo
if [ ${#IDS[@]} -gt 0 ]; then
  "${PY[@]}" live-values "${IDS[@]}"
else
  LIST="export_list.txt"
  [ -f "export_list.csv" ] && LIST="export_list.csv"
  "${PY[@]}" live-values --list "$LIST"
fi
echo
pause
