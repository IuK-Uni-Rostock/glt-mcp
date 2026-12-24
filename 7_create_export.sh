#!/usr/bin/env bash
cd "$(dirname "$0")" || exit 1
source tools/common.sh
prepare_client "$1"

echo
echo " === Export trend or meter values of several data points as CSV ==="
echo
echo " Which data points? One of these files in the project folder:"
echo "   export_list.csv  - e.g. the inventory CSV filtered in Excel, column dpid"
echo "   export_list.txt  - one data point ID per line"
echo
LIST="export_list.txt"
[ -f "export_list.csv" ] && LIST="export_list.csv"
echo " File used: $LIST"
echo
echo " Period, e.g. 01.11.2026  or  01.11.2026 06:00  or  -30d"
echo " A date without a time as the end includes the whole day."
echo
ask FROM "From: "
[ -z "$FROM" ] && exit 0
ask TO "To (empty = now): " "now"
echo
"${PY[@]}" export --liste "$LIST" "--von=$FROM" "--bis=$TO"
if [ $? -eq 3 ]; then
  echo
  echo " The list does not contain any data points yet - it is now opened in the editor."
  edit_file "$LIST"
fi
echo
pause
