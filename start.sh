#!/usr/bin/env bash
# ============================================================
#  Model Harness — web app launcher (Git Bash / WSL / Linux / macOS)
#  Activates the project venv, ensures the supervisor
#  (server_manager.py on :5001) is up, then asks it to start
#  the Flask app. Run "python run_webapp.py" directly if you
#  want the old foreground behaviour.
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

# Ensure the supervisor is running (detached, silenced).
if ! curl -s -m 2 http://127.0.0.1:5001/server/status >/dev/null 2>&1; then
    nohup python server_manager.py >/dev/null 2>&1 &
    # Give the manager a moment to bind :5001.
    sleep 2
fi

# Ask the supervisor to start the web server. PORT/HOST can be overridden
# from the environment for the server itself, e.g.: PORT=8080 ./start.sh
curl -s -X POST http://127.0.0.1:5001/server/start
echo
echo "[start.sh] Web UI: http://127.0.0.1:5000  (manager: http://127.0.0.1:5001)"
