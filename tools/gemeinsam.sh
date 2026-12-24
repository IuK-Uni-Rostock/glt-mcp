# Gemeinsame Funktionen fuer die Startskripte 1_ bis 7_ und qanteon.sh.
# Wird per "source" eingebunden, nicht direkt ausfuehren.

export PYTHONIOENCODING=utf-8

# Wartet auf Enter (Ersatz fuer "pause" unter Windows)
pause() {
  read -r -p " Weiter mit Enter ..." _ || true
}

# Python suchen: zuerst die mit 0_Python_einrichten.sh angelegte Umgebung "venv",
# sonst ein python3 aus dem Suchpfad (mindestens 3.8).
python_finden() {
  if [ -x "venv/bin/python3" ]; then
    PYTHON="venv/bin/python3"
  elif command -v python3 >/dev/null 2>&1 && \
       python3 -c 'import sys; sys.exit(0 if sys.version_info >= (3, 8) else 1)' 2>/dev/null; then
    PYTHON="python3"
  else
    echo
    echo " Python fehlt noch. Bitte zuerst ./0_Python_einrichten.sh ausfuehren."
    echo " Siehe LIESMICH.txt, Schritt 1."
    echo
    pause
    exit 1
  fi
}

# Ordner oder Datei mit dem Standardprogramm oeffnen (Ersatz fuer explorer)
oeffnen() {
  if command -v open >/dev/null 2>&1; then open "$1"
  elif command -v xdg-open >/dev/null 2>&1; then xdg-open "$1" >/dev/null 2>&1 &
  fi
}

# Textdatei im Editor oeffnen (Ersatz fuer notepad)
bearbeiten() {
  if [ -n "${EDITOR:-}" ]; then "$EDITOR" "$1"
  elif [ "$(uname)" = "Darwin" ]; then open -e "$1"
  elif command -v xdg-open >/dev/null 2>&1; then xdg-open "$1" >/dev/null 2>&1 &
  else nano "$1"
  fi
}

# Standardstart: ins Paketverzeichnis wechseln, Python suchen, GLT-Abschnitt setzen.
# Andere GLT aus qanteon.ini: Skript mit Abschnittsname aufrufen, z. B.  ./1_Verbindung_testen.sh testanlage
start_vorbereiten() {
  python_finden
  GLT="${1:-glt}"
  PY=("$PYTHON" -I qanteon_api.py --glt "$GLT")
}
