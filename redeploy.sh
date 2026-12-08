#!/usr/bin/env bash
# One-command install / update: replaces the running Napdock with the code in this folder.
# Your data (the napdock-data volume) is kept. Usage:  bash redeploy.sh [--no-cache]
set -euo pipefail
cd "$(dirname "$0")"

chmod -R u+rwX,go+rX .                        # files downloaded from a browser can be private (mode 600)

# Group that owns the Docker socket (Linux). Docker Desktop has none, so fall back to 0.
export DOCKER_GID="${DOCKER_GID:-$(stat -c '%g' /var/run/docker.sock 2>/dev/null || echo 0)}"

# --- upgrading from the former name (Jadock): remove its containers, keep its data ---
docker rm -f jadock jadock-demo-web >/dev/null 2>&1 || true
docker network rm jadock_default >/dev/null 2>&1 || true
if ! docker volume inspect napdock-data >/dev/null 2>&1; then
  for old in jadock_jadock-data jadock-data; do
    if docker volume inspect "$old" >/dev/null 2>&1; then
      echo "Copying the data of the former volume $old to napdock-data ..."
      docker volume create napdock-data >/dev/null
      docker run --rm -v "$old":/from:ro -v napdock-data:/to python:3.12-slim \
        sh -c 'cp -a /from/. /to/ && chown -R 10001:10001 /to'
      break
    fi
  done
fi
[ -f jadock/__init__.py ] && [ -f napdock/__init__.py ] && rm -rf jadock   # stale package folder of the former name

docker compose down --remove-orphans || true
docker rm -f napdock napdock-demo-web >/dev/null 2>&1 || true   # old containers with the same names
docker compose build "$@"
docker compose up -d --force-recreate

echo
echo "Waiting for Napdock ..."
for _ in $(seq 1 20); do
  if out=$(curl -fsS http://127.0.0.1:8080/healthz 2>/dev/null); then
    echo "Running: $out"
    echo "Open http://127.0.0.1:8080"
    exit 0
  fi
  sleep 1
done
echo "Napdock did not answer yet. Check:  docker logs napdock --tail 30"
