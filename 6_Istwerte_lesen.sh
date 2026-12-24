#!/usr/bin/env bash
cd "$(dirname "$0")" || exit 1
source tools/gemeinsam.sh
start_vorbereiten "$1"

echo
echo " === Istwerte live aus den Automationsstationen lesen ==="
echo " Datenpunkt-IDs mit Leerzeichen getrennt eingeben, z. B.  G15585 G22830"
echo " Leer lassen = Datenpunkte aus exportliste.csv bzw. exportliste.txt"
echo " Hinweis: jeder Wert ist eine Live-Abfrage am Geraet - hoechstens 200 je Lauf."
echo
read -r -a IDS -p "Datenpunkte: "
echo
if [ ${#IDS[@]} -gt 0 ]; then
  "${PY[@]}" istwert "${IDS[@]}"
else
  LISTE="exportliste.txt"
  [ -f "exportliste.csv" ] && LISTE="exportliste.csv"
  "${PY[@]}" istwert --liste "$LISTE"
fi
echo
pause
