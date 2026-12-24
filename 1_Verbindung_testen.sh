#!/usr/bin/env bash
cd "$(dirname "$0")" || exit 1
source tools/gemeinsam.sh
start_vorbereiten "$1"

echo
echo " === Schritt 1: Zertifikat der GLT [$GLT] anzeigen und Fingerabdruck pruefen ==="
echo
if "${PY[@]}" zertifikat; then
  echo
  echo " === Schritt 2: Anmeldung und Serverinfo ==="
  echo
  "${PY[@]}" --out "ausgabe/serverinfo_$GLT.json" info
fi
echo
pause
