#!/bin/sh
set -eu
cd "$(dirname "$0")/.."
sh scripts/backup.sh "${1:-}"
git pull --ff-only
file=docker-compose.yml
if [ "${1:-}" = lite ]; then file=docker-compose.lite.yml; fi
docker compose -f "$file" pull --ignore-buildable
sh scripts/install.sh "${1:-}"
