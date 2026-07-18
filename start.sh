#!/usr/bin/env bash
# ============================================================
#  Model Harness — web app launcher (Git Bash / WSL / Linux / macOS)
#  Activates the project venv, then runs the Flask app.
# ============================================================
set -e

# Resolve the directory this script lives in, so it works no matter what
# the current working directory is when it's invoked.
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$SCRIPT_DIR"

# Locate the venv activate script. This project was created on Windows
# (venv\Scripts\), but a native Linux/macOS venv uses bin/ — handle both.
if [ -f "venv/Scripts/activate" ]; then
    # shellcheck disable=SC1091
    source venv/Scripts/activate
elif [ -f "venv/bin/activate" ]; then
    # shellcheck disable=SC1091
    source venv/bin/activate
else
    echo "[start.sh] venv not found (looked for venv/Scripts/activate and venv/bin/activate)."
    echo "           Create it first with: python -m venv venv"
    exit 1
fi

# Launch the web app. PORT/HOST can be overridden from the environment,
# e.g.: PORT=8080 ./start.sh
python run_webapp.py "$@"
