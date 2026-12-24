#!/usr/bin/env bash
cd "$(dirname "$0")" || exit 1
source tools/gemeinsam.sh
start_vorbereiten "$1"

echo
echo " === Datenpunkte suchen ==="
echo " Suchbegriff eingeben (z. B. Zaehler, Waermemenge, kWh)."
echo " Leer lassen = die ersten 100 Datenpunkte anzeigen."
echo
read -r -p "Suchbegriff: " SUCHE
echo
if [ -n "$SUCHE" ]; then
  "${PY[@]}" --out ausgabe/suche.json datapoints --search "$SUCHE"
else
  "${PY[@]}" --out ausgabe/datenpunkte_seite1.json datapoints --limit 100
fi
echo
pause
