#!/bin/sh
set -eu
cd "$(dirname "$0")/.."
umask 077
mkdir -p backups
stamp=$(date -u +%Y%m%dT%H%M%SZ)
if [ "${1:-}" = lite ]; then
  docker compose -f docker-compose.lite.yml exec -T bot python -c "import sqlite3; sqlite3.connect('/data/bot.db').backup(sqlite3.connect('/data/backup.db'))"
  docker compose -f docker-compose.lite.yml cp bot:/data/backup.db "backups/$stamp.db"
  docker compose -f docker-compose.lite.yml exec -T bot python -c "import os; os.unlink('/data/backup.db')"
else
  docker compose exec -T postgres pg_dump -U bot -Fc bot > "backups/$stamp.dump"
fi
