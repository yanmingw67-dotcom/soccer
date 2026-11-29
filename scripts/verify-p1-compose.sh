#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")/.."

# A new project and volume per invocation keep migrations and downtime isolated.
project="fra-p1-$(openssl rand -hex 6)"
export POSTGRES_PASSWORD="$(openssl rand -hex 24)"
export FRA_MIGRATION_PASSWORD="$(openssl rand -hex 24)"
export FRA_DB_PASSWORD="$(openssl rand -hex 24)"
export FRA_IMPORT_PASSWORD="$(openssl rand -hex 24)"
export FRA_MODEL_PASSWORD="$(openssl rand -hex 24)"
export FRA_EVAL_PASSWORD="$(openssl rand -hex 24)"
export FRA_MODELTEST_PASSWORD="$(openssl rand -hex 24)"
export FRA_API_PORT=0
fixture_input="$(mktemp -d)"
export FRA_INPUT_DIR="$(cd "$fixture_input" && pwd -P)"
export FRA_LOG_LEVEL=INFO
export NO_COLOR=1

dc() {
  docker compose --ansi never --project-name "$project" --env-file /dev/null "$@"
}

run() {
  printf '+ %s\n' "$*"
  local status=0
  "$@" || status=$?
  printf 'exit=%s\n' "$status"
  return "$status"
}

cleanup() {
  local status=$?
  trap - EXIT
  if [[ "$status" -ne 0 ]]; then
    dc ps -a || true
    dc logs api migrate || true
  fi
  run dc down --volumes --remove-orphans || status=1
  rmdir "$fixture_input" || status=1
  exit "$status"
}
trap cleanup EXIT

http() {
  local path="$1" expected_code="$2" expected_body="$3" response code body
  response="$(curl --noproxy '*' --silent --show-error --max-time 10 \
    --write-out $'\n%{http_code}' "http://$address$path")" || return
  code="${response##*$'\n'}"
  body="${response%$'\n'*}"
  printf 'GET %s -> HTTP %s %s\n' "$path" "$code" "$body"
  [[ "$code" == "$expected_code" && "$body" == "$expected_body" ]]
}

wait_ready() {
  local attempt
  for ((attempt = 1; attempt <= 30; attempt++)); do
    if http /health/ready 200 '{"status":"ready"}'; then
      return 0
    fi
    sleep 1
  done
  return 1
}

db_query() {
  dc exec -T postgres psql -X -U fra_bootstrap -d fra -At -v ON_ERROR_STOP=1 -c "$1"
}

check_revision() {
  local revision
  revision="$(db_query 'SELECT version_num FROM fra.alembic_version')" || return
  printf 'PostgreSQL persisted revision: %s\n' "$revision"
  [[ "$revision" == "0007_p2_r1_snapshot_acl" ]]
}

check_cluster() {
  local actual
  actual="$(db_query 'SELECT system_identifier FROM pg_control_system()')" || return
  printf 'PostgreSQL cluster identifier after recreation: %s\n' "$actual"
  [[ -n "$actual" && "$actual" == "$initial_cluster" ]]
}

check_isolation() {
  local postgres_id api_uid db_uid port_bindings
  postgres_id="$(dc ps -q postgres)" || return
  port_bindings="$(docker inspect --format '{{json .HostConfig.PortBindings}}' "$postgres_id")" ||
    return
  api_uid="$(dc exec -T api id -u)" || return
  db_uid="$(dc exec -T postgres awk '/^Uid:/ {print $2}' /proc/1/status)" || return
  printf 'PostgreSQL host port bindings: %s\nAPI UID: %s\nPostgreSQL server UID: %s\n' \
    "$port_bindings" "$api_uid" "$db_uid"
  [[ "$port_bindings" == '{}' && "$api_uid" == 10001 && "$db_uid" =~ ^[1-9][0-9]*$ ]]
}

check_predictor_boundary() {
  dc run --no-deps --rm -T --entrypoint python predictor -c '
import os
import socket

assert os.environ["FRA_DB_USER"] == "fra_model"
assert [key for key in os.environ if "PASSWORD" in key] == ["FRA_DB_PASSWORD"]
with socket.create_connection(("postgres", 5432), timeout=3):
    pass
try:
    socket.getaddrinfo("api", 8000)
except socket.gaierror:
    print("Predictor can reach PostgreSQL; API is outside its network; only model credentials.")
else:
    raise AssertionError("predictor can resolve the trusted historical API")
'
}

printf 'Isolated Compose project: %s\n' "$project"
run dc config --quiet
run dc build api verify
run dc run --rm -T verify
run dc up -d --wait --wait-timeout 75 api
run dc ps -a
address="$(dc port api 8000)"
run http /health/live 200 '{"status":"live"}'
run http /health/ready 200 '{"status":"ready"}'
run db_query 'SHOW server_version; SHOW timezone;'
run dc run --rm -T migrate alembic current
run check_revision
run check_isolation
run check_predictor_boundary
raw_sha="$(db_query "SELECT sha256 FROM fra.raw_artifacts a JOIN fra.data_sources s ON a.source_id=s.id WHERE s.source_key='p1-persist'")"
test "${#raw_sha}" -eq 64
run dc run --rm -T importer raw-verify --namespace TEST --sha "$raw_sha"
initial_cluster="$(db_query 'SELECT system_identifier FROM pg_control_system()')"
printf 'PostgreSQL cluster identifier before recreation: %s\n' "$initial_cluster"
run dc restart api
address="$(dc port api 8000)"
run wait_ready

run dc stop postgres
run http /health/live 200 '{"status":"live"}'
run http /health/ready 503 '{"status":"not_ready"}'
run dc logs --no-color api
run dc up -d --wait --wait-timeout 60 postgres
run wait_ready
run check_revision
run dc down
run docker volume inspect --format '{{.Name}}' "${project}_postgres_data"
run dc up -d --wait --wait-timeout 75 api
address="$(dc port api 8000)"
run http /health/ready 200 '{"status":"ready"}'
run check_revision
run check_cluster
run docker volume inspect --format '{{.Name}}' "${project}_raw_data"
test "$(db_query "SELECT count(*) FROM fra.raw_artifacts WHERE sha256='$raw_sha'")" -ge 1
run dc run --rm -T importer raw-verify --namespace TEST --sha "$raw_sha"
