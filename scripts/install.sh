#!/bin/sh
set -eu
cd "$(dirname "$0")/.."
umask 077
if [ ! -f .env ]; then
  cp .env.example .env
  sed -i "s/^POSTGRES_PASSWORD=.*/POSTGRES_PASSWORD=$(openssl rand -hex 24)/" .env
  echo 'Заполните .env и повторите запуск.'
  exit 1
fi
chmod 600 .env
file=docker-compose.yml
if [ "${1:-}" = lite ]; then file=docker-compose.lite.yml; fi
docker compose -f "$file" config --quiet
docker compose -f "$file" up -d --build --wait --wait-timeout 180
docker compose -f "$file" ps
docker compose -f "$file" exec -T bot python -m app.health
