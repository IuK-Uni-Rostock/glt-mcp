#!/usr/bin/env bash
cd "$(dirname "$0")" || exit 1
source tools/gemeinsam.sh
start_vorbereiten "$1"

echo
echo " === Inventar: alle Datenpunkte und Trendlogs der GLT [$GLT] als CSV ==="
echo " Je nach Anlagengroesse dauert das einige Sekunden bis Minuten."
echo " Die Abfrage erfolgt seitenweise mit kurzen Pausen, um die GLT zu schonen."
echo
"${PY[@]}" inventar
echo
echo " Die Dateien liegen im Ordner \"ausgabe\" (inventar_*.csv)."
oeffnen ausgabe
pause
