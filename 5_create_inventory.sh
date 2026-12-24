#!/usr/bin/env bash
cd "$(dirname "$0")" || exit 1
source tools/common.sh
prepare_client "$1"

echo
echo " === Inventory: all data points and trend logs of the BMS [$GLT] as CSV ==="
echo " Depending on the size of the installation, this takes seconds to minutes."
echo " The query runs page by page with short pauses to go easy on the BMS."
echo
"${PY[@]}" inventory
echo
echo " The files are in the folder \"ausgabe\" (inventar_*.csv)."
open_path ausgabe
echo
pause
