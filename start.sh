#!/usr/bin/env bash

echo "============================================"
echo "  Apps-Pids — Development Process Monitor"
echo "============================================"
echo ""

# Activate the virtual environment
if [ ! -f "venv/bin/activate" ]; then
    echo "[ERROR] Virtual environment not found at venv/bin/activate"
    echo "Run: python3 -m venv venv && source venv/bin/activate && pip install -r requirements.txt"
    exit 1
fi

echo "Activating virtual environment..."
source venv/bin/activate

# Load .env into shell (dotenv handles this in Python, but useful for banner)
if [ -f ".env" ]; then
    set -a
    source .env
    set +a
fi

# Start the app
echo ""
echo "Starting Apps-Pids on port ${PORT:-5050}..."
echo "Press Ctrl+C to stop."
echo ""

python app.py
