#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")/.."

project="fra-p3-$(openssl rand -hex 5)"
scratch="$(mktemp -d)"
export POSTGRES_PASSWORD="$(openssl rand -hex 24)"
export FRA_MIGRATION_PASSWORD="$(openssl rand -hex 24)"
export FRA_DB_PASSWORD="$(openssl rand -hex 24)"
export FRA_IMPORT_PASSWORD="$(openssl rand -hex 24)"
export FRA_MODEL_PASSWORD="$(openssl rand -hex 24)"
export FRA_EVAL_PASSWORD="$(openssl rand -hex 24)"
export FRA_MODELTEST_PASSWORD="$(openssl rand -hex 24)"
export FRA_AGENT_PASSWORD="$(openssl rand -hex 24)"
export FRA_P3_TRUSTED_PASSWORD="$(openssl rand -hex 24)"
export FRA_DB_HOST=127.0.0.1 FRA_DB_NAME=fra FRA_DB_USER=fra_api FRA_REQUIRE_POSTGRES=1
export FRA_P3_E2E_TOKEN="$(openssl rand -hex 24)"
export FRA_P3_EVIDENCE_DIR="${FRA_P3_EVIDENCE_DIR:-$scratch}"
export FRA_P3_CODE_COMMIT="${FRA_P3_CODE_COMMIT:-$(git rev-parse HEAD)}"
test_port="$(.venv/bin/python - <<'PYCODE'
import socket

with socket.socket() as probe:
    probe.bind(("127.0.0.1", 0))
    print(probe.getsockname()[1])
PYCODE
)"
cat > "$scratch/ports.yaml" <<YAML
services:
  postgres:
    ports: ["127.0.0.1:$test_port:5432"]
YAML

dc() {
  docker compose --ansi never --project-name "$project" --env-file /dev/null \
    -f compose.yaml -f "$scratch/ports.yaml" "$@"
}
cleanup() {
  local status=$?
  trap - EXIT
  if [[ -n "${api_pid:-}" ]]; then
    kill "$api_pid" 2>/dev/null || true
    wait "$api_pid" 2>/dev/null || true
  fi
  dc --profile p3 --profile p3-provider down --volumes --remove-orphans >/dev/null 2>&1 || true
  rm -rf -- "$scratch"
  exit "$status"
}
trap cleanup EXIT

dc up -d --wait --wait-timeout 60 postgres
dc build migrate
dc run --rm -T migrate alembic upgrade head
binding="$(dc port postgres 5432)"
export FRA_DB_PORT="${binding##*:}"
uv run --offline --locked pytest -vv tests/integration/test_p3.py tests/integration/test_p3_r1.py tests/integration/test_p3_native_live.py
dc --profile p3 up -d p3-agent p3-predictor
dc exec -T p3-agent python - <<'PY'
import os
import socket
from backend.app.config.settings import Settings
from backend.app.db.connection import build_engine
from sqlalchemy.exc import SQLAlchemyError

assert os.environ["FRA_DB_USER"] == "fra_agent"
assert [name for name in os.environ if "PASSWORD" in name] == ["FRA_DB_PASSWORD"]
for host in ("api", "p3-trusted", "p3-predictor", "p3-egress"):
    try:
        socket.getaddrinfo(host, None)
    except socket.gaierror:
        continue
    raise AssertionError(host)
engine = build_engine(Settings())
with engine.connect() as conn:
    try:
        conn.exec_driver_sql("SELECT * FROM fra.match_results LIMIT 1")
    except SQLAlchemyError:
        print("Agent container history denied and trusted API/Model are on separate networks.")
    else:
        raise AssertionError("Agent history read")
PY
if [[ "${1:-}" == "--no-browser" ]]; then
  exit 0
fi
export PYTHONPATH=".:tests/integration"
.venv/bin/python scripts/p3-browser-backend.py > "$scratch/backend.log" 2>&1 &
api_pid=$!
for (( attempt=0; attempt<60; attempt++ )); do
  if curl -sf http://127.0.0.1:18073/health/ready >/dev/null; then break; fi
  if ! kill -0 "$api_pid" 2>/dev/null; then cat "$scratch/backend.log"; exit 1; fi
  sleep 1
done
export FRA_API_TARGET=http://127.0.0.1:18073
set +e
npm --prefix frontend run e2e
status=$?
set -e
if [[ "$status" -eq 0 ]]; then
  dc stop postgres
  offline="$(curl --max-time 8 -sS -o /dev/null -w '%{http_code}' \
    -H "Authorization: Bearer $FRA_P3_E2E_TOKEN" -H 'Origin: http://127.0.0.1:4173' \
    -H 'Content-Type: application/json' -X POST \
    --data '{"idempotency_key":"during-db-stop","kind":"SOURCE_REFRESH"}' \
    http://127.0.0.1:18073/api/v1/jobs)"
  test "$offline" = "503"
  dc up -d --wait --wait-timeout 60 postgres
  test "$(dc port postgres 5432)" = "$binding"
  for (( recovery=0; recovery<15; recovery++ )); do
    if curl -sf --max-time 7 http://127.0.0.1:18073/health/ready; then break; fi
    sleep 1
  done
  test "$recovery" -lt 15
  printf '\nP3 job submission returned 503 during PostgreSQL stop. Readiness recovered.\n'
fi
kill "$api_pid" 2>/dev/null || true
wait "$api_pid" 2>/dev/null || true
api_pid=""
cat "$scratch/backend.log"
if [[ "$status" -eq 0 ]]; then
  test -s "$FRA_P3_EVIDENCE_DIR/test-runs.jsonl"
  docker stats --no-stream --format '{{json .}}' $(dc ps -q postgres p3-agent p3-predictor) \
    > "$FRA_P3_EVIDENCE_DIR/test-containers.jsonl"
fi
exit "$status"
