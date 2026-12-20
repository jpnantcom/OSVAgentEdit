#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")"
if [ "$#" -gt 0 ]; then
  python3 ./osv_agent_edit.py "$1"
else
  python3 ./osv_agent_edit.py
fi
