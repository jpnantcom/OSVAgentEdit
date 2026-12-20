#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")"

if ! python3 -c "import duckdb, PIL" >/dev/null 2>&1; then
  echo "Installing missing dependencies from requirements.txt..."
  python3 -m pip install -r ./requirements.txt
fi

if [ "$#" -gt 0 ]; then
  python3 ./osv_agent_edit.py "$1"
else
  python3 ./osv_agent_edit.py
fi
