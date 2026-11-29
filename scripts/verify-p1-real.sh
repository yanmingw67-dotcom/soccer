#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")/.."
input_dir="${1:-data/p1}"
env_file="${2:?provide the local Compose env file}"
project="${3:-fra-p1-real}"
export FRA_INPUT_DIR="$(cd "$input_dir" && pwd -P)"
export FRA_API_PORT=0

dc() {
  docker compose --ansi never --project-name "$project" --env-file "$env_file" "$@"
}

run() {
  printf '+ %s\n' "$*"
  local status=0
  "$@" || status=$?
  printf 'exit=%s\n' "$status"
  return "$status"
}

capture() {
  local destination="$1"
  shift
  printf '+ %s\n' "$*"
  local status=0
  "$@" > "$destination" || status=$?
  cat "$destination"
  printf 'exit=%s\n' "$status"
  return "$status"
}

read_db() {
  dc exec -T postgres psql -X -U fra_bootstrap -d fra -At -v ON_ERROR_STOP=1 -c "$1"
}

run env TZ=Asia/Shanghai date '+%Y-%m-%d %H:%M:%S %Z'
run python3.12 scripts/p1_openfootball.py "$input_dir"
cp docs/sources/openfootball.json "$input_dir/openfootball.json"
for season in 2023-24 2024-25; do
  run cmp "docs/sources/$season.manifest.json" "$input_dir/$season.manifest.json"
done

run dc up -d --build --wait --wait-timeout 90 api
run dc run --rm -T importer source-register --source /input/openfootball.json
observed_at="$(cat "$input_dir/observed-at")"
for season in 2023-24 2024-25; do
  args=(dc run --rm -T importer import --manifest "/input/$season.manifest.json"
        --file "/input/$season.csv" --upstream "/input/$season.json"
        --observed-at "$observed_at" --fetched-at "$observed_at")
  capture "$input_dir/$season.initial.json" "${args[@]}"
  capture "$input_dir/$season.rerun.json" "${args[@]}"
done
run read_db "SELECT s.season_key,count(*),sum(r.goals_home+r.goals_away),
  count(*) FILTER (WHERE r.availability_basis='CONSERVATIVE_ASSUMPTION')
  FROM fra.match_results r JOIN fra.matches m ON (m.namespace,m.id)=(r.namespace,r.match_id)
  JOIN fra.seasons s ON (s.namespace,s.id)=(m.namespace,m.season_id)
  WHERE r.namespace='REAL' GROUP BY s.season_key ORDER BY s.season_key"
run read_db "SELECT namespace,count(*) FROM fra.raw_records GROUP BY namespace ORDER BY namespace"

address="$(dc port api 8000)"
run python3.12 scripts/p1_audit.py "$input_dir" "$address" "$input_dir/sample-audit.csv"
run dc run --rm -T importer source-inspect --source-key openfootball
run env TZ=Asia/Shanghai date '+%Y-%m-%d %H:%M:%S %Z'
