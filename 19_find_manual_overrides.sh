#!/usr/bin/env bash
cd "$(dirname "$0")" || exit 1
source tools/common.sh
prepare_tool "$1"

echo
echo " === Manual overrides: what is not in automatic mode? ==="
echo " Every switch is read live, a large building takes about 3 minutes."
echo
ask BUILDING "Building number (e.g. 68006841): "
ask SEARCH "Only data points with these words (empty = all): "
echo
run_tool find_manual_overrides "building=$BUILDING" "search_term=$SEARCH"
echo
pause
