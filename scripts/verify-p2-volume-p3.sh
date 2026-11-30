#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")/.."

source_container="${1:?pass the running PostgreSQL 0007 source container}"
project="fra-p3-upgrade-$(openssl rand -hex 5)"
scratch="$(mktemp -d)"
export POSTGRES_PASSWORD="$(openssl rand -hex 24)"
export FRA_MIGRATION_PASSWORD="$(openssl rand -hex 24)"
export FRA_DB_PASSWORD="$(openssl rand -hex 24)"
export FRA_IMPORT_PASSWORD="$(openssl rand -hex 24)"
export FRA_AGENT_PASSWORD="$(openssl rand -hex 24)"
export FRA_P3_TRUSTED_PASSWORD="$(openssl rand -hex 24)"

dc() {
  docker compose --ansi never --project-name "$project" --env-file /dev/null "$@"
}
cleanup() {
  local code=$?
  trap - EXIT
  dc down --volumes --remove-orphans >/dev/null 2>&1 || true
  rm -rf -- "$scratch"
  exit "$code"
}
trap cleanup EXIT

query() {
  dc exec -T postgres psql -X -At -v ON_ERROR_STOP=1 -U fra_bootstrap -d fra "$@"
}
fingerprint() {
  query <<'SQL'
SELECT 'predictions',count(*),sha256(convert_to(string_agg(id || ':' || sha256,',' ORDER BY id),'UTF8')) FROM fra.predictions
UNION ALL SELECT 'evaluations',count(*),sha256(convert_to(string_agg(id || ':' || sha256,',' ORDER BY id),'UTF8')) FROM fra.evaluations
UNION ALL SELECT 'feature_snapshots',count(*),sha256(convert_to(string_agg(id || ':' || sha256,',' ORDER BY id),'UTF8')) FROM fra.feature_snapshots
UNION ALL SELECT 'backtest_results',count(*),sha256(convert_to(string_agg(id || ':' || sha256,',' ORDER BY id),'UTF8')) FROM fra.backtest_results
UNION ALL SELECT 'historical_evidence',count(*),sha256(convert_to(string_agg(id || ':' || payload_sha256,',' ORDER BY id),'UTF8')) FROM fra.historical_evidence
UNION ALL SELECT 'match_results',count(*),sha256(convert_to(string_agg(id || ':' || sha256(row_to_json(r)::text::bytea),',' ORDER BY id),'UTF8')) FROM fra.match_results r;
SQL
}
test "$(docker exec "$source_container" psql -X -At -U fra_bootstrap -d fra -c \
  'SELECT version_num FROM fra.alembic_version')" = "0007_p2_r1_snapshot_acl"
docker exec "$source_container" pg_dump -U fra_bootstrap -d fra -n fra -Fc > "$scratch/p2.dump"
dc up -d --wait --wait-timeout 60 postgres
dc exec -T postgres pg_restore --clean --if-exists --exit-on-error \
  -U fra_bootstrap -d fra < "$scratch/p2.dump"
before_system="$(query -c 'SELECT system_identifier FROM pg_control_system()')"
fingerprint > "$scratch/before"
test "$(query -c 'SELECT version_num FROM fra.alembic_version')" = "0007_p2_r1_snapshot_acl"
dc build migrate
dc run --rm -T migrate alembic upgrade head
fingerprint > "$scratch/after"
diff -u "$scratch/before" "$scratch/after"
test "$(query -c 'SELECT version_num FROM fra.alembic_version')" = "0010_p3_native_attempts"
test "$before_system" = "$(query -c 'SELECT system_identifier FROM pg_control_system()')"
cat "$scratch/after"
printf 'P2-R1 cloned data, schema and physical PostgreSQL identifier checked after P3 upgrade.\n'
