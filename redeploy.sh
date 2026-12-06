#!/usr/bin/env bash
# One-command install / update: replaces the running Jadock with the code in this folder.
# Your data (the jadock-data volume) is kept. Usage:  bash redeploy.sh [--no-cache]
set -euo pipefail
cd "$(dirname "$0")"

chmod -R u+rwX,go+rX .                        # files downloaded from a browser can be private (mode 600)

# Group that owns the Docker socket (Linux). Docker Desktop has none, so fall back to 0.
export DOCKER_GID="${DOCKER_GID:-$(stat -c '%g' /var/run/docker.sock 2>/dev/null || echo 0)}"

docker compose down --remove-orphans || true
docker rm -f jadock jadock-demo-web >/dev/null 2>&1 || true   # old containers with the same names
docker compose build "$@"
docker compose up -d --force-recreate

echo
echo "Waiting for Jadock ..."
for _ in $(seq 1 20); do
  if out=$(curl -fsS http://127.0.0.1:8080/healthz 2>/dev/null); then
    echo "Running: $out"
    echo "Open http://127.0.0.1:8080"
    exit 0
  fi
  sleep 1
done
echo "Jadock did not answer yet. Check:  docker logs jadock --tail 30"
