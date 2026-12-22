#!/usr/bin/env bash
# WiseWatch on Mac or Linux: run  ./start.sh
set -e
cd "$(dirname "$0")"
PY=""
for v in python3.12 python3.11 python3.13 python3; do
  if command -v "$v" >/dev/null 2>&1; then PY="$v"; break; fi
done
if [ -z "$PY" ]; then echo "Please install Python 3.12 first: https://www.python.org/downloads/"; exit 1; fi
if [ ! -f .venv/installed-2.txt ]; then
  echo "First start: installing WiseWatch's packages once (about 1 GB, 5 to 15 minutes)."
  "$PY" -m venv .venv
  .venv/bin/python -m pip install --upgrade pip
  .venv/bin/python -m pip install -r requirements.txt
  echo done > .venv/installed-2.txt
fi
[ -f .env ] || cp .env.example .env
chmod 600 .env      # your password and keys: only you may read them
exec .venv/bin/python -m app
