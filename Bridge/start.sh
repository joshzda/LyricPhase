#!/bin/sh
set -eu
cd "$(dirname "$0")"
# Finder starts applications with a smaller PATH than an interactive shell.
PATH="$PATH:/opt/homebrew/bin:/usr/local/bin:$HOME/.local/bin"
export PATH
version=$(cat ../.python-version)
if command -v uv >/dev/null 2>&1 &&
    python=$(uv python find --system --managed-python --offline "$version" 2>/dev/null); then
    exec "$python" -u server.py
fi
exec /usr/bin/python3 -u server.py
