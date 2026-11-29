#!/usr/bin/env bash
set -euo pipefail

cd -- "$(dirname -- "${BASH_SOURCE[0]}")"

if [[ ! -x .venv/bin/python ]]; then
    echo "Setting up Kali AI Workbench…"
    if ! python3 -m venv .venv; then
        echo "Install the Kali dependencies with: sudo apt install python3 python3-venv" >&2
        exit 1
    fi
fi

if ! .venv/bin/python -c 'from cryptography.fernet import Fernet' 2>/dev/null; then
    .venv/bin/python -m pip install -r requirements.txt
fi

if [[ $# -eq 0 ]]; then
    set -- --desktop
fi
exec .venv/bin/python server.py "$@"
