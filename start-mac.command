#!/bin/bash
# Double-click this file on a Mac to start iCloud Photo Cleaner.
cd "$(dirname "$0")"
if [ ! -d .venv ]; then
  echo "First run: setting things up (about a minute)..."
  python3 -m venv .venv || { echo "Please install Python 3 from python.org first."; read -r; exit 1; }
  ./.venv/bin/pip install -q -r requirements.txt
fi
./.venv/bin/python -m photocleaner
