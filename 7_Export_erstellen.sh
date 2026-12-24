#!/usr/bin/env bash
cd "$(dirname "$0")" || exit 1
source tools/gemeinsam.sh
start_vorbereiten "$1"

echo
echo " === Export von Trend- bzw. Zaehlerwerten mehrerer Datenpunkte als CSV ==="
echo
echo " Welche Datenpunkte? Eine dieser Dateien im Paketordner:"
echo "   exportliste.csv  - z. B. die in Excel gefilterte Inventar-CSV, Spalte dpid"
echo "   exportliste.txt  - eine Datenpunkt-ID je Zeile"
echo
LISTE="exportliste.txt"
[ -f "exportliste.csv" ] && LISTE="exportliste.csv"
echo " Verwendet wird: $LISTE"
echo
echo " Datum eingeben, z. B. 01.11.2026  oder  01.11.2026 06:00  oder  -30d"
echo " Bis mit reinem Datum schliesst den ganzen Tag ein."
echo
read -r -p "Von: " VON
[ -z "$VON" ] && exit 0
read -r -p "Bis (leer = jetzt): " BIS
[ -z "$BIS" ] && BIS="jetzt"
echo
"${PY[@]}" export --liste "$LISTE" "--von=$VON" "--bis=$BIS"
if [ $? -eq 3 ]; then
  echo
  echo " Die Liste enthaelt noch keine Datenpunkte - sie wird jetzt im Editor geoeffnet."
  bearbeiten "$LISTE"
fi
echo
pause
