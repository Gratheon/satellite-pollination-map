#!/bin/sh
set -eu
cd /www/satellite-pollination-map/
export COMPOSE_PROJECT_NAME=gratheon
docker-compose build satellite-pollination-map
docker-compose rm -sf satellite-pollination-map
docker-compose up -d satellite-pollination-map

for attempt in 1 2 3 4 5 6 7 8 9 10; do
  curl -fsS --max-time 5 http://127.0.0.1:9500/health && exit 0
  sleep 2
done
docker-compose logs --tail 50 satellite-pollination-map
exit 1
