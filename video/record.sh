#!/bin/sh
# Records TaskFlow on a stack of its own, and removes the stack afterwards. Everything goes to
# video/out, which Git ignores. Then: node video/make.mjs
set -eu
cd "$(dirname "$0")/.."
export MSYS_NO_PATHCONV=1 COMPOSE_DISABLE_ENV_FILE=1
for name in POSTGRES_PASSWORD POSTGRES_OWNER_PASSWORD POSTGRES_APP_PASSWORD POSTGRES_WORKER_PASSWORD \
  REDIS_PASSWORD ADMIN_PASSWORD; do
  export "$name=$(openssl rand -hex 16)"
done
stack() {
  docker compose --project-name taskflow-video --file docker-compose.yml --file video/compose.yml "$@"
}
if [ -n "$(stack ps --all --quiet)" ]; then
  echo "A recording is running, or one was killed. To remove what it left:" >&2
  echo "docker compose --project-name taskflow-video down --volumes" >&2
  exit 1
fi
trap 'stack down --volumes --timeout 5' EXIT
mkdir -p video/out
docker build --quiet --tag taskflow-video-recorder video
stack build api
TASKFLOW_ADMIN_PASSWORD_HASH=$(echo "$ADMIN_PASSWORD" |
  stack run --rm --no-deps -T api python -m taskflow.admin hash-password)
export TASKFLOW_ADMIN_PASSWORD_HASH
stack up --detach --wait --scale worker=2
stack exec -T api python -m taskflow.admin create-app shop
TASKFLOW_KEY=$(stack exec -T api python -m taskflow.admin create-key shop video)
export TASKFLOW_KEY
here=$(pwd -W 2>/dev/null || pwd)  # Docker on Windows needs C:/, not /c/
# It shares the API's network, so the dashboard has the address 127.0.0.1:8000 there. The socket lets
# the terminal in the video run docker kill.
docker run --rm --init --shm-size 1g --network container:taskflow-video-api-1 \
  --env ADMIN_PASSWORD --env TASKFLOW_KEY \
  --volume "$here/video:/video" --volume "$here/backend/examples:/examples:ro" \
  --volume /var/run/docker.sock:/var/run/docker.sock \
  taskflow-video-recorder node record.mjs "$@"
