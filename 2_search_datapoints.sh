#!/usr/bin/env bash
cd "$(dirname "$0")" || exit 1
source tools/common.sh
prepare_client "$1"

echo
echo " === Search data points ==="
echo " Enter one or more words; all of them must occur. The texts in the BMS are usually German, e.g. Zähler, Wärmemenge, kWh."
echo " Leave empty = show the first 100 data points."
echo " The first search fetches the complete list (several minutes), after that it is fast."
echo
ask TERM_ "Search words: "
ask BUILDING "Only one building (number, empty = all): "
ask UNIT "Only one unit, e.g. kWh or °C (empty = all): "
echo
if [ -n "$TERM_$BUILDING$UNIT" ]; then
  "${PY[@]}" --out ausgabe/search.json datapoints "--search=$TERM_" "--building=$BUILDING" "--unit=$UNIT"
else
  "${PY[@]}" --out ausgabe/datapoints_page1.json datapoints --limit 100
fi
echo
pause
