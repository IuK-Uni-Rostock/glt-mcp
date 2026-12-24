#!/usr/bin/env bash
cd "$(dirname "$0")" || exit 1
source tools/common.sh
prepare_client "$1"

echo
echo " === Step 1: show the certificate of the BMS [$GLT] and check the fingerprint ==="
echo
if "${PY[@]}" certificate; then
  echo
  echo " === Step 2: login and server info ==="
  echo
  "${PY[@]}" --out "ausgabe/serverinfo_$GLT.json" info
fi
echo
pause
