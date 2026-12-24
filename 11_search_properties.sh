#!/usr/bin/env bash
cd "$(dirname "$0")" || exit 1
source tools/common.sh
prepare_tool "$1"

echo
echo " === Search properties and buildings ==="
echo " Building number, street, name or a data point ID (shows its building)."
echo " Leave empty = overview of all properties."
echo
ask TERM_ "Search term: "
echo
run_tool search_properties "search_term=$TERM_"
echo
pause
