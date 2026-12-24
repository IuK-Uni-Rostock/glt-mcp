#!/usr/bin/env bash
# Direktaufruf mit eigenen Parametern, z. B.:
#   ./qanteon.sh datapoints --limit 20
#   ./qanteon.sh --out ausgabe/x.json trend G0000123 --mode bounds
#   ./qanteon.sh --help
HERE="$(cd "$(dirname "$0")" && pwd)"
export PYTHONIOENCODING=utf-8
if [ -x "$HERE/venv/bin/python3" ]; then
  PYTHON="$HERE/venv/bin/python3"
elif command -v python3 >/dev/null 2>&1; then
  PYTHON="python3"
else
  echo "Python fehlt - bitte zuerst ./0_Python_einrichten.sh ausfuehren." >&2
  exit 1
fi
exec "$PYTHON" -I "$HERE/qanteon_api.py" "$@"
