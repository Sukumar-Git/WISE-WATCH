#!/usr/bin/env bash
# WiseWatch in Docker, one step: makes .env with your own password, builds, starts and waits until it answers.
#   ./docker-start.sh          start        ./docker-start.sh stop     stop (your data is kept)
set -e
cd "$(dirname "$0")"
command -v docker >/dev/null 2>&1 || { echo "Docker is not installed: https://docs.docker.com/get-docker/"; exit 1; }
docker info >/dev/null 2>&1 || { echo "Docker is not running. Start it and try again."; exit 1; }
if [ "${1:-start}" = stop ]; then exec docker compose down; fi

# .env: made from the example, with a random password in place of an empty or built-in one (never printed)
umask 077
[ -f .env ] || { cp .env.example .env; echo "Made the .env file."; }
pw=$(sed -n 's/^WISEWATCH_PASSWORD=//p' .env | head -n 1 | tr -d '\r ')
if ! grep -q '^WISEWATCH_PASSWORD_HASH=[^[:space:]]' .env && { [ -z "$pw" ] || [ "$pw" = wisewatch ]; }; then
  new=$(od -An -N12 -tx1 /dev/urandom | tr -d ' \n')
  grep -v '^WISEWATCH_PASSWORD=' .env > .env.part || true
  printf '\nWISEWATCH_PASSWORD=%s\n' "$new" >> .env.part
  mv .env.part .env
  echo "Put a new random admin password in .env (the line WISEWATCH_PASSWORD)."
fi
chmod 600 .env

[ -n "$WISEWATCH_PORT" ] || WISEWATCH_PORT=$(sed -n 's/^WISEWATCH_PORT=\([0-9]*\).*/\1/p' .env | head -n 1)
[ -n "$WISEWATCH_PORT" ] || WISEWATCH_PORT=8000
export WISEWATCH_PORT
echo "Building and starting WiseWatch. The first time takes several minutes."
docker compose up --build -d || { echo "If the port is in use, try:  WISEWATCH_PORT=8001 ./docker-start.sh"; exit 1; }
url="http://127.0.0.1:$WISEWATCH_PORT"
for _ in $(seq 90); do
  if curl -fs -m 3 "$url/healthz" >/dev/null; then
    echo "WiseWatch is running: $url"
    echo "Your username and password are in the .env file. Stop it with:  ./docker-start.sh stop"
    exit 0
  fi
  sleep 2
done
docker compose logs --tail 20
echo "WiseWatch did not answer in 3 minutes. The lines above may say why."; exit 1
