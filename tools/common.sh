# Shared functions for the start scripts 1_ to 16_. Included with "source", do not run directly.
#
# Every start script accepts a section name from qanteon.ini to use another BMS,
# e.g.  ./1_test_connection.sh testplant   (default: glt)

export PYTHONIOENCODING=utf-8

# ---------------------------------------------------------------- Input and output

pause() {
  read -r -p " Press Enter to continue ..." _ || true
}

# ask <variable> <prompt> [default]
ask() {
  local answer
  read -r -p "$2" answer || true
  printf -v "$1" '%s' "${answer:-${3:-}}"
}

# Prints an error message, waits for Enter and exits.
fail() {
  printf '\n %s\n\n' "$@" >&2
  pause
  exit 1
}

# Opens a file or folder with the default application.
open_path() {
  if command -v open >/dev/null 2>&1; then open "$1"
  elif command -v xdg-open >/dev/null 2>&1; then xdg-open "$1" >/dev/null 2>&1 &
  fi
}

# Opens a text file in an editor.
edit_file() {
  if [ -n "${EDITOR:-}" ]; then "$EDITOR" "$1"
  elif [ "$(uname)" = "Darwin" ]; then open -e "$1"
  elif command -v xdg-open >/dev/null 2>&1; then xdg-open "$1" >/dev/null 2>&1 &
  else nano "$1"
  fi
}

# ---------------------------------------------------------------- Scripts 1_ to 7_: qanteon_api.py

# prepare_client [section]: finds Python (3.8 or newer; a "venv" in the project folder
# comes first) and sets GLT and the command PY.
prepare_client() {
  local python
  for python in venv/bin/python3 python3; do
    if "$python" -c 'import sys; sys.exit(sys.version_info < (3, 8))' 2>/dev/null; then
      GLT="${1:-glt}"
      PY=("$python" -I qanteon_api.py --glt "$GLT")
      return
    fi
  done
  fail "Python 3.8 or newer is missing. See README.txt, step 1."
}

# ---------------------------------------------------------------- Scripts 8_ to 16_: qanteon_mcp.py

# prepare_tool [section]: checks for uv, which installs the required packages on first use.
prepare_tool() {
  command -v uv >/dev/null 2>&1 || fail "uv is missing. See README.txt, step 1."
  GLT="${1:-glt}"
}

# run_tool <tool> [name=value ...]: runs one tool of the MCP adapter directly.
run_tool() {
  QANTEON_GLT="$GLT" uv run --quiet --script qanteon_mcp.py call "$@"
}
