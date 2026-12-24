#!/usr/bin/env bash
cd "$(dirname "$0")" || exit 1
source tools/common.sh
prepare_tool "$1"

echo
echo " === Search plant images (schematics) by name ==="
echo " The GUID in the result is needed for scripts 15 and 16. Leave empty = first 300 images."
echo
ask TERM_ "Search term: "
echo
run_tool search_plant_images "search_term=$TERM_"
echo
pause
