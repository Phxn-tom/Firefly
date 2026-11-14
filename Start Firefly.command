#!/bin/zsh
set -e
PROJECT_DIR="$(cd "$(dirname "$0")" && pwd)"
cd "$PROJECT_DIR"
exec python3 -m firefly.web --db "$PROJECT_DIR/.firefly/firefly.sqlite3" --open
