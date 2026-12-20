#!/usr/bin/env bash
# One command for all tests, with coverage:  ./test.sh    (extra words go to pytest, e.g. ./test.sh -k roles)
set -e
cd "$(dirname "$0")"
PY=""
for v in python3.12 python3.11 python3.13 python3; do
  if command -v "$v" >/dev/null 2>&1; then PY="$v"; break; fi
done
[ -x .venv/bin/python ] || "$PY" -m venv .venv
.venv/bin/python -m pip install -q -r requirements-dev.txt
exec .venv/bin/python -m pytest --cov "$@"
