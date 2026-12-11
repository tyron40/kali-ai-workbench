#!/usr/bin/env bash
set -euo pipefail

cd -- "$(dirname -- "${BASH_SOURCE[0]}")"

if [[ ! -x .studio-venv/bin/python ]]; then
    echo "Setting up KaliVibe Workspace…"
    if ! python3 -m venv .studio-venv; then
        echo "Install the Kali dependencies with: sudo apt install python3 python3-venv" >&2
        exit 1
    fi
fi

if ! .studio-venv/bin/python -c 'from cryptography.fernet import Fernet' 2>/dev/null; then
    .studio-venv/bin/python -m pip install -r requirements-studio.txt
fi

if [[ $# -eq 0 ]]; then
    set -- --desktop
fi
exec .studio-venv/bin/python -m src.main --gui "$@"
