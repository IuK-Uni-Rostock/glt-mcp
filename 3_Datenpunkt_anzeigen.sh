#!/usr/bin/env bash
cd "$(dirname "$0")" || exit 1
source tools/gemeinsam.sh
start_vorbereiten "$1"

echo
echo " === Einzelnen Datenpunkt anzeigen ==="
echo " Datenpunkt-ID eingeben (beginnt mit G, steht in der Suche unter dpid)."
echo
read -r -p "Datenpunkt-ID: " DPID
[ -z "$DPID" ] && exit 0
echo
"${PY[@]}" --out "ausgabe/dp_$DPID.json" dp "$DPID" --with-trend
echo
pause
