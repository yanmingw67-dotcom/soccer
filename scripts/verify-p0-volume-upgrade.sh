#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")/.."

p0="8b4618f85b7a883270f4fce698507e3fe106cae7"
project="fra-p1-legacy-$(openssl rand -hex 5)"
legacy="$(mktemp -d)"
export POSTGRES_PASSWORD="$(openssl rand -hex 24)"
export FRA_MIGRATION_PASSWORD="$(openssl rand -hex 24)"
export FRA_DB_PASSWORD="$(openssl rand -hex 24)"
export FRA_IMPORT_PASSWORD="$(openssl rand -hex 24)"

dc() {
  docker compose --ansi never --project-name "$project" --env-file /dev/null "$@"
}

p0_db() {
  dc -f "$legacy/compose.yaml" "$@"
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
  run dc down --volumes --remove-orphans || status=1
  rm -rf -- "$legacy"
  exit "$status"
}
trap cleanup EXIT

db_query() {
  dc exec -T postgres psql -X -U fra_bootstrap -d fra -At -v ON_ERROR_STOP=1 -c "$1"
}

archive() {
  git archive "$p0" compose.yaml scripts/init-postgres.sh | tar -x -C "$legacy"
}

run archive
run p0_db up -d --wait --wait-timeout 60 postgres
run dc build migrate
run dc run --no-deps --rm -T migrate alembic upgrade 0001_p0_baseline
run db_query "SELECT version_num FROM fra.alembic_version"
test "$(db_query 'SELECT count(*) FROM pg_roles WHERE rolname=$$fra_import$$')" -eq 0
cluster="$(db_query 'SELECT system_identifier FROM pg_control_system()')"
run db_query 'CREATE TABLE fra.p0_volume_probe (id int PRIMARY KEY); INSERT INTO fra.p0_volume_probe VALUES (17);'
run p0_db stop postgres

run dc up -d --wait --wait-timeout 60 postgres
run dc exec -T postgres sh /opt/fra/provision-importer.sh
run dc exec -T postgres sh /opt/fra/provision-p2.sh
run dc run --no-deps --rm -T migrate alembic upgrade head
run db_query 'SELECT version_num FROM fra.alembic_version; SELECT id FROM fra.p0_volume_probe;'
test "$(db_query 'SELECT version_num FROM fra.alembic_version')" = 0006_p2_r1_role_boundary
test "$(db_query 'SELECT id FROM fra.p0_volume_probe')" = 17
test "$(db_query 'SELECT system_identifier FROM pg_control_system()')" = "$cluster"
printf 'P0 physical cluster preserved: %s\n' "$cluster"
