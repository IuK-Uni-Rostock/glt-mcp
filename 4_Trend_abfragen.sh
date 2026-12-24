#!/usr/bin/env bash
cd "$(dirname "$0")" || exit 1
source tools/gemeinsam.sh
start_vorbereiten "$1"

echo
echo " === Trend- bzw. Zaehlerwerte eines Datenpunkts ==="
echo
read -r -p "Datenpunkt-ID: " DPID
[ -z "$DPID" ] && exit 0
echo
echo " Schritt 1: Zeitraum der vorhandenen Trenddaten"
echo
"${PY[@]}" --out "ausgabe/trend_${DPID}_bounds.json" trend "$DPID" --mode bounds
echo
echo " Schritt 2: Werte als CSV exportieren."
echo " Datum eingeben, z. B. 01.11.2026  oder  01.11.2026 06:00  oder  -7d"
echo " Bis mit reinem Datum schliesst den ganzen Tag ein. Leer lassen = beenden."
echo
read -r -p "Von: " VON
if [ -n "$VON" ]; then
  read -r -p "Bis (leer = jetzt): " BIS
  [ -z "$BIS" ] && BIS="jetzt"
  echo
  "${PY[@]}" --out "ausgabe/trend_$DPID.csv" export "$DPID" "--von=$VON" "--bis=$BIS"
fi
echo
pause
